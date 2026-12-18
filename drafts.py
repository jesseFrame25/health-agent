"""对话记录分为预览与提交两步。模型不能直接写入每日记录。"""
import json
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import date, timedelta

from fastapi import HTTPException

from accounts import DB
from agent import FIELDS


def validate_request(call, question):
    """校验模型提议与本轮文字是否相符，避免沿用示例或上轮记录中无关的指标。"""
    if re.search("不要记|别记|不用记|不需要记|假如|如果|计划|打算|明天|后天", question):
        raise ValueError("未创建记录，请只描述已经完成的饮水、步数或睡眠。")
    # 单次调用只改一天。多个日期需分别提交，让每份草稿可单独核对。
    dates = set(re.findall(r"今天|昨天|前天|\d{4}-\d{2}-\d{2}", question))
    if len(dates) > 1:
        raise ValueError("请按日期分别记录，每次可以同时填写当天的多个指标。")
    if (call.water is not None or call.add_water is not None) and not re.search(
            r"毫升|公升|升|[0-9]\s*m?l\b|[0-9]\s*ml", question, re.I):
        raise ValueError("请补充饮水量和单位，例如「帮我记下又喝了 300 毫升水」。")
    if (call.steps is not None or call.add_steps is not None) and "步" not in question:
        raise ValueError("请明确记录的步数，例如「今天走了 8000 步」。")
    if call.sleep is not None and not re.search("睡|入眠|休息|补觉", question):
        raise ValueError("请明确睡眠时长，例如「昨晚睡了 7.5 小时」。")


def record_health(call, rows, user_id, session, question):
    """将模型参数换算成一份单日变更草稿，省略的指标保留原值。"""
    validate_request(call, question)
    today = date.fromisoformat(rows[-1]["day"])
    aliases = {"今天": 0, "今日": 0, "昨晚": 0, "昨天": 1, "昨日": 1, "前天": 2}
    day = call.day
    if day in aliases:
        day = (today - timedelta(days=aliases[day])).isoformat()
    row = next((r for r in rows if r["day"] == day), None)
    if not row:
        raise ValueError("仅支持近七天，日期请用今天、昨天、前天或 YYYY-MM-DD。")
    before = {key: row[key] for key in FIELDS}
    after = before.copy()
    changes = []
    for key, (label, unit) in FIELDS.items():
        total = getattr(call, key)
        extra = getattr(call, "add_" + key, None)
        if total is None and extra is None:
            continue
        if extra is not None:
            if total is not None or extra <= 0:
                raise ValueError(f"请说明{label}是要增加多少，还是要设为当天总量。")
            total = (before[key] or 0) + extra
        limit = {"water":100000, "steps":500000, "sleep":24}[key]
        if not 0 <= total <= limit or (key == "sleep" and round(total, 1) != total):
            raise ValueError(f"请核对{label}的数值和单位，睡眠最多保留一位小数。")
        after[key] = total
        if total != before[key]:
            changes.append(dict(label=label, unit=unit, old=before[key], value=total, add=extra))
    if not changes:
        raise ValueError("没有可更新的数值。请说明饮水毫升数、步数或睡眠小时数，并检查是否已记录。")

    # 随机编号关联当前登录会话。浏览器确认时只回传编号，不接受重新指定的数值。
    token = secrets.token_urlsafe(24)
    now = int(time.time())
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("DELETE FROM log_drafts WHERE expires<=? OR session=?", (now, session))
        db.execute("INSERT INTO log_drafts VALUES(?,?,?,?,?,?,?)",
                   (token, user_id, session, day, json.dumps(before), json.dumps(after), now + 600))
    return dict(token=token, day=day, changes=changes)


def resolve_draft(token, confirm, user_id, session, dates):
    """在一个写事务里检查账号、有效期和原始数据，防止重复累加或覆盖另一页的修改。"""
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        draft = db.execute("""SELECT day,original,updated FROM log_drafts
                              WHERE token=? AND user_id=? AND session=? AND expires>?""",
                           (token,user_id,session,time.time())).fetchone()
        if not draft or draft[0] not in dates:
            raise HTTPException(409, "草稿已过期或处理过，请重新核对记录。")
        day, original, updated = draft
        if confirm:
            current = db.execute("SELECT water,steps,sleep FROM daily_logs WHERE user_id=? AND day=?",
                                 (user_id,day)).fetchone()
            if dict(zip(FIELDS, current or (None,None,None))) != json.loads(original):
                raise HTTPException(409, "该日数据已变动，请根据最新记录重新提交。")
            db.execute("""INSERT OR REPLACE INTO daily_logs(user_id,day,water,steps,sleep)
                          VALUES(:user_id,:day,:water,:steps,:sleep)""",
                       dict(user_id=user_id, day=day, **json.loads(updated)))
        db.execute("DELETE FROM log_drafts WHERE token=?", (token,))
