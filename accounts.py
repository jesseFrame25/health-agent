"""本机账号、登录会话与个人档案。旧版无归属的记录只允许从容器命令行导入。"""
import hashlib
import os
import secrets
import sqlite3
import time
from collections import deque
from contextlib import closing
from threading import Lock
from typing import Literal

from energy import dashboard

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr

DB = os.getenv("DB_PATH", "/data/habits.db")
router = APIRouter(prefix="/api")
hasher = PasswordHasher()
dummy_hash = hasher.hash(secrets.token_urlsafe(32))
COOKIE = "health_session"
LIFETIME = 7 * 86400
attempts = deque()
lock = Lock()


def initialize():
    """单独建多用户表，保留旧 habits 表，不把旧数据自动分给首个注册者。"""
    with closing(sqlite3.connect(DB)) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
            nickname TEXT DEFAULT '', height REAL, weight REAL, stride REAL);
        CREATE TABLE IF NOT EXISTS sessions(
            digest TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS daily_logs(
            user_id INTEGER REFERENCES users(id), day TEXT, water INTEGER, steps INTEGER, sleep REAL,
            PRIMARY KEY(user_id, day));
        -- 草稿只在确认后才写入 daily_logs，十分钟后不可再提交。
        CREATE TABLE IF NOT EXISTS log_drafts(
            token TEXT PRIMARY KEY, user_id INTEGER, session TEXT, day TEXT,
            original TEXT, updated TEXT, expires INTEGER);
        CREATE TABLE IF NOT EXISTS legacy_import(id INTEGER PRIMARY KEY CHECK(id=1), user_id INTEGER);
        """)
        # 老版本已经有 users 表。只为缺失字段加列，保留原用户、登录会话和历史记录。
        db.execute("BEGIN IMMEDIATE")
        existing = {row[1] for row in db.execute("PRAGMA table_info(users)")}
        for key, spec in {"age":"INTEGER", "sex":"TEXT", "activity":"TEXT",
                          "focus":"TEXT", "special":"INTEGER DEFAULT 0"}.items():
            if key not in existing:
                db.execute(f"ALTER TABLE users ADD COLUMN {key} {spec}")
        db.commit()


class Credentials(BaseModel):
    """邮箱用于登录，密码保留原始空格并在对象的调试输出中隐藏。"""
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: SecretStr = Field(min_length=8, max_length=128)


class Profile(BaseModel):
    """档案可留空。身高和平均每步长度用厘米，体重用公斤。"""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    nickname: str = Field(default="", max_length=24)
    age: int | None = Field(default=None, ge=0, le=120, strict=True)
    sex: Literal["male", "female"] | None = None
    activity: Literal["inactive", "low", "active", "very"] | None = None
    focus: Literal["wellness"] | None = None
    special: bool = Field(default=False, strict=True)
    height: float | None = Field(default=None, ge=30, le=280)
    weight: float | None = Field(default=None, ge=1, le=500)
    stride: float | None = Field(default=None, ge=1, le=200)


def limit_attempts():
    """单机单进程限制每分钟认证请求总数，避免连续提交占满内存。"""
    now = time.monotonic()
    with lock:
        while attempts and attempts[0] < now - 60:
            attempts.popleft()
        if len(attempts) >= 20:
            raise HTTPException(429, "尝试次数过多，请稍后再试")
        attempts.append(now)


def digest(token):
    """数据库只保存随机会话令牌的摘要。"""
    return hashlib.sha256(token.encode()).hexdigest()


def current_user(request: Request):
    """从 Cookie 查找未过期会话，返回当前用户的公开档案，不接受客户端指定的用户编号。"""
    token = request.cookies.get(COOKIE, "")
    with closing(sqlite3.connect(DB)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("""SELECT id,email,nickname,height,weight,stride,age,sex,activity,focus,special FROM users
                          JOIN sessions ON sessions.user_id=users.id
                          WHERE digest=? AND expires>?""", (digest(token), time.time())).fetchone()
    # 在另一个标签页更换账号后，禁止当前页将旧记录或对话提交给新账号。
    if not row or request.headers.get("X-Account", str(row["id"])) != str(row["id"]):
        raise HTTPException(401, "请重新登录")
    return dict(row)


def start_session(db, user_id, request, response):
    """每次认证后签发新令牌，同时使本浏览器旧令牌和过期会话失效。"""
    now = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires<=? OR digest=?",
               (now, digest(request.cookies.get(COOKIE, ""))))
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), user_id, now + LIFETIME))
    response.set_cookie(COOKIE, token, max_age=LIFETIME, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", path="/api")
    return {"ok": True}


@router.post("/register", status_code=201)
def register(data: Credentials, request: Request, response: Response):
    """校验邮箱、用 Argon2id 生成带盐密码哈希，创建账号后立即登录。"""
    limit_attempts()
    password = data.password.get_secret_value()
    if not password.strip():
        raise HTTPException(422, "密码不能全为空格")
    encoded = hasher.hash(password)
    with closing(sqlite3.connect(DB)) as db, db:
        try:
            user = db.execute("INSERT INTO users(email,password_hash) VALUES(?,?)",
                              (data.email.lower(), encoded))
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "邮箱已注册，请直接登录") from exc
        return start_session(db, user.lastrowid, request, response)


@router.post("/login")
def login(data: Credentials, request: Request, response: Response):
    """核对邮箱与密码。不存在的账号也执行哈希验证并返回相同的失败提示。"""
    limit_attempts()
    with closing(sqlite3.connect(DB)) as db, db:
        user = db.execute("SELECT id,password_hash FROM users WHERE email=?", (data.email.lower(),)).fetchone()
        try:
            hasher.verify(user[1] if user else dummy_hash, data.password.get_secret_value())
        except VerifyMismatchError:
            user = None
        if not user:
            raise HTTPException(401, "邮箱或密码错误")
        return start_session(db, user[0], request, response)


@router.post("/logout")
def logout(request: Request, response: Response, user=Depends(current_user)):
    """注销当前浏览器会话，其他设备登录不受影响。"""
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("DELETE FROM log_drafts WHERE session=?", (digest(request.cookies[COOKIE]),))
        db.execute("DELETE FROM sessions WHERE digest=?", (digest(request.cookies[COOKIE]),))
    response.delete_cookie(COOKIE, path="/api")
    return {"ok": True}


@router.get("/profile")
def profile(user=Depends(current_user)):
    """刷新页面时读取档案，同时确认登录状态。"""
    return dashboard(user)


@router.put("/profile")
def save_profile(data: Profile, user=Depends(current_user)):
    """完整替换当前账号的身体资料，禁止通过此接口更换邮箱或密码。"""
    # 兼容旧客户端，未提交的新增字段沿用原值，显式 null 才清空。
    values = data.model_dump()
    for key in ("age", "sex", "activity", "focus", "special"):
        if key not in data.model_fields_set:
            values[key] = user[key]
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("""UPDATE users SET nickname=:nickname,height=:height,weight=:weight,stride=:stride,
                      age=:age,sex=:sex,activity=:activity,focus=:focus,special=:special WHERE id=:id""",
                   {**values, "id": user["id"]})
    return dashboard({**user, **values})


def import_legacy(email):
    """仅限有容器访问权的本机用户执行。一次性复制旧记录，保留已有日期和原表。"""
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        owner = db.execute("SELECT id FROM users WHERE email=?", (email.strip().lower(),)).fetchone()
        if not owner:
            raise ValueError("请先注册该邮箱")
        if db.execute("SELECT 1 FROM legacy_import").fetchone():
            raise ValueError("旧记录已经导入过")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='habits'").fetchone():
            raise ValueError("没有旧版记录")
        count = db.execute("""INSERT OR IGNORE INTO daily_logs(user_id,day,water,steps,sleep)
                              SELECT ?,day,water,steps,sleep FROM habits""", owner).rowcount
        if count:
            db.execute("INSERT INTO legacy_import VALUES(1,?)", owner)
        return count


if __name__ == "__main__":
    # 交互输入邮箱，避免出现在 shell 命令历史里。
    target = input("请输入已注册的旧记录归属邮箱：").strip()
    if target and input(f"确认导入到 {target}？输入 YES 继续：") == "YES":
        try:
            print(f"已导入 {import_legacy(target)} 条，已有日期自动跳过。")
        except ValueError as exc:
            print(exc)
