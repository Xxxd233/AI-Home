"""Owner-curated local MP4 shelf. Selections are ephemeral, costs survive restarts."""
import hashlib
import json
import os
import threading
import uuid

from fastapi import HTTPException
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import gateway
import initiative
import life
import reflection
import relationship
import rooms
import social
import spending
import watching
from store import db, now

choices = {}
busy = threading.Lock()
DAY = 86400000


class Clip(BaseModel):
    digest: str = Field(pattern="^[0-9a-f]{64}$")
    topic: life.Interest


class Shelf(BaseModel):
    clips: list[Clip] = Field(min_length=1, max_length=64)


def free(q,r,s,t):
    return (s["enabled"] and s["autonomy"] and s["auto_video"]
            and s["video_slots"] and s["video_microusd"]
            and rooms.alone(r) and not rooms.outing
            and not initiative.quiet(s,t) and not initiative.tired(s)
            and not s["share_draft"] and not s["share_candidate"]
            and not initiative.reservation(q,r,t) and not life.upcoming(q,r,s,t)
            and not relationship.latest(q,r)["paused"]
            and not q("SELECT 1 FROM turn WHERE resident=? AND created>? LIMIT 1",r,t-10*life.MINUTE)
            and not q("SELECT 1 FROM contact WHERE resident=? AND state IN ('pending','ready') LIMIT 1",r)
            and not q("SELECT 1 FROM reflection WHERE resident=? AND status='running' LIMIT 1",r))


def within(q,r,s,t,dispatch=False):
    _,start,end=spending.day_bounds(t)
    rows=q("""SELECT status,charge_microusd,reserved_microusd,created FROM attempt
              WHERE resident=? AND stage='screening' AND created>=? AND created<?""",r,start,end)
    active=[a for a in rows if a["status"] not in spending.SKIPPED]
    if len(active) >= s["video_slots"] + int(dispatch):
        return False
    total=0
    for a in active:
        if a["status"]=="pending" and dispatch:
            value=a["reserved_microusd"]
        else:
            value=a["charge_microusd"]
            if t-a["created"]<60*life.MINUTE:
                return False
        if value is None:
            return False
        total+=value
    return total<=s["video_microusd"] if dispatch else total<s["video_microusd"]


def choose(r,shelf,lock,get):
    with lock(r),rooms.guard,db() as q:
        get(q,r)
        t=now()
        s=life.load(q,r,t)
        if busy.locked() or not free(q,r,s,t) or not within(q,r,s,t,False):
            return None
        seen={row["request_id"] for row in q("""SELECT request_id FROM attempt
            WHERE resident=? AND stage='screening' AND created>? AND status NOT IN
            ('budget_blocked','cancelled','unconfigured','cooldown')""",r,t-7*DAY)}
        pool=[c for c in shelf.clips if "screen:"+c.digest not in seen
              and (s["explore"] or c.topic in s["interests"])]
        if not pool:
            return None
        selected=max(pool,key=lambda c: (int(c.topic in s["interests"])*16+
                     s["strength"].get(c.topic,0),c.digest))
        choices[r]=(selected.digest,selected.topic,t,s.get("video_version",0))
        return selected


def play(r,digest,data,lock,get):
    if hashlib.sha256(data).hexdigest()!=digest:
        raise HTTPException(422,"文件与选片不符")
    if not busy.acquire(blocking=False):
        raise HTTPException(429,"已有自主观影任务")
    try:
        return process(r,digest,data,lock,get)
    finally:
        busy.release()


def process(r,digest,data,lock,get):
    try:
        routes=gateway.providers("VIDEO_PROVIDERS")
    except RuntimeError:
        raise HTTPException(409,"视频线路配置无效") from None
    if len(routes)!=1:
        raise HTTPException(409,"请配置一条视频线路")
    with lock(r),rooms.guard,db() as q:
        persona=get(q,r)["persona"]
        choice=choices.get(r)
        t=now()
        s=life.load(q,r,t)
        if (not choice or choice[3]!=s.get("video_version",0) or choice[0]!=digest or not 0<=t-choice[2]<120000
                or not free(q,r,s,t) or not within(q,r,s,t)):
            raise HTTPException(409,"当前不适合观影，请重新选片")
        choices.pop(r)
        topic=choice[1]
        version=s.get("video_version",0)
    def valid(q,s,t):
        return (s.get("video_version",0)==version and free(q,r,s,t)
                and (s["explore"] or topic in s["interests"]))
    def authorize(day):
        with lock(r),rooms.guard,db() as q:
            stamp=now()
            state=life.load(q,r,stamp)
            return (day==spending.day_bounds(stamp)[0] and valid(q,state,stamp)
                    and within(q,r,state,stamp,True)
                    and spending.permits_dispatch(q,stamp,require_limit=True))
    result,model=watching.analyze(r,"screen:"+digest,data,routes[0],False,persona,
                                  "screening",authorize=authorize)
    peers=[]
    with lock(r),rooms.guard,db() as q:
        t=now()
        s=life.load(q,r,t)
        if not valid(q,s,t):
            return {"status":"interrupted"}
        impression=result["impression"]
        if s["dreams"]:
            s["viewed_minutes"]=min(1440,s["viewed_minutes"]+1)
        last=s.get("share")
        day=life.local(t).date().isoformat()
        if (s["share_daily"] and topic in s["interests"]
                and (not last or (last["read"] and last["day"]<day and t-last["queued"]>=DAY))
                and t-s.get("share_times",{}).get("观影",t-7*DAY)>=7*DAY
                and initiative.motivation(q,r,s,"观影",t)[0]):
            initiative.put(s,dict(at=t,activity="观影"),t,
                           "我刚看了一个短片的抽样画面。我的想法是："+impression,"screening")
        elif s["visit_peers"] and s.get("video_discuss"):
            peers=s["visit_peers"]
        if s["auto_diary"] and os.getenv("AUTO_MEMORY","1")=="1" and not peers:
            source="screen_"+uuid.uuid4().hex
            fact="我看了短片的抽样画面。我的观后感："+impression
            n=q("SELECT COALESCE(MAX(ordinal),0)+1 AS n FROM turn WHERE resident=?",r)[0]["n"]
            q("INSERT INTO turn VALUES(?,?,?,?,?,?,?,?)",r,source,n,"【自主观影日记】",fact,model,"[]",t)
            q("INSERT INTO chat_options VALUES(?,?,?)",r,source,json.dumps(dict(screening=digest)))
            if s["reflect"] and topic in s["interests"]:
                try:
                    _,_,identity=reflection.screening_routes(model)
                except (ValueError,RuntimeError):
                    initiative.note(s,t,"观影反思","缺少明确授权或线路冲突，未入队")
                else:
                    q("UPDATE chat_options SET options=? WHERE resident=? AND request_id=?",
                      json.dumps(dict(screening=digest,review_identity=identity)),r,source)
                    reflection.offer(q,r,dict(created=t,request_id=source),None,digest)
        initiative.note(s,t,"自主观影","已观看"+topic+"类短片抽帧")
        life.save(q,r,s)
    if peers:
        social.schedule([(r,peers,t,"观影")],lock,now,video_version=version)
    return dict(status="watched",impression=impression)


@gateway.bounded_upload
async def receive(request,r,digest,lock,get):
    if request.headers.get("content-type")!="video/mp4":
        raise HTTPException(415)
    data=bytearray()
    async for chunk in gateway.upload_chunks(request):
        if len(data)+len(chunk)>16*1024*1024:
            raise HTTPException(413)
        data.extend(chunk)
    return await run_in_threadpool(play,r,digest,data,lock,get)
