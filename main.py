# FastAPI 应用入口。负责校验请求、读写 SQLite、调用助手和提供网页静态文件。
import sqlite3
import json
from contextlib import closing
from datetime import date, datetime, timedelta, timezone

from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from accounts import DB, current_user, initialize, router, COOKIE, digest
from agent import MODEL, ModelUnavailable, generate, prepare_messages
from planner import choose_tool
from diet import Mode, library, LABELS, MODES
from drafts import record_health, resolve_draft

app = FastAPI(title="Health Agent")
initialize()
app.include_router(router)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])


@app.middleware("http")
async def protect_api(request: Request, call_next):
    """拒绝跨站写入，禁止浏览器缓存私人档案和 API 响应。"""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.headers['host']}":
            return JSONResponse({"detail": "请求来源不匹配"}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    """校验错误不回显原始输入，尤其避免在错误体中出现密码。"""
    message = "请检查填写内容和数值范围"
    if request.url.path in ("/api/register", "/api/login"):
        message = "请填写有效邮箱和 8 至 128 位密码"
    return JSONResponse({"detail": message}, status_code=422)


@app.get("/api/health")
def health():
    """仅检查数据库是否可用，供 Docker 探测，不返回账号和记录。"""
    with closing(sqlite3.connect(DB)) as db:
        db.execute("SELECT 1 FROM users LIMIT 1")
    return {"ok": True}


# Pydantic 请求模型。三个字段都必须提交，空值用 None 表示，范围外的输入会触发 HTTP 422。
# water 单位为毫升，steps 单位为步，sleep 单位为小时。额外的字段会被拒绝。
class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    water: int | None = Field(ge=0, le=100000)
    steps: int | None = Field(ge=0, le=500000)
    sleep: float | None = Field(ge=0, le=24)


# 一轮已完成的对话。前端只回传回复的前 350 个字符，控制模型上下文长度。
class Turn(BaseModel):
    question: str = Field(min_length=1, max_length=300)
    answer: str = Field(min_length=1, max_length=350)


# 聊天请求包含当前问题和最多三轮历史。去除首尾空白后，空问题无法通过长度校验。
class Chat(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=300)
    mode: Mode = "general"
    history: list[Turn] = Field(default_factory=list, max_length=3)


@app.get("/api/guides/{mode}")
def mode_guides(mode: Mode, user=Depends(current_user)):
    """按登录档案返回当前版块可浏览的知识，不经模型改写。"""
    return library(mode, user)


# 返回北京时间最近七天的日期字符串，格式为 YYYY-MM-DD，最后一个元素是今天。
# 显式使用东八区，避免容器的默认时区影响日期边界。
def days():
    today = datetime.now(timezone(timedelta(hours=8))).date()
    return [(today - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]


# 查询近七天记录，始终返回按时间升序排列的七个字典，供趋势图和聊天助手共用。
@app.get("/api/week")
def week(user=Depends(current_user)):
    dates = days()
    with closing(sqlite3.connect(DB)) as db:
        # 按列名读取记录，先建立日期到数据行的映射，避免依赖 SQL 查询的返回顺序。
        db.row_factory = sqlite3.Row
        rows = {row["day"]: dict(row) for row in db.execute(
            "SELECT day,water,steps,sleep FROM daily_logs WHERE user_id=? AND day BETWEEN ? AND ?",
            (user["id"], dates[0], dates[-1]))}
    # 缺失日期也保留位置。None 表示未记录，统计时不会被当成 0。
    return [rows.get(day, dict(day=day, water=None, sleep=None, steps=None)) for day in dates]


# 用 entry 整条替换 day 对应的记录，成功后返回最新七天数据，前端可直接重绘。
# 路径中的日期由 FastAPI 解析，超出允许编辑的时间范围时返回 HTTP 400。
@app.put("/api/log/{day}")
def save(day: date, entry: Entry, user=Depends(current_user)):
    if day.isoformat() not in days():
        raise HTTPException(400, "只支持编辑近七天")
    # 内层 db 在成功时提交事务、异常时回滚，外层 closing 负责关闭连接。
    with closing(sqlite3.connect(DB)) as db, db:
        # 问号占位符将 SQL 语句与参数分开，同一账号的日期相同时由主键触发替换。
        db.execute("INSERT OR REPLACE INTO daily_logs VALUES(?,?,?,?,?)",
                   (user["id"], day.isoformat(), entry.water, entry.steps, entry.sleep))
    return week(user)


# 这些名称同时用于聊天中的操作状态和最终回答的来源说明。
TOOLS = {"record_health":"准备记录", "summary":"查询健康记录", "search_guides":"检索健康知识库",
         "daily_energy":"估算日均消耗", "walking_energy":"估算步行消耗", "answer":"常规问答"}


def events(chat, user, session):
    """模型负责决策。按发生顺序产出工具状态、正文片段和结束事件。"""
    yield {"type":"status", "text":"正在理解问题并选择工具…"}
    call = choose_tool(chat.question, chat.history)
    yield {"type":"status", "text":TOOLS[call.tool] + "…"}
    rows = week(user)
    via = MODEL + " · " + TOOLS[call.tool]
    if call.tool == "record_health":
        # 数据库变更只能由单独的确认请求触发，不根据模型的自然语言直接写入。
        try:
            draft = record_health(call, rows, user["id"], session, chat.question)
        except ValueError as exc:
            yield {"type":"delta", "text":str(exc)}
            draft = None
        else:
            yield {"type":"delta", "text":"请核对以下变更，确认后才会保存。"}
        yield {"type":"done", "via":via, "draft":draft, "sources":[]}
        return
    profile = {k:user[k] for k in ("height","weight","stride","age","sex","activity","focus","special") if user[k] is not None}
    messages, sources = prepare_messages(chat.question, chat.history, rows, profile, call.tool, chat.mode)
    yield {"type":"status", "text":TOOLS[call.tool] + " · 模型正在生成回答…"}
    for chunk in generate(messages):
        yield {"type":"delta", "text":chunk}
    yield {"type":"done", "via":via + " · " + MODES[chat.mode][0] + (" · 参考资料" if sources else " · 知识库未命中"),
           "sources":sources, "source_names":[LABELS[url] for url in sources]}


def stream_lines(source):
    """NDJSON 每行一个 JSON 对象。响应头发出后以错误事件通知浏览器。"""
    try:
        for event in source:
            yield json.dumps(event, ensure_ascii=False) + "\n"
    except ModelUnavailable as exc:
        yield json.dumps({"type":"error", "text":str(exc)}, ensure_ascii=False) + "\n"


@app.post("/api/chat")
def chat(chat: Chat, request: Request, user=Depends(current_user)):
    """网页通过 Accept 请求实时流，原有接口调用方仍可一次性读取完整回复。"""
    source = events(chat, user, digest(request.cookies[COOKIE]))
    if "application/x-ndjson" in request.headers.get("accept",""):
        return StreamingResponse(stream_lines(source), media_type="application/x-ndjson",
                                 headers={"X-Accel-Buffering":"no"})
    try:
        chunks = []
        for event in source:
            if event["type"] == "delta":
                chunks.append(event["text"])
            elif event["type"] == "done":
                return {**event, "text":"".join(chunks)}
    except ModelUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


class Decision(BaseModel):
    """只允许提交草稿编号和明确的确认或取消决定。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(min_length=32, max_length=32)
    confirm: bool


@app.post("/api/chat/decision")
def decide(data: Decision, request: Request, user=Depends(current_user)):
    """复核当前会话的草稿，返回最新记录，供前端同步刷新。"""
    resolve_draft(data.token, data.confirm, user["id"], digest(request.cookies[COOKIE]), days())
    return week(user)


# 最后挂载根目录，避免静态文件处理器抢先匹配上面的 API 路径。
app.mount("/", StaticFiles(directory="static", html=True), name="static")
