"""One resident's local scheduling decisions. Caller owns the resident lock."""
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


def run(q,r,s,stamp):
    """Coordinate optional messages only. Never dispatch, cancel or reschedule a promise."""
    candidate=s.get("share_candidate")
    if candidate and (not s["share_daily"] or not 0<=stamp-candidate["at"]<30*life.MINUTE
                      or life.local(stamp).date()!=life.local(candidate["at"]).date()):
        s["share_candidate"]=candidate=None
        note(s,stamp,"分享","已关闭或超过分享时段")
    if not s["autonomy"] or relationship.latest(q,r)["paused"]:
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
    if s["chatting"] or s["activity"]=="睡眠" or not 7<=life.local(stamp).hour<23:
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
    if s["energy"]<30 or s["load"]>=70 or s["activity"] in ("进食","休息"):
        note(s,stamp,task,"精力或状态不适合，暂缓")
        return
    name=candidate["activity"]
    recent=s.setdefault("share_times",{})
    if name in recent and stamp-recent[name]<7*24*60*life.MINUTE:
        s["share_candidate"]=None
        note(s,stamp,task,"同一活动七天内不重复分享")
        return
    recent[name]=stamp
    s["share"]=dict(id=str(candidate["at"]),day=day,queued=stamp,activity=name,
                    body=PROMPTS[name],read=False)
    s["share_candidate"]=None
    note(s,stamp,task,"已入箱")


def inbox(q,r,stamp):
    rows=q("""SELECT id,body,queued,planned,slack FROM promise WHERE resident=? AND state='ready'
              ORDER BY CASE WHEN slack=0 THEN 0 ELSE 1 END,planned,id""",r)
    result=[dict(kind="promise",**row) for row in rows]
    result.extend(dict(kind="contact",**row) for row in q(
        "SELECT source AS id,body,queued FROM contact WHERE resident=? AND state='ready' ORDER BY queued,source",r))
    share=life.load(q,r,stamp).get("share")
    if share and not share["read"]:
        result.append(dict(kind="share",**share))
    return result
