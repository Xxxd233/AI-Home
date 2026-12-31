"""Owner-only durable inbox. All stored times are Unix milliseconds."""
import os
import re
import secrets
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pydantic import BaseModel, ConfigDict, Field

SCHEMA = """CREATE TABLE IF NOT EXISTS promise(
 resident TEXT NOT NULL REFERENCES resident(id), id TEXT NOT NULL,
 body TEXT NOT NULL, created BIGINT NOT NULL, due BIGINT NOT NULL,
 slack INTEGER NOT NULL, planned BIGINT NOT NULL, state TEXT NOT NULL,
 queued BIGINT, acknowledged BIGINT, source TEXT,
 PRIMARY KEY(resident,id), FOREIGN KEY(resident,source) REFERENCES turn(resident,request_id))"""


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,85}$")
    body: str = Field(min_length=1,max_length=240)
    due: int = Field(gt=0,lt=253402300800000,strict=True)
    slack: int = Field(default=0,ge=0,le=86400,strict=True)


def requested(text,stamp):
    """Only a direct request defines time and content. Never parse model-supplied dates."""
    match=re.fullmatch(r"(?:请)?(?:([1-9][0-9]{0,3})分钟后|(今天|明天)([01]?\d|2[0-3])[:：]([0-5]\d))提醒我([^。！？?!，,；;\n]{1,240})[。！!]?",text.strip())
    if not match:
        return None
    mins,day,hour,minute,body=match.groups()
    if not body.strip():
        return None
    if mins:
        due=stamp+int(mins)*60000
    else:
        zone=ZoneInfo(os.getenv("HOME_TIMEZONE","Asia/Shanghai"))
        date=datetime.fromtimestamp(stamp/1000,zone).date()+timedelta(days=int(day=="明天"))
        dt=datetime(date.year,date.month,date.day,int(hour),int(minute),tzinfo=zone)
        if dt.utcoffset()!=dt.replace(fold=1).utcoffset():
            return None
        due=int(dt.timestamp()*1000)
    if due>stamp:
        return due,body.strip()


def confirmed(answer):
    return bool(re.fullmatch(r"(?:好的?[，,])?我会按时提醒你[。！!]?",answer.strip()))


def stats(q,r):
    return q("""SELECT count(*) AS queued_count, count(acknowledged) AS read_count,
        count(CASE WHEN queued>due+slack*1000+2000 THEN 1 END) AS delayed
        FROM promise WHERE resident=? AND queued IS NOT NULL""",r)[0]


def schedule(q,r,p,stamp,relationship,source=None):
    planned=p.due
    if p.slack:
        history=stats(q,r)
        practiced=min(4,history["queued_count"]-history["delayed"])
        familiar=min(4,relationship["familiarity"]//3)
        bound=p.slack//(1+practiced+familiar)
        delay=secrets.randbelow(bound+1)
        busy={row["planned"]//1000 for row in q("""SELECT planned FROM promise
            WHERE resident=? AND state='pending' AND planned BETWEEN ? AND ?""",
            r,p.due,p.due+bound*1000)}
        for offset in range(bound+1):
            candidate=p.due+((delay+offset)%(bound+1))*1000
            if candidate//1000 not in busy:
                planned=candidate
                break
    return q("""INSERT INTO promise(resident,id,body,created,due,slack,planned,state,source)
        VALUES(?,?,?,?,?,?,?,'pending',?) RETURNING *""",
        r,p.id,p.body,stamp,p.due,p.slack,planned,source)[0]


def dispatch(q,stamp):
    # A row IS the notification. No gap between marking ready and inserting a message.
    q("""UPDATE promise SET state='ready',queued=?
         WHERE state='pending' AND planned<=?""",stamp,stamp)


def transition(q,r,key,action,stamp):
    expected,target=("ready","read") if action=="ack" else ("pending","cancelled")
    rows=q("""UPDATE promise SET state=?,acknowledged=?
        WHERE resident=? AND id=? AND state=? RETURNING *""",
        target,stamp if action=="ack" else None,r,key,expected)
    if rows:
        return rows[0]
    current=q("SELECT * FROM promise WHERE resident=? AND id=?",r,key)
    if not current:
        return None
    return current[0] if current[0]["state"]==target else False


class Makeup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    due: int = Field(gt=0,lt=253402300800000,strict=True)


def review(row):
    """Measure inbox availability, never infer when the owner saw a message."""
    deadline = row["due"] + row["slack"] * 1000
    late = max(0, row["queued"] - deadline)
    explanation = None
    if late > 2000:
        minutes = late // 60000
        delay = f"{minutes} 分钟" if minutes else f"{late // 1000} 秒"
        explanation = f"抱歉，我晚了约 {delay} 才把提醒放进收件箱。现在补上。"
    if explanation and not is_makeup(row["id"]):
        explanation += "如果还需要，你可以再定一次时间。"
    return dict(deadline=deadline, late_ms=late, delayed=late > 2000,
                explanation=explanation)


def makeup_id(key):
    import hashlib
    return "makeup_" + hashlib.sha256(key.encode()).hexdigest()


def is_makeup(key):
    return bool(re.fullmatch(r"makeup_[0-9a-f]{64}", key))
