"""Derive a revisable self-description without rewriting persona or memory."""
from collections import defaultdict
from datetime import date
import re

import interests
import life

PERIOD=180
VALUES=("守信","诚实","自由","独处","合作","公平","好奇心","创造力","隐私","耐心")
SELF_QUERY=re.compile(r"最近有什么习惯|你有什么习惯|你怎么看自己|你觉得自己|你看重什么|你最在意什么|你的价值观|你有什么变化|你有什么爱好")


def prompted(question):
    # Reject explicit requests to agree or recite a preference, including old notes.
    compact=re.sub(r"[\W_]+","",question)
    return bool(SELF_QUERY.search(compact) or interests.fictional(compact) or
                re.search(r"开玩笑|逗你|跟我说|跟我念|照着念|同意我|顺着我|你必须|你应该喜欢|"
                          r"你要喜欢|你得喜欢|承认你|说你喜欢|说你不喜欢|回答我喜欢",compact))


def statement(text):
    text=text.strip().rstrip("。！!")
    match=re.fullmatch(r"我(?:现在|最近)?(喜欢|不喜欢|不再喜欢)(.+)",text)
    if match and match[2] in interests.OPTIONS:
        return "preference",match[2],match[1]=="喜欢"
    match=re.fullmatch(r"我(?:现在|一直)?(很看重|更看重|看重|重视|不再看重|不太看重)(.+)",text)
    if match and match[2] in VALUES:
        return "value",match[2],not match[1].startswith("不")


def habit_view(state,today):
    habits=[]
    for name in interests.OPTIONS:
        dates=[d for d,items in state.get("completed_days",{}).items()
               if name in items and 0<=(today-date.fromisoformat(d)).days<30]
        if len(dates)>=8 and (date.fromisoformat(max(dates))-date.fromisoformat(min(dates))).days>=14:
            habits.append(dict(topic=name,dates=sorted(dates),
                               text=f"我最近一个月有 {len(dates)} 天完成了{name}活动。"))
    return habits


def derive(rows,today):
    # One vote per local date and topic. Identical questions don't add new evidence.
    groups=defaultdict(dict)
    seen=set()
    for row in rows:
        parsed=statement(row["answer"])
        if not parsed or prompted(row["question"]):
            continue
        day=life.local(row["created"]).date()
        if not 0<=(today-day).days<PERIOD:
            continue
        kind,name,positive=parsed
        key=(kind,name,positive,re.sub(r"[\W_]+","",row["question"].casefold()))
        if key in seen:
            continue
        seen.add(key)
        groups[kind,name][day]=(positive,row["source"])
    result=[]
    for (kind,name),days in sorted(groups.items()):
        changes=[]
        run=[]
        for day,(positive,source) in sorted(days.items()):
            if run and run[-1][1]!=positive:
                run=[]
            run.append((day,positive,source))
            if len(run)>=3 and (day-run[0][0]).days>=7 and (
                    not changes or changes[-1]["positive"]!=positive):
                changes.append(dict(date=day.isoformat(),positive=positive,
                                    sources=[x[2] for x in run]))
        if not changes:
            continue
        current=changes[-1]["positive"]
        unsettled=run[-1][1]!=current
        if unsettled:
            text=f"我对{name}的想法最近有些变化，还没想定。"
        else:
            verb=("喜欢" if current else "不太喜欢") if kind=="preference" else (
                "看重" if current else "不太看重")
            text=f"我目前{verb}{name}。"
        result.append(dict(kind=kind,topic=name,text=text,unsettled=unsettled,
                           changes=changes,recent_sources=[x[2] for x in run[-3:]]))
    return result


def profile(q,r,state,stamp):
    today=life.local(stamp).date()
    rows=q("""SELECT t.created,t.question,t.answer,m.source,e.excerpt,m.fact FROM memory m
        JOIN turn t ON t.resident=m.resident AND t.request_id=m.source
        JOIN memory_evidence e ON e.resident=m.resident AND e.topic=m.topic AND e.revision=m.revision
        WHERE m.resident=? AND e.kind='spoken' AND e.speaker='assistant'
        AND m.fact<>'' AND t.created BETWEEN ? AND ?
        AND NOT EXISTS (SELECT 1 FROM memory z LEFT JOIN memory_evidence ze
          ON ze.resident=z.resident AND ze.topic=z.topic AND ze.revision=z.revision
          WHERE z.resident=m.resident AND z.topic=m.topic AND z.revision>m.revision
          AND (z.fact='' OR (z.source=m.source AND COALESCE(ze.kind,'legacy')<>'dream')))
        ORDER BY t.created,t.ordinal""",r,stamp-(PERIOD+1)*86400000,stamp)
    return dict(as_of=today.isoformat(),habits=habit_view(state,today),views=derive((row for row in rows if row["answer"].strip()==row["excerpt"].strip()==row["fact"].strip()),today))


def context(profile):
    return " ".join(x["text"] for x in profile["views"]+profile["habits"])


def observe(q,r,turn):
    """Capture at most one narrow, standalone self-statement per topic and local day."""
    from home_memory import Note, save_note
    parsed=statement(turn["answer"])
    if not parsed or len(turn["answer"])>80 or prompted(turn["question"]):
        return
    _,name,_=parsed
    topic="自述·"+name
    previous=q("""SELECT m.fact,m.created,e.kind FROM memory m LEFT JOIN memory_evidence e
       ON e.resident=m.resident AND e.topic=m.topic AND e.revision=m.revision
       WHERE m.resident=? AND m.topic=? AND COALESCE(e.kind,'legacy')<>'dream'
       ORDER BY m.revision DESC LIMIT 1""",r,topic)
    if previous:
        row=previous[0]
        if not row["fact"] or row["kind"]!="spoken" or life.local(row["created"]).date()>=life.local(turn["created"]).date():
            return
    save_note(q,r,Note(topic=topic,fact=turn["answer"].strip(),kind="spoken",speaker="assistant",
                       excerpt=turn["answer"].strip(),source=turn["request_id"]),turn["created"])


def influences(state, profile):
    """Bounded nudges, never permission to expand the activity pool."""
    if not (state["enabled"] and state["growth"] and state.get("stable_choices")):
        return {}
    weights = {habit["topic"]: 3 for habit in profile["habits"]}
    for view in profile["views"]:
        if view["kind"] != "preference":
            continue
        name = view["topic"]
        if view["unsettled"]:
            weights.pop(name, None)
        elif view["changes"][-1]["positive"]:
            weights[name] = 8 + weights.get(name, 0)
        else:
            weights[name] = -8
    return {name: value for name, value in weights.items()
            if state["explore"] or name in state["interests"]}
