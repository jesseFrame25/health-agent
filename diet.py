"""本地膳食知识库。先筛选适用人群，再按问题和版块排序。"""
import json
import re
from pathlib import Path
from typing import Literal

from langchain_core.tools import tool
from rank_bm25 import BM25Okapi

from energy import ENERGY_URL

Mode = Literal["general", "diabetes", "child", "muscle", "fatloss"]
MODES = {
    "general": ("日常版", "从食物多样、规律进餐和日常习惯出发。"),
    "diabetes": ("糖友友好版", "涉及膳食搭配时解释餐后血糖的影响，优先说明主食份量、升糖指数与餐后反应，给出替换方案。"),
    "child": ("儿童版", "面向照护者，按年龄讲清淡饮食、营养充足和生长发育。"),
    "muscle": ("增肌版", "解释所选食物如何补充蛋白质、支持力量训练恢复，先讲食物，再按需谈补剂。"),
    "fatloss": ("减脂版", "关注饱腹感、能量密度、份量和钠钾食物选择，避免极端节食。"),
}
ROOT = Path(__file__).parent
SOURCES = json.loads((ROOT / "nutrition/sources.json").read_text())
GUIDES = json.loads((ROOT / "guides.json").read_text())
LABELS = {g["url"]: "CDC · " + {"water":"饮水", "sleep":"睡眠", "steps":"活动"}[g["topic"]] for g in GUIDES}
LABELS[ENERGY_URL] = "加拿大卫生部 · 能量估算"
# 每个版块一份文档，共用来源目录。缺少引用时在启动期间直接报错。
for section in MODES:
    for item in json.loads((ROOT / f"nutrition/{section}.json").read_text()):
        ref = SOURCES[item["ref"]]
        GUIDES.append({**item, "url": ref["url"], "section": section})
        LABELS[ref["url"]] = ref["name"]
INDEX = BM25Okapi([g["keys"].split() for g in GUIDES])
# 普通餐次词只在当前版块和适用年龄内匹配，明确提到的具体食物可跨版块查找。
MEALS = set("早餐 早饭 午餐 午饭 晚餐 晚饭 三餐 吃什么 怎么吃 搭配 食谱 饮食 饮食建议 一日三餐 膳食 营养 餐单 外卖 食堂".split())


def audience(mode, profile, text=""):
    """同时检查档案、当前模式和用户原话。代问孩子时不把家长的档案套给孩子。"""
    age = profile.get("age")
    minor = age is not None and age < 18
    ages = [int(n) for n in re.findall(r"(?<!\d)(\d{1,3})\s*周?岁", text)]
    # 仅解析独立的中文儿童年龄，避免把“二十五岁”的末尾当成“五岁”。
    numerals = "零一二三四五六七八九"
    for value in re.findall(r"(?<![零一二两三四五六七八九十百])(十[一二三四五六七]?|[零一二两三四五六七八九])周?岁", text):
        ages.append((10 if value.startswith("十") else 0) + numerals.index(value[-1].replace("两","二").replace("十","零")))
    children = [n for n in ages if n < 18]
    child = bool(minor or mode == "child" or children or re.search(
        r"孩子|儿童|未成年|幼儿|宝宝|婴儿|青少年|小学生|初中生|高中生|小朋友|儿子|女儿|月龄|个月大", text))
    if child:
        age = min(children + ([age] if minor else []), default=None)
        if re.search(r"婴儿|月龄|个月大", text):
            age = 0
    senior = not child and ((age or 0) >= 65 or bool(re.search("老年|老人|爷爷|奶奶|高龄", text))
                            or any(n >= 65 for n in ages))
    special = bool(profile.get("special") or re.search("孕|哺乳", text))
    risk = special or bool(re.search("肾|用药|服药|吃药|利尿|血钾|慢性病|糖尿病|高血压|肝病|心脏", text))
    athlete = mode == "muscle" and not risk and not child and not senior and (age or 0) >= 18
    # 只根据学段缩小资料范围，绝不把猜测的年龄写入档案。
    stage = None
    if child:
        if age is not None:
            stage = "preschool" if age < 6 else "school"
        elif re.search("幼儿园|学龄前", text):
            stage = "preschool"
        elif re.search("小学生|初中生|高中生|青少年|学龄儿童", text):
            stage = "school"
    return dict(child=child, age=age, stage=stage, infant=child and age is not None and age < 2,
                senior=senior, special=special, risk=risk, athlete=athlete,
                wellness=profile.get("focus") == "wellness")


def applicable(card, group):
    """浏览资料和对话检索共用限制，跨模式提问也要遵守年龄边界。"""
    rule, age = card.get("rule"), group["age"]
    if group["infant"]:
        return False
    if rule == "athlete":
        return group["athlete"]
    if rule == "adult":
        return not group["child"] and not group["special"] and not (
            card["section"] == "fatloss" and group["senior"])
    if rule == "wellness":
        return group["wellness"] and not group["child"]
    if rule in ("senior", "elder"):
        return group["senior"] and (rule == "senior" or (age or 0) >= 80)
    if rule in ("child", "school", "preschool"):
        return group["child"] and rule in ("child", group["stage"])
    return True


def library(mode, profile):
    """按版块提供可展开的原文摘要。儿童账号始终先提供适龄材料。"""
    group = audience(mode, profile)
    result = []
    for card in GUIDES:
        # 家长尚未提供年龄时可浏览有明确学段标注的两类摘要，对话仍按已知年龄过滤。
        browse_stages = mode == "child" and group["age"] is None and card.get("rule") in ("school", "preschool")
        if "section" not in card or not (browse_stages or applicable(card, group)):
            continue
        personal = card.get("rule") in ("senior", "elder", "wellness") or (
            group["child"] and card["section"] == "child")
        if personal or card["section"] == mode:
            result.append({k:card[k] for k in ("title", "text", "url")} | {"source": LABELS[card["url"]]})
    return result


@tool
def search_guides(question: str, mode: str = "general", group: dict | None = None) -> list[dict]:
    """在关键词命中的资料中，给适用年龄、健康偏好及当前模式加权，最多返回三条。"""
    group = group or audience(mode, {}, question)
    query = question.lower()
    tokens = [word for word in INDEX.idf if word in query and
              (word != "gi" or re.search(r"(?<![a-z])gi(?![a-z])", query))]
    if not tokens:
        return []
    scores = INDEX.get_scores(tokens)
    ranked = []
    for card, score in zip(GUIDES, scores):
        if not applicable(card, group):
            continue
        section, rule = card.get("section"), card.get("rule")
        matches = set(card["keys"].split()).intersection(tokens)
        if section != mode and rule not in ("wellness", "senior", "elder") and section != "child":
            matches -= MEALS
        if not matches:
            continue
        if section == mode:
            score += 4
        if rule in ("child", "school", "preschool", "senior", "elder", "wellness"):
            score += 6
        if rule == "elder":
            score += 3
        ranked.append((score, card))
    return [card for _, card in sorted(ranked, key=lambda pair: pair[0], reverse=True)[:3]]


def guidance(mode, group):
    """模式只改变营养问题的视角，特殊人群的安全限制优先于健身或减重目标。"""
    name, focus = MODES[mode]
    lines = [f"当前为{name}。仅对饮食和健康建议采用此视角：{focus}不要凭模式推断疾病。",
             "不调整降糖药或胰岛素。不用补钾抵消高钠，不指定钠钾固定比例；肾病或用药者先咨询医生。"]
    if group["child"]:
        lines.append("按儿童处理，优先保证生长，不给成人热量目标、节食方案、补剂或肌酸剂量。年龄不明先询问周岁，不给具体份量。儿童肌酸问题明确建议不要自行使用，先咨询儿科医生。")
        if group["infant"]:
            lines.append("婴幼儿不适用普通儿童膳食指南，先问月龄和喂养情况，建议咨询儿保医生。")
    if group["senior"]:
        lines.append("兼顾老年人的咀嚼、吞咽能力和防止营养不足，避免快速减重。")
    if group["wellness"] and not group["child"]:
        lines.append("用户自选生活调理（亚健康），给可操作的小习惯，不据此诊断。")
    if not group["athlete"]:
        lines.append("不提供肌酸用量或按体重配比的蛋白目标，涉及补剂时确认年龄、疾病和用药并建议专业评估。")
    else:
        lines.append("运动补剂仅可介绍健康成人研究范围，不开个人剂量，肾病、孕哺期、用药者先咨询医生。")
    if group["age"] is None and not group["child"]:
        lines.append("年龄未填，成人资料只能作为有年龄限定的科普，不直接套用到个人。")
    if group["special"]:
        lines.append("孕哺期不提供成人热量估算或减重建议。")
    return "\n".join(lines)
