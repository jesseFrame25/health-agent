"""由模型选择一个工具并提供参数，服务端只执行白名单中的操作。"""
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from agent import MODEL, OLLAMA, ModelUnavailable


class ToolCall(BaseModel):
    """工具调用协议。只有记录工具使用日期和数值，不接受账号或任意 SQL。"""
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: Literal["record_health", "summary", "daily_energy", "walking_energy", "search_guides", "answer"]
    day: str = Field(default="今天", max_length=16)
    water: int | None = None
    add_water: int | None = None
    steps: int | None = None
    add_steps: int | None = None
    sleep: float | None = None


INSTRUCTIONS = """你是工具选择器。根据用户最新一句话输出一次 JSON 工具调用。
record_health：用户要求保存、补记、修改，或陈述已发生的个人喝水、走路步数、睡眠时长。提问、假设、计划、否定不记录。
day 填今天、昨天、前天或用户指定日期。昨晚睡眠算今天。water 为当天饮水总毫升，steps 为总步数，sleep 为小时。
又喝、刚喝、增加用 add_water，新增步数用 add_steps。不要自行累加。1升=1000毫升，1万步=10000步，半小时=0.5小时。
只填本轮明确给出的数值，未提及的字段省略，禁止填0占位，杯数不能换算。举例：
今天喝了1500毫升水，走了8000步 → {"tool":"record_health","day":"今天","water":1500,"steps":8000}
刚才又喝了300毫升 → {"tool":"record_health","day":"今天","add_water":300}
昨晚睡了七个半小时 → {"tool":"record_health","day":"今天","sleep":7.5}
summary：查询、统计记录，例：我今天喝了多少水？
daily_energy：估算今天、全天或平均每日总热量消耗。
walking_energy：估算走路、步数消耗的热量或补充步行计算参数。
search_guides：食物营养、饮水睡眠运动习惯建议。answer：其他问答。非记录工具只返回tool。"""


def choose_tool(question, history):
    """将前一轮作为追问背景，使用 Ollama 的 JSON Schema 约束工具名和参数类型。"""
    # 此版本 R1 的聊天模板即使关闭思考也可能先生成长推理。工具选择使用独立的受约束补全。
    context = ""
    if history:
        context = f"上轮问题：{history[-1].question}\n上轮回答：{history[-1].answer[:200]}\n"
    prompt = (INSTRUCTIONS + "\n" + context + "最新输入：" + question + "\n工具调用 JSON：\n")
    payload = dict(model=MODEL, prompt=prompt, raw=True, format=ToolCall.model_json_schema(),
                   stream=False, keep_alive="5m",
                   options={"temperature":0, "num_predict":150, "num_ctx":4096})
    try:
        response = httpx.post(OLLAMA + "/api/generate", json=payload, timeout=120, trust_env=False)
        response.raise_for_status()
        return ToolCall.model_validate_json(response.json()["response"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise ModelUnavailable(f"工具选择失败，请检查 Ollama 和 {MODEL}，或换个说法。") from exc
