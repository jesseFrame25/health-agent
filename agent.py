"""所有问题先由模型选择工具，再结合会话和工具结果生成答案。"""
import json
import os
import re

import httpx
from langchain_core.tools import tool

from diet import audience, guidance, search_guides
from energy import ENERGY_URL, SEX, ACTIVITY, age_group, daily_energy

# 字段名与 SQLite 列名保持一致。生成给模型看的记录时，补上中文名和单位。
FIELDS = {"water": ("饮水", "ml"), "steps": ("步数", "步"), "sleep": ("睡眠", "小时")}
# Compose 把模型名和服务地址注入容器。应用通过 HTTP 请求访问 Mac 上的 Ollama。
MODEL = os.getenv("MODEL", "deepseek-r1:8b")
OLLAMA = os.getenv("OLLAMA_URL", "")


@tool
# rows 是按日期排列的非空记录列表，topic 指定单个指标或 all。
# 返回多行文本。传一天时生成当日记录，传一周时生成各项日均值和有效天数。
def summary(rows: list[dict], topic: str) -> str:
    """按有记录的天数分别计算日均值，零值有效。"""
    week = len(rows) > 1
    lines = ["近 7 天 · 日均（仅统计已记录的日期）" if week else rows[0]["day"] + " · 日记录"]
    for key, (name, unit) in FIELDS.items():
        if topic not in (key, "all"):
            continue
        # 每项指标单独排除缺失值。例如两天分别记录了 0 步和 6000 步，日均是 3000 步。
        values = [r[key] for r in rows if r[key] is not None]
        value = f"{round(sum(values)/len(values), 1):g} {unit}" if values else "未记录"
        if week and values:
            value += f"（{len(values)} 天）"
        lines.append(f"{name}  {value}")
    return "\n".join(lines)


@tool
# LangChain 的 @tool 将函数封装为工具，调用方通过 .invoke 传入与形参同名的字段。
# 只计算步行额外消耗的能量，不包含静息代谢和其他活动。
def walking_energy(weight: float, distance: float) -> float:
    """估算普通平地步行的净活动能耗，输入公斤和公里，返回千卡。"""
    # ACSM 步行方程的水平分量，每公斤每米约 0.1 ml 氧，每升氧约 5 kcal。
    return 0.5 * weight * distance


# question 是本轮输入，history 是按时间顺序排列的问答，rows 是最近七天的数据。
# 返回值交给模型作为补充信息，可能是计算结果、缺参提示或空字符串。
def walking_context(question, history, rows, profile=None):
    """只提供可核算的候选值，是否与问题相关由模型判断。"""
    # 只提取用户说过的数值，避免把助手举例用的体重或步长当成用户的真实数据。
    # 个人档案作为默认值，本次对话明确给出的参数优先。
    profile = profile or {}
    questions = [turn.question for turn in history] + [question]
    # 先判断对话是否涉及步行能耗，再看本轮是否相关。这里的关键词只控制是否补充计算结果。
    text = " ".join(questions)
    if not re.search("卡路里|千卡|大卡|热量|能耗|消耗|步长|每步|步行|走了|kcal", text, re.I):
        return ""
    if not re.search(r"卡路里|千卡|大卡|热量|能耗|消耗|步长|每步|步行|走了|kcal|公斤|体重|斤|kg|公里|km|厘米|cm|昨天呢|今天呢", question, re.I):
        return ""
    weight = distance = stride = steps = day = None
    # 倒序填充参数，让最近一轮给出的数值优先。例如先问消耗，再只回复体重和步长。
    for q in reversed(questions):
        # 匹配结果的第 1 组是数值，第 2 组是单位。负向后查用于避免把负数的数字部分误读为正数。
        weight = weight or re.search(r"(?<![\d.负-])(\d+(?:\.\d+)?)\s*(公斤|千克|kg|斤)", q, re.I)
        day = day or re.search("昨天|今天|今日", q)
        # 距离和步长作为一组处理，避免用旧距离覆盖用户刚刚给出的新步长。
        if not (distance or stride):
            distance = re.search(r"(?<![\d.负-])(\d+(?:\.\d+)?)\s*(公里|千米|km)", q, re.I)
            stride = re.search(r"(?:步长|每步|一步)\s*(?:是|约|为)?\s*(\d+(?:\.\d+)?)\s*(厘米|cm|米|m)", q, re.I)
        steps = steps or re.search(r"(\d+(?:\.\d+)?)\s*(万?)步(?!长)", q)
    # 统一使用公斤和公里。斤换算为公斤时除以 2。
    kg = float(weight[1]) / (2 if weight[2] == "斤" else 1) if weight else profile.get("weight")
    # 日期按从旧到新排列，-1 是今天，-2 是昨天。用户明确给出步数时优先用输入值。
    count = rows[-2 if day and day[0] == "昨天" else -1]["steps"]
    if steps:
        count = float(steps[1]) * (10000 if steps[2] else 1)
    km = float(distance[1]) if distance else None
    evidence = ""
    # 有距离时直接使用，否则将步长统一换算为米，再用步数乘步长得到总距离。
    if km is None and count is not None and (stride or profile.get("stride")):
        meters = (float(stride[1]) / (100 if stride[2].lower() in ("厘米", "cm") else 1)
                  if stride else profile["stride"] / 100)
        if 0 < meters <= 2:
            km = count * meters / 1000
            evidence = f"{count:g}步 × 每步{meters:g}米 = {km:g}公里。"
    # 拦截明显超出工具输入范围的数值。保留换算过程，便于模型解释结果。
    if kg and kg <= 500 and km is not None and 0 <= km <= 300:
        kcal = walking_energy.invoke(dict(weight=kg, distance=km))
        return (f"步行工具已算出距离和净消耗：{evidence}体重{kg:g}公斤，平地步行{km:g}公里，"
                f"净消耗约{kcal:.0f}千卡。若在追问步行热量，直接报告此结果，不再询问距离，注明不代表全天总消耗。")
    return "若询问步行消耗，缺少参数请追问体重和距离（有步数时可用每步长度代替距离）。"


# 系统提示词规定资料优先级、缺少个人信息时的处理方式，以及模型可执行的操作范围。
SYSTEM = """你是 Health Agent。理解用户此刻的真实问题，简洁中文作答，直接给结论，通常不超过200字。
优先参考相关的本地知识库。没有匹配、无关或内容不足时，直接用自己的通用知识作答，必要时说明不确定性，不编造来源。
个人数据仅按用户明确提供的信息及记录回答。未记录不等于零。只提与问题有关的数据，不要把带日期的问题当作查询日报。
区分全天总能量消耗与平地步行净消耗。只有步数时不要猜体重、步长或热量，说明缺什么并追问；已有步行工具估算时优先使用，明确步行不代表全天总消耗。全天消耗只引用系统提供的日均估算，不自行编造。
你无联网能力。写入必须通过待确认卡片，不编造实时信息或声称已保存。个人记录来自用户看板，不要称作知识库。医学问题可解释常识，不做诊断、开药，遇危险症状提示及时就医。
只输出最终回复，不输出推理过程。"""


# 统一表示配置、连接或模型输出异常，由 main.chat 转换为 HTTP 503。
class ModelUnavailable(Exception):
    pass


def generate(messages):
    """逐行读取 Ollama 的流，只转发最终正文，不转发 thinking 推理字段。"""
    if not OLLAMA:
        raise ModelUnavailable("未配置 Ollama，无法生成回答。")
    for think in (True, False):
        payload = dict(model=MODEL, messages=messages, stream=True, think=think, keep_alive="5m",
                       options={"temperature": 0.2, "num_ctx": 4096, "num_predict": 1280 if think else 600})
        sent = False
        try:
            with httpx.stream("POST", OLLAMA + "/api/chat", json=payload, timeout=150, trust_env=False) as response:
                response.raise_for_status()
                for line in response.iter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if "error" in data:
                        raise ModelUnavailable("模型返回错误，请重试。")
                    chunk = data["message"].get("content", "")
                    if chunk and (sent or chunk.strip()):
                        sent = True
                        yield chunk
                    if data.get("done"):
                        if sent and data.get("done_reason") != "length":
                            return
                        break
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ModelUnavailable(f"模型连接中断，请检查 Ollama 和 {MODEL} 后重试。") from exc
        # 尚未发送正文时可以关闭思考重试一次；已发出部分正文时不能重新拼接另一份回答。
        if sent:
            break
    raise ModelUnavailable("模型未返回完整回答，请缩短问题后重试。")


def energy_context(question, history, rows, profile, tool, group):
    """明确询问全天消耗时不拿步行热量代替。追问步长时仍能使用原来的步行工具。"""
    walking = re.search(r"步行|走路|走了|步数|步长|每步|公里|\d\s*万?步", question)
    total = re.search(r"每天|每日|日均|全天|一天|今天|今日|总共|总体|总消耗|总热量|tdee", question, re.I)
    # 食物热量、摄入量和步行是不同问题，不能因为带有“今天”就返回日均消耗。
    expenditure = re.search("消耗|能耗|tdee", question, re.I)
    daily = (tool == "daily_energy" and not walking) or (total and expenditure and not walking)
    if group["child"] or group["special"]:
        return ("不使用成人能量公式，请咨询专业人员评估。" if daily else ""), False
    if daily:
        kcal, note = daily_energy(profile)
        if kcal is None:
            return note + "，不能推算具体数值。", False
        return f"按档案和成人 EER 公式，维持体重时全天平均消耗约 {kcal} 千卡。{note}。不要再加步行消耗。", True
    if tool == "walking_energy" or (walking and tool == "daily_energy"):
        return walking_context(question, history, rows, profile), False
    return "", False


def prepare_messages(question, history, rows, profile, tool, mode="general"):
    """把人群、匹配的资料和工具结果交给原有流式模型。只使用白名单内的档案字段。"""
    questions = " ".join([turn.question for turn in history] + [question])
    group = audience(mode, profile, questions)
    # 成人代问孩子时，不把成人身体数据和累计记录当成孩子的情况。
    proxy = group["child"] and (profile.get("age") is None or profile["age"] >= 18)
    if proxy:
        profile = {}
    cards = search_guides.invoke(dict(question=question, mode=mode, group=group))
    if not cards and history and tool == "search_guides":
        cards = search_guides.invoke(dict(question=history[-1].question, mode=mode, group=group))
    guides = "\n".join(f"【{card.get('title', '日常习惯')}】{card['text']}" for card in cards)
    context = "\n" + guidance(mode, group) + "\n本地知识库候选：" + (guides or "未匹配，请使用通用知识")
    context += f"\n今天是{rows[-1]['day']}，昨天是{rows[-2]['day']}。"
    if not proxy and tool in ("summary", "walking_energy"):
        stats = summary.invoke({"rows": rows, "topic": "all"})
        records = "\n".join(summary.invoke({"rows": [row], "topic": "all"}).replace("\n", "；")
                            for row in rows if any(row[k] is not None for k in FIELDS))
        context += f"\n近七天记录（缺少的日期未记录）：\n{records}\n{stats}"
    age = group["age"]
    context += f"\n适用人群：{age_group(age)}" + (f"，{age}周岁" if age is not None else "")
    details = [f"{label}={profile[key]:g}" for key, label in
               [("height", "身高(cm)"), ("weight", "体重(kg)"), ("stride", "平均每步(cm)")] if profile.get(key) is not None]
    if profile.get("sex"):
        details.append("性别=" + SEX[profile["sex"]])
    if profile.get("activity"):
        details.append("活动量=" + ACTIVITY[profile["activity"]])
    if details:
        context += "\n已填写档案（仅相关时使用）：" + "，".join(details)
    messages = [{"role":"system", "content": SYSTEM + context}]
    for turn in history:
        messages.append({"role":"user", "content":turn.question})
        messages.append({"role":"assistant", "content":turn.answer[:350]})
    calculation, estimated = energy_context(question, history, rows, profile, tool, group)
    current = f"用户本轮输入：{question}\n\n系统工具补充：{calculation}" if calculation else question
    messages.append({"role":"user", "content":current})
    urls = list(dict.fromkeys(card["url"] for card in cards))
    return messages, ([ENERGY_URL] if estimated else []) + urls
