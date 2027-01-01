"""Local minute-scale simulation. No provider, device or network calls."""
from contextlib import contextmanager
from datetime import datetime
import json
import interests
import homecoming
import dreams
import os
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

SCHEMA = """CREATE TABLE IF NOT EXISTS life(
 resident TEXT PRIMARY KEY REFERENCES resident(id), detail TEXT NOT NULL)"""
MINUTE=60000
Peer=Annotated[str,Field(pattern=r"^[a-z0-9_-]{1,40}$")]
Interest=Literal["阅读","绘画","散步","听音乐","照料植物"]


class Settings(BaseModel):
    model_config=ConfigDict(extra="forbid")
    enabled: bool | None=None
    natural_recall: bool | None=Field(default=None,strict=True)
    stable_choices: bool | None=Field(default=None,strict=True)
    plan_ahead: bool | None=Field(default=None,strict=True)
    auto_mood: bool | None=Field(default=None,strict=True)
    mood_enabled: bool | None=Field(default=None,strict=True)
    auto_diary: bool | None=None
    growth: bool | None=None
    reflect: bool | None=None
    auto_reflect: bool | None=Field(default=None,strict=True)
    dreams: bool | None=None
    viewed_minutes: int | None=Field(default=None,ge=0,le=1440,strict=True)
    explore: bool | None=None
    daily_minutes: int | None=Field(default=None,ge=0,le=1440,strict=True)
    autonomy: bool | None=None
    visit_peers: list[Peer] | None=Field(default=None,max_length=16)
    visit_door: Literal["auto","ask","closed"] | None=None
    visit_provider: str | None=Field(default=None,max_length=128)
    peer_memory: bool | None=Field(default=None,strict=True)
    homecoming: bool | None=Field(default=None,strict=True)
    away_minutes: int | None=Field(default=None,ge=30,le=10080,strict=True)
    video_discuss: bool | None=Field(default=None,strict=True)
    auto_video: bool | None=Field(default=None,strict=True)
    video_slots: int | None=Field(default=None,ge=0,le=10,strict=True)
    video_microusd: int | None=Field(default=None,ge=0,le=10000000,strict=True)
    share_daily: bool | None=None
    share_model: bool | None=Field(default=None,strict=True)
    daily_share_calls: int | None=Field(default=None,ge=0,le=3,strict=True)
    daily_share_microusd: int | None=Field(default=None,ge=0,le=10000000,strict=True)
    hunger: bool | None=None
    interests: list[Interest] | None=Field(default=None,min_length=1,max_length=5)


def initial(stamp):
    return dict(**interests.defaults(),video_discuss=False,auto_video=False,video_slots=0,video_microusd=0,share_daily=False,share_candidate=None,share=None,
                visit_peers=[],visit_door="auto",visit_provider="",visit_last=None,visit_topics={},
                peer_memory=False,homecoming=False,away_minutes=360,away=None,recap=None,
                share_model=False,daily_share_calls=0,daily_share_microusd=0,share_draft=None,
                decisions=[],natural_recall=False,stable_choices=False,plan_ahead=False,auto_mood=False,mood_enabled=False,growth=True,completed_days={},reflect=False,auto_reflect=False,auto_diary=True,
                dreams=True,interactions=0,viewed_minutes=0,enabled=False,autonomy=True,
                hunger=False,interests=["阅读","散步","绘画"],
                energy=80.0,sleepiness=0.0,appetite=0.0,load=0.0,
                activity="空闲",remaining=0,paused=None,chatting=False,
                cursor=0,last=stamp,gap_ms=0,history=[],autonomous_cost=0)


def load(q,r,stamp):
    rows=q("SELECT detail FROM life WHERE resident=?",r)
    state=initial(stamp)
    if rows:
        state.update(json.loads(rows[0]["detail"]))
    state["seed"]=r
    return state


def save(q,r,s):
    dreams.flush(q,r,s)
    q("""INSERT INTO life VALUES(?,?) ON CONFLICT(resident)
         DO UPDATE SET detail=excluded.detail""",r,json.dumps(s,ensure_ascii=False))


def log(s,stamp,reason):
    s["history"]=(s["history"]+[dict(at=stamp,activity=s["activity"],reason=reason)])[-60:]


def local(stamp):
    return datetime.fromtimestamp(stamp/1000,ZoneInfo(os.getenv("HOME_TIMEZONE","Asia/Shanghai")))


def adjust(s,key,delta):
    s[key]=round(min(100,max(0,s[key]+delta)),3)


def upcoming(q,r,s,stamp):
    if not (q and s.get("plan_ahead") and s["enabled"]):
        return None
    rows=q("""SELECT planned FROM promise WHERE resident=? AND (state='pending' OR queued IS NOT NULL)
              AND created<=? AND planned BETWEEN ? AND ? ORDER BY planned LIMIT 1""",
           r,stamp,stamp,stamp+5*MINUTE)
    return rows[0]["planned"] if rows else None


def planning(q,r,s,stamp):
    at=upcoming(q,r,s,stamp)
    return dict(enabled=s.get("plan_ahead",False),activity=s["activity"],
                remaining=s["remaining"],paused=s["paused"],next_at=at,
                hold_new=at is not None,
                hold_hobby=at is not None and at-stamp<=2*MINUTE)


def advance(s,stamp,restart=False,*,q=None):
    if not s["enabled"]:
        return
    elapsed=stamp-s["last"]
    if elapsed<0:
        # Keep the high-water mark so a clock rollback cannot replay activities.
        s.update(share_candidate=None,share_draft=None)
        if restart:
            s["chatting"]=False
        return
    if restart or elapsed>5*MINUTE:
        homecoming.gap(s,stamp)
        s.update(last=stamp,gap_ms=max(0,elapsed),chatting=False,share_candidate=None,share_draft=None)
        log(s,stamp,"服务恢复" if restart else "调度中断")
        return
    # A social invitation may only originate in the tick that finished an activity.
    # Never store a queued invitation in backups, or replay one on restart.
    completed=None
    for _ in range(elapsed//MINUTE):
        s["last"]+=MINUTE
        t=s["last"]
        homecoming.step(s,t)
        current=local(t)
        interests.day_start(s,current.date().isoformat())
        hour=current.hour
        reason="自主安排"
        night=hour>=23 or hour<7
        old=s["activity"]
        at=upcoming(q,s.get("seed"),s,t)
        if night or s["energy"]<=10 or s["sleepiness"]>=95 or (old=="睡眠" and (s["energy"]<35 or s["sleepiness"]>25)):
            choice="睡眠"
        elif s["hunger"] and (s["appetite"]>=75 or (old=="进食" and s["appetite"]>10)):
            choice="进食"
        elif s["load"]>=75 or (old=="休息" and s["load"]>25):
            choice="休息"
        elif s["spent_minutes"]>=s["daily_minutes"]:
            choice="空闲"
            reason="今日活动额度用完"
            if old in interests.OPTIONS and s["remaining"]:
                s["paused"]=[old,s["remaining"]]
            s["remaining"]=0
        elif at is not None and (not s["remaining"] or at-t<=2*MINUTE):
            choice="空闲"
            reason="为提醒留出时间"
            if s["remaining"]:
                s["paused"]=[old,s["remaining"]]
                s["remaining"]=0
        elif s["remaining"]:
            choice=old
        elif s["paused"]:
            reason="恢复上次进度"
            choice,s["remaining"]=s["paused"]
            s["paused"]=None
        else:
            weights={}
            if q and s.get("stable_choices") and s["growth"]:
                import growth
                weights=growth.influences(s,growth.profile(q,s["seed"],s,t))
            choice,reason=interests.pick(s,t,weights)
            s["remaining"]=10 if choice=="发呆" else 30
        dreams.step(s,t,old,choice)
        if choice!=old:
            if choice in ("睡眠","进食","休息") and s["remaining"]:
                s["paused"]=[old,s["remaining"]]
                s["remaining"]=0
            s["activity"]=choice
            log(s,t,"作息调整" if choice in ("睡眠","进食","休息") else reason)
        if s["remaining"]:
            s["remaining"]-=1
        if choice in interests.OPTIONS:
            s["spent_minutes"]+=1
            bored=s["remaining"]==15 and (s["recent"].count(choice)>=3 or s["load"]>=65)
            if not s["remaining"] or bored:
                interests.finish(s,t,choice,bored)
                if not bored:
                    homecoming.completed(s,t,choice)
                    if s["visit_peers"] and s["autonomy"] and not s["chatting"]:
                        completed=(t,choice)
                if not bored and s.get("share_daily") and s["autonomy"] and not s["chatting"]:
                    s["share_candidate"]=dict(at=t,activity=choice)
                s["remaining"]=0
        resting=choice in ("睡眠","休息","发呆","空闲")
        report=s.get("mood_report")
        if report and t>report["at"]:
            # Rest or a chosen hobby helps a difficult feeling subside.
            if report["direction"]=="down" and not s["chatting"] and (
                    choice in ("睡眠","休息") or choice in s["interests"]):
                report["recovery"]+=MINUTE
            if t-report["at"]+report["recovery"]>=120*MINUTE:
                s.pop("mood_report",None)
        adjust(s,"energy",.21 if choice=="睡眠" else .04 if resting else -.12)
        adjust(s,"load",-2 if resting else .45)
        adjust(s,"sleepiness",-.28 if choice=="睡眠" else .095)
        if s["hunger"]:
            adjust(s,"appetite",-4.5 if choice=="进食" else .15)
    return completed


def configure(s,changes,stamp,*,paused=False,q=None):
    advance(s,stamp,q=q)
    # Never send an old draft under a new permission, price limit or activity policy.
    updated=changes.model_dump(exclude_none=True)
    video_fields={"auto_video","video_discuss","video_slots","video_microusd","enabled",
                  "autonomy","interests","explore","visit_peers","visit_provider","visit_door",
                  "share_daily","auto_diary","reflect","auto_reflect"}
    if any(updated[k]!=s.get(k) for k in video_fields & updated.keys()):
        s["video_version"]=s.get("video_version",0)+1
    if any(s.get(key)!=value for key,value in updated.items()
           if key not in ("auto_mood","mood_enabled","viewed_minutes","peer_memory","homecoming","away_minutes","visit_peers","visit_door","visit_provider")):
        s.update(share_candidate=None,share_draft=None)
    for key in ("video_discuss","auto_video","video_slots","video_microusd","natural_recall","stable_choices","plan_ahead","auto_mood","mood_enabled","auto_reflect","peer_memory","homecoming","away_minutes","share_model","daily_share_calls","daily_share_microusd"):
        if key in updated:
            s[key]=updated[key]
    if changes.visit_peers is not None:
        s["visit_peers"]=list(dict.fromkeys(changes.visit_peers))
    if changes.visit_door is not None:
        s["visit_door"]=changes.visit_door
    if changes.visit_provider is not None:
        s["visit_provider"]=changes.visit_provider
    if changes.autonomy is not None:
        s["autonomy"]=changes.autonomy
    if changes.share_daily is not None:
        s["share_daily"]=changes.share_daily
    if changes.growth is not None:
        s["growth"]=changes.growth
    if changes.reflect is not None:
        s["reflect"]=changes.reflect
    if changes.auto_diary is not None:
        s["auto_diary"]=changes.auto_diary
    if changes.dreams is not None:
        s["dreams"]=changes.dreams
        if not changes.dreams:
            s.pop("sleep_episode",None)
            s.update(interactions=0,viewed_minutes=0)
    if changes.viewed_minutes is not None and s["dreams"]:
        s["viewed_minutes"]=changes.viewed_minutes
    if changes.daily_minutes is not None:
        s["daily_minutes"]=changes.daily_minutes
    if changes.explore is not None:
        s["explore"]=changes.explore
    if changes.enabled is not None and changes.enabled!=s["enabled"]:
        s.update(enabled=changes.enabled,last=stamp)
        log(s,stamp,"启用" if changes.enabled else "暂停")
    homecoming.configure(s,stamp,paused)
    if not (s["enabled"] and s["autonomy"] and s["auto_mood"] and s["mood_enabled"]):
        s.pop("mood_report",None)
    if not s["enabled"] or not s["autonomy"] or not s["share_daily"]:
        s["share_candidate"]=None
    if changes.hunger is not None:
        s["hunger"]=changes.hunger
        if not s["hunger"]:
            s["appetite"]=0
    if changes.interests:
        s["interests"]=list(dict.fromkeys(changes.interests))
    if not s["explore"]:
        if s["paused"] and s["paused"][0] not in s["interests"]:
            s["paused"]=None
        if s["activity"] in interests.OPTIONS and s["activity"] not in s["interests"]:
            s.update(activity="空闲",remaining=0)


@contextmanager
def interrupt(db,r,clock,outcome=None):
    stamp=clock()
    with db() as q:
        s=load(q,r,stamp)
        if s["enabled"]:
            s["cues"]=interests.evidence(q,r)
            advance(s,stamp,q=q)
            s.update(video_version=s.get("video_version",0)+1,chatting=True,share_candidate=None,share_draft=None)
            log(s,stamp,"对话打断")
            save(q,r,s)
    if not s["enabled"]:
        yield "",s,stamp
        return
    try:
        yield (f"本地时间{local(stamp):%Y-%m-%d %H:%M}，我刚才的模拟活动是{s['activity']}，"
               f"精力{s['energy']:.0f}，困意{s['sleepiness']:.0f}，"
               f"上次服务中断约{s['gap_ms']//MINUTE}分钟。模拟活动不代表真实外部操作。"),s,stamp
    finally:
        end=clock()
        with db() as q:
            s["chatting"]=False
            if outcome and s["dreams"]:
                s["interactions"]=min(100,s["interactions"]+1)
            if outcome and outcome[0] in ("pass","later"):
                advance(s,end,q=q)
                log(s,end,"暂缓交谈，继续活动")
            else:
                s["last"]+=max(0,end-max(stamp,s["last"]))
                log(s,end,"对话结束，恢复进度")
            s["share_candidate"]=None
            save(q,r,s)
