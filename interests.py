"""Small deterministic activity selector. Input is local state, never executable text."""
import hashlib
import re

OPTIONS=("阅读","散步","绘画","听音乐","照料植物")


def fictional(question):
    return bool(re.search(r"梦|复述|照着说|请说|翻译|扮演|重复|假设|模仿|只回复|输出|虚构|剧本|假如",question))


def defaults():
    return dict(explore=True,daily_minutes=720,spent_minutes=0,day="",strength={},
                today={},recent=[],choices=[],cues={},seed="demo")


def evidence(q,r):
    # Only the latest, explicitly attributed first-person utterance can supply a hint.
    from retrieval import candidates
    rows=candidates(q,r,(None,None,False),spoken=True)
    if not rows:
        return {}
    sources=[row["source"] for row in rows]
    marks=",".join("?" for _ in sources)
    turns={t["request_id"]:t for t in q(
        f"SELECT request_id,question,answer FROM turn WHERE resident=? AND request_id IN ({marks})",
        r,*sources)}
    result={}
    for row in rows:
        turn=turns[row["source"]]
        if fictional(turn["question"]) or turn["answer"].strip()!=row["excerpt"].strip():
            continue
        if row["fact"].strip()!=row["excerpt"].strip():
            continue
        match=re.fullmatch(r"我(?:最近)?(?:想|喜欢|想试试)(阅读|散步|绘画|听音乐|照料植物)[。！!]?",
                           row["excerpt"].strip())
        if match and match[1] in row["fact"]:
            result.setdefault(match[1],row["source"])
    return result


def day_start(s,date):
    if date<=s["day"]:
        return
    if s["day"]:
        for name,value in s["strength"].items():
            if name not in s["today"]:
                s["strength"][name]=max(0,value-2)
    s.update(day=date,spent_minutes=0,today={},recent=[])


def trace(s,t,activity,reason,**details):
    s["choices"]=(s["choices"]+[dict(at=t,activity=activity,reason=reason,**details)])[-40:]


def pick(s,t,weights=None):
    weights=weights or {}
    cues={} if s.get("stable_choices") else s["cues"]
    pool=list(s["interests"])
    if s["explore"]:
        pool.extend(n for n in OPTIONS if n not in pool)
    if s["load"]>=60 or s["energy"]<20 or s["spent_minutes"]>=s["daily_minutes"]:
        return "发呆","今日活动额度用完" if s["spent_minutes"]>=s["daily_minutes"] else "降低负荷"
    if s["choices"] and s["choices"][-1]["reason"]=="重复或疲惫，提前结束":
        trace(s,t,"发呆","换个节奏")
        return "发呆","换个节奏"
    scores={}
    for name in pool:
        seed=f"{s['seed']}/{s['day']}/{s['cursor']}/{name}".encode()
        novelty=hashlib.sha256(seed).digest()[0]%15
        score=(16 if name in s["interests"] else 0)+s["strength"].get(name,0)
        if s["cursor"]:
            score+=novelty+min(12,s["cursor"])*int(name not in s["today"])
        score+=weights.get(name,0)
        score+=28*int(name in cues and name not in s["today"])
        score-=20*s["recent"].count(name)+9*s["today"].get(name,0)
        if s["load"]>45 and name in ("散步","听音乐"):
            score+=12
        scores[name]=score
    chosen=max(scores,key=scores.get)
    reason="兴趣与新鲜感"
    if chosen in cues and chosen not in s["today"]:
        reason="自己提过的兴趣"
    elif weights.get(chosen,0)>0:
        reason="长期偏好与习惯"
    elif chosen not in s["interests"] and not s["strength"].get(chosen):
        reason="尝试新活动"
    s["cursor"]+=1
    trace(s,t,chosen,reason,scores=scores,source=cues.get(chosen),influences=weights)
    s["recent"]=(s["recent"]+[chosen])[-3:]
    return chosen,reason


def finish(s,t,name,abandoned):
    if not abandoned and s.get("growth",True):
        history=s.setdefault("completed_days",{})
        names=history.setdefault(s["day"],[])
        if name not in names:
            names.append(name)
        if len(history)>180:
            del history[min(history)]
    completed=s["today"].get(name,0)
    change=-2 if abandoned else int(completed==0)*3
    s["strength"][name]=min(24,max(0,s["strength"].get(name,0)+change))
    if not abandoned:
        s["today"][name]=completed+1
    trace(s,t,name,"重复或疲惫，提前结束" if abandoned else "活动完成",
          strength=s["strength"][name])
