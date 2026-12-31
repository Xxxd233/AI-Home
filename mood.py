"""Read-only simulation. Owner annotations are the only long-term inputs."""
import json
import dreams
import life

DAY=dreams.DAY
WEIGHT={"kept":2,"cooperate":2,"broken":-2,"disagree":-1}
DREAM={"着急":-1,"好奇":0.5,"安心":1}


def evidence(rows,stamp):
    # Remove resolved incidents before applying caps. A repair is not a bonus.
    resolved=set()
    effects=[]
    for row in rows:  # newest first
        age=stamp-row["created"]
        if not 0<=age<14*DAY:
            continue
        data=json.loads(row["detail"])
        event=data.get("event")
        if not event:
            continue
        kind=event["kind"]
        if kind=="repair":
            resolved.add(event.get("resolves"))
            continue
        if (kind not in WEIGHT or data.get("cue") or data.get("repeat")
                or event.get("confidence",0)<.75):
            continue
        effects.append((row,event))
    return effects,resolved


def calculate(rows,stamp):
    # Keep the earliest occurrence. Repeating it cannot renew its lifetime.
    daily={}
    reasons=[]
    effects,resolved=evidence(rows,stamp)
    for row,event in reversed(effects):
        if row["repeated"]:
            continue
        if event["id"] in resolved:
            continue
        age=stamp-row["created"]
        amount=WEIGHT[event["kind"]]*event["importance"]*event["confidence"]
        day=row["day_key"]
        positive,negative=daily.setdefault(day,[0,0])
        amount=max(-3-negative,min(3-positive,amount))
        if not amount:
            continue
        daily[day][int(amount<0)]+=amount
        brief=amount*max(0,1-age/(6*dreams.HOUR))
        trend=amount*(1-age/(14*DAY))
        reasons.append(dict(source=row["source"],kind=event["kind"],at=row["created"],
                            brief=round(brief,4),trend=round(trend,4)))
    sustained=len(daily)>=3
    for item in reasons:
        if not sustained:
            item["trend"]=0
    return reasons,len(daily)


def profile(q,r,s,stamp):
    if not (s["enabled"] and s.get("mood_enabled")):
        return dict(enabled=False)
    rows=q("""SELECT a.source,a.day_key,a.created,a.detail,
              EXISTS(SELECT 1 FROM relationship_log b WHERE b.resident=a.resident
                  AND b.event_id IS NOT NULL AND b.fingerprint=a.fingerprint
                  AND b.ordinal<a.ordinal AND b.created<=a.created AND b.created>a.created-?) AS repeated
              FROM relationship_log a WHERE a.resident=? AND a.event_id IS NOT NULL
              AND a.created>? AND a.created<=? ORDER BY a.ordinal DESC""",14*DAY,r,stamp-14*DAY,stamp)
    reasons,days=calculate(rows,stamp)
    brief=sum(x["brief"] for x in reasons)
    trend=sum(x["trend"] for x in reasons)
    local={}
    if 0<=stamp-s["last"]<=5*life.MINUTE:
        if s["energy"]<30 or s["sleepiness"]>=75 or s["load"]>=70:
            local["疲惫"]=-.6
        elif s["activity"] in s["interests"]:
            local["兴趣活动"]=.4
        if s["dreams"] and s["activity"]!="睡眠":
            feeling=dreams.afterglow(q,r,stamp)
            if feeling:
                local["梦醒余绪"]=DREAM[feeling["mood"]]*(feeling["until"]-stamp)/(feeling["until"]-feeling["woke"])
    short=round(max(-4,min(4,brief+sum(local.values()))),3)
    long=round(max(-2,min(2,trend/4)),3)
    return dict(enabled=True,at=stamp,short=short,long=long,days=days,
                local={k:round(v,3) for k,v in local.items()},events=reasons)


def hint(view):
    if not view["enabled"]:
        return ""
    score=view["short"]+view["long"]
    if abs(score)<.5:
        return ""
    feeling="我此刻心情比较轻松。" if score>0 else "我此刻想放慢一点节奏。"
    return "模拟心情，仅供调整语气。"+feeling+"不推断原因，不归咎对方，不要求安慰，不改变事实和约定。"
