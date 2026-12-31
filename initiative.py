"""One resident's local scheduling decisions. Caller owns the resident lock."""
import uuid

import promises
import budget
import life
import relationship
import contact

WINDOW=2*life.MINUTE
PROMPTS={
    "阅读":"我刚读完一段。你最近有特别喜欢的书吗？",
    "绘画":"我刚画了一会儿。下次想画画我们的小屋。",
    "散步":"我刚散完步回来，想找你聊两句。",
    "听音乐":"我刚听了会儿音乐。你今天想听什么？",
    "照料植物":"我刚照料完小屋里的植物，想跟你分享一下。",
}


def reservation(q,r,stamp):
    # Also protect overdue reminders not yet picked up by the independent worker.
    rows=q("""SELECT id,slack FROM promise WHERE resident=? AND
         ((state='pending' AND planned<=?) OR (state IN ('ready','read') AND queued>?))
         ORDER BY CASE WHEN slack=0 THEN 0 ELSE 1 END,planned,id LIMIT 1""",
         r,stamp+WINDOW,stamp-WINDOW)
    if rows:
        return "严格提醒" if not rows[0]["slack"] else "弹性提醒"


def note(s,stamp,task,reason):
    log=s.setdefault("decisions",[])
    if log and (log[-1]["task"],log[-1]["reason"])==(task,reason):
        return
    log.append(dict(at=stamp,task=task,reason=reason))
    del log[:-40]


# Fixed alternatives for local operation. They never claim an external action.
ALTERNATES={
    "阅读":("我刚读到一半，想停下来回味一下。","我今天安静读了一会儿，挺喜欢这种节奏的。"),
    "绘画":("我刚画完几笔，想试试换种颜色。","我画了一会儿，忽然想把窗边的光也画进去。"),
    "散步":("我散步回来了，脑子里清静了些。","我今天走得慢了点，倒也挺舒服的。"),
    "听音乐":("我刚听完音乐，还想再安静坐一会儿。","我听了会儿歌，突然很想跟你聊聊喜欢的旋律。"),
    "照料植物":("我刚照顾完植物，想给窗边再添点绿。","我又去看了看小屋里的植物，心情挺好。"),
}


def timely(candidate,stamp):
    return (0<=stamp-candidate["at"]<30*life.MINUTE
            and life.local(stamp).date()==life.local(candidate["at"]).date())


def quiet(s,stamp):
    return s["chatting"] or s["activity"]=="睡眠" or not 7<=life.local(stamp).hour<23


def tired(s):
    return s["energy"]<30 or s["load"]>=70 or s["activity"] in ("进食","休息")


def motivation(q,r,s,name,stamp):
    """Use timestamps, not private conversation content. Silence never reduces trust."""
    turns=q("""SELECT created FROM turn WHERE resident=? AND created>? AND created<=?
               ORDER BY created DESC LIMIT 3""",r,stamp-4*60*life.MINUTE,stamp)
    if turns and stamp-turns[0]["created"]<60*life.MINUTE:
        return False,"一小时内聊过，留点空间"
    points=2
    factors=[]
    if name not in s.get("share_times",{}):
        points+=1
        factors.append("新话题")
    if name in s["cues"]:
        points+=2
        factors.append("自己提过的兴趣")
    previous=s.get("share")
    for condition,reason in (
            (turns,"最近有交流"), (len(turns)>=3,"交流频繁"),
            (previous and stamp-previous["queued"]<36*60*life.MINUTE,"刚分享过"),
            (s["today"].get(name,0)>1,"今天重复做过"),
            (s["energy"]<55,"精力一般"), (s["load"]>=50,"负荷偏高")):
        if condition:
            points-=1
            factors.append(reason)
    return points>=2,"、".join(factors) or "状态合适"


def put(s,candidate,stamp,body,source):
    name=candidate["activity"]
    s.setdefault("share_times",{})[name]=stamp
    if s.get("away"):
        # Only later completions are fresh material for a return summary.
        s["away"]["completed"].pop(name,None)
    counts=s.setdefault("share_counts",{})
    counts[name]=counts.get(name,0)+1
    s["share"]=dict(id=uuid.uuid4().hex,completed_at=candidate["at"],day=life.local(stamp).date().isoformat(),
                    queued=stamp,activity=name,body=body,read=False,source=source)
    note(s,stamp,"分享","已入箱")


def valid_draft(q,r,s,draft,stamp):
    if (not s["enabled"] or not s["share_daily"] or not s["autonomy"] or not s["share_model"]
            or not timely(draft,stamp) or quiet(s,stamp) or tired(s)
            or relationship.latest(q,r)["paused"] or reservation(q,r,stamp)):
        return False
    return not q("""SELECT 1 FROM contact WHERE resident=?
                    AND state IN ('pending','ready') LIMIT 1""",r)


def claim(q,r,s,stamp,key):
    draft=s.get("share_draft")
    if not draft or draft["id"]!=key or draft.get("sending"):
        return None
    if not valid_draft(q,r,s,draft,stamp):
        s["share_draft"]=None
        note(s,stamp,"分享","情况变化，取消草稿")
        return None
    # Only allow fixed activity names and bounded numbers to leave the house.
    name=draft["activity"]
    if name not in PROMPTS:
        s["share_draft"]=None
        return None
    messages=[
        dict(role="system",content="你是小屋居民。刚完成一项模拟活动，决定是否想给屋主留一句话。"
             "不想分享就只回 SKIP。愿意时用我开头，单行中文，最多 100 字。"
             "仅谈自己的活动与感受，不编造外部事件、约定、操作或他人的状态。"),
        dict(role="user",content=f"刚完成{name}，精力{int(s['energy'])}/100，负荷{int(s['load'])}/100。")]
    route,reason=budget.reserve(s,stamp,key)
    if reason:
        s["share_draft"]=None
        note(s,stamp,"分享",reason)
        return None
    draft["sending"]=True
    s["share_attempt_at"]=stamp
    note(s,stamp,"分享","已预留额度，开始撰写")
    return route,messages


def finish(q,r,s,stamp,key,route,body):
    skipped=budget.settle(q,r,s,key,route)
    draft=s.get("share_draft")
    if not draft or draft["id"]!=key:
        note(s,stamp,"分享","草稿已取消，丢弃晚到结果")
        return
    s["share_draft"]=None
    if skipped=="budget_blocked":
        note(s,stamp,"分享","全屋预算限制，已退回留言额度")
    elif not valid_draft(q,r,s,draft,stamp):
        note(s,stamp,"分享","状态变化，丢弃晚到结果")
    elif body=="SKIP":
        note(s,stamp,"分享","自己决定不发")
    elif not body:
        note(s,stamp,"分享","生成失败，不补发")
    elif not (body.startswith("我") and 2<=len(body)<=100 and body.isprintable()):
        note(s,stamp,"分享","格式不符，不补发")
    else:
        put(s,draft,stamp,body,"model")


def run(q,r,s,stamp):
    """Coordinate optional messages only. Never dispatch, cancel or reschedule a promise."""
    candidate=s.get("share_candidate")
    if s.get("share_draft") and not timely(s["share_draft"],stamp):
        s["share_draft"]=None
    if candidate and (not s["share_daily"] or not timely(candidate,stamp)):
        s["share_candidate"]=candidate=None
        note(s,stamp,"分享","已关闭或超过分享时段")
    if not s["enabled"] or not s["autonomy"] or relationship.latest(q,r)["paused"]:
        s["share_draft"]=None
        s["share_candidate"]=None
        contact.cancel(q,r)
        note(s,stamp,"主动联系","屋主暂停或自主联系关闭")
        return
    contact.expire(q,r,stamp)
    follow=q("""SELECT source,due,state FROM contact WHERE resident=? AND state IN ('pending','ready')
                ORDER BY CASE WHEN state='pending' THEN 0 ELSE 1 END,due,source LIMIT 1""",r)
    if not follow and not candidate:
        return
    if follow:
        s["share_candidate"]=None
        if follow[0]["state"]=="ready" or follow[0]["due"]>stamp:
            if candidate:
                note(s,stamp,"分享","已有回访，取消分享")
            return
    task="回访" if follow else "分享"
    if quiet(s,stamp):
        note(s,stamp,task,"正在聊天或休息，暂缓")
        return
    reason=reservation(q,r,stamp)
    if reason:
        note(s,stamp,task,reason+"优先，暂缓")
        return
    if follow:
        q("""UPDATE contact SET state='ready',queued=? WHERE resident=? AND source=?
             AND state='pending' AND due<=?""",stamp,r,follow[0]["source"],stamp)
        note(s,stamp,task,"已入箱")
        return
    day=life.local(stamp).date().isoformat()
    previous=s.get("share")
    if previous and (not previous["read"] or previous["day"]>=day
                     or stamp-previous["queued"]<12*60*life.MINUTE):
        s["share_candidate"]=None
        note(s,stamp,task,"已有未读分享或未达到间隔")
        return
    if tired(s):
        note(s,stamp,task,"精力或状态不适合，暂缓")
        return
    name=candidate["activity"]
    recent=s.setdefault("share_times",{})
    if name in recent and stamp-recent[name]<7*24*60*life.MINUTE:
        s["share_candidate"]=None
        note(s,stamp,task,"同一活动七天内不重复分享")
        return
    s["share_candidate"]=None
    wants,why=motivation(q,r,s,name,stamp)
    if not wants:
        note(s,stamp,task,"这次不发，"+why)
        return
    if s["share_model"]:
        last=s.get("share_attempt_at")
        if s.get("share_draft") or (last is not None and stamp-last<3*60*life.MINUTE):
            note(s,stamp,task,"已有草稿或三小时内尝试过")
            return
        key=uuid.uuid4().hex
        s["share_draft"]=dict(**candidate,id=key)
        note(s,stamp,task,"准备写留言，"+why)
        return key
    note(s,stamp,task,"采用本地留言，"+why)
    choices=(PROMPTS[name],*ALTERNATES[name])
    count=s.get("share_counts",{}).get(name,0)
    put(s,candidate,stamp,choices[count%len(choices)],"local")


def inbox(q,r,stamp):
    rows=q("""SELECT id,body,queued,planned,slack,due FROM promise WHERE resident=? AND state='ready'
              ORDER BY CASE WHEN slack=0 THEN 0 ELSE 1 END,planned,id""",r)
    result=[dict(kind="promise",**row,**promises.review(row)) for row in rows]
    result.extend(dict(kind="contact",**row) for row in q(
        "SELECT source AS id,body,queued FROM contact WHERE resident=? AND state='ready' ORDER BY queued,source",r))
    share=life.load(q,r,stamp).get("share")
    if share and not share["read"]:
        result.append(dict(kind="share",**share))
    return result
