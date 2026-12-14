"""Local minute-scale simulation. No provider, device or network calls."""
from contextlib import contextmanager
from datetime import datetime
import json
import os
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

SCHEMA = """CREATE TABLE IF NOT EXISTS life(
 resident TEXT PRIMARY KEY REFERENCES resident(id), detail TEXT NOT NULL)"""
MINUTE=60000
Interest=Literal["阅读","绘画","散步","听音乐","照料植物"]


class Settings(BaseModel):
    model_config=ConfigDict(extra="forbid")
    enabled: bool | None=None
    autonomy: bool | None=None
    hunger: bool | None=None
    interests: list[Interest] | None=Field(default=None,min_length=1,max_length=5)


def initial(stamp):
    return dict(enabled=False,autonomy=True,hunger=False,interests=["阅读","散步","绘画"],
                energy=80.0,sleepiness=0.0,appetite=0.0,load=0.0,
                activity="空闲",remaining=0,paused=None,chatting=False,
                cursor=0,last=stamp,gap_ms=0,history=[],autonomous_cost=0)


def load(q,r,stamp):
    rows=q("SELECT detail FROM life WHERE resident=?",r)
    return json.loads(rows[0]["detail"]) if rows else initial(stamp)


def save(q,r,s):
    q("""INSERT INTO life VALUES(?,?) ON CONFLICT(resident)
         DO UPDATE SET detail=excluded.detail""",r,json.dumps(s,ensure_ascii=False))


def log(s,stamp,reason):
    s["history"]=(s["history"]+[dict(at=stamp,activity=s["activity"],reason=reason)])[-60:]


def local(stamp):
    return datetime.fromtimestamp(stamp/1000,ZoneInfo(os.getenv("HOME_TIMEZONE","Asia/Shanghai")))


def adjust(s,key,delta):
    s[key]=round(min(100,max(0,s[key]+delta)),3)


def advance(s,stamp,restart=False):
    if not s["enabled"]:
        return
    elapsed=stamp-s["last"]
    if restart or elapsed>5*MINUTE:
        s.update(last=stamp,gap_ms=max(0,elapsed),chatting=False)
        log(s,stamp,"服务恢复" if restart else "调度中断")
        return
    if elapsed<0:
        s["last"]=stamp
        return
    for _ in range(elapsed//MINUTE):
        s["last"]+=MINUTE
        t=s["last"]
        hour=local(t).hour
        night=hour>=23 or hour<7
        old=s["activity"]
        if night or s["energy"]<=10 or s["sleepiness"]>=95 or (old=="睡眠" and (s["energy"]<35 or s["sleepiness"]>25)):
            choice="睡眠"
        elif s["hunger"] and (s["appetite"]>=75 or (old=="进食" and s["appetite"]>10)):
            choice="进食"
        elif s["load"]>=75 or (old=="休息" and s["load"]>25):
            choice="休息"
        elif s["remaining"]:
            choice=old
        elif s["paused"]:
            choice,s["remaining"]=s["paused"]
            s["paused"]=None
        else:
            choices=s["interests"]+["发呆"]
            choice=choices[s["cursor"]%len(choices)]
            s["cursor"]+=1
            s["remaining"]=10 if choice=="发呆" else 30
        if choice!=old:
            if choice in ("睡眠","进食","休息") and s["remaining"]:
                s["paused"]=[old,s["remaining"]]
                s["remaining"]=0
            s["activity"]=choice
            log(s,t,"作息调整" if choice in ("睡眠","进食","休息") else "自主安排")
        if s["remaining"]:
            s["remaining"]-=1
        resting=choice in ("睡眠","休息","发呆")
        adjust(s,"energy",.21 if choice=="睡眠" else .04 if resting else -.12)
        adjust(s,"load",-2 if resting else .45)
        adjust(s,"sleepiness",-.28 if choice=="睡眠" else .095)
        if s["hunger"]:
            adjust(s,"appetite",-4.5 if choice=="进食" else .15)


def configure(s,changes,stamp):
    if changes.autonomy is not None:
        s["autonomy"]=changes.autonomy
    advance(s,stamp)
    if changes.enabled is not None and changes.enabled!=s["enabled"]:
        s.update(enabled=changes.enabled,last=stamp)
        log(s,stamp,"启用" if changes.enabled else "暂停")
    if changes.hunger is not None:
        s["hunger"]=changes.hunger
        if not s["hunger"]:
            s["appetite"]=0
    if changes.interests:
        s["interests"]=list(dict.fromkeys(changes.interests))


@contextmanager
def interrupt(db,r,clock,outcome=None):
    stamp=clock()
    with db() as q:
        s=load(q,r,stamp)
        if s["enabled"]:
            advance(s,stamp)
            s["chatting"]=True
            log(s,stamp,"对话打断")
            save(q,r,s)
    if not s["enabled"]:
        yield ""
        return
    try:
        yield (f"本地时间{local(stamp):%Y-%m-%d %H:%M}，我刚才的模拟活动是{s['activity']}，"
               f"精力{s['energy']:.0f}，困意{s['sleepiness']:.0f}，"
               f"上次服务中断约{s['gap_ms']//MINUTE}分钟。模拟活动不代表真实外部操作。")
    finally:
        end=clock()
        with db() as q:
            s["chatting"]=False
            if outcome and outcome[0] in ("pass","later"):
                advance(s,end)
                log(s,end,"暂缓交谈，继续活动")
            else:
                s["last"]+=max(0,end-stamp)
                log(s,end,"对话结束，恢复进度")
            save(q,r,s)
