"""One resident's perspective on the household owner. No model calls."""
import hashlib
import json
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from retrieval import norm

SCHEMA = """CREATE TABLE IF NOT EXISTS relationship_log(
 resident TEXT NOT NULL, source TEXT NOT NULL, ordinal INTEGER NOT NULL,
 day_key TEXT NOT NULL, fingerprint TEXT NOT NULL, event_id TEXT,
 kind TEXT NOT NULL, created BIGINT NOT NULL, detail TEXT NOT NULL,
 PRIMARY KEY(resident,source), UNIQUE(resident,ordinal), UNIQUE(resident,event_id),
 FOREIGN KEY(resident,source) REFERENCES turn(resident,request_id))"""
DAY = 86400000
STAGES = ("刚认识","熟悉","默契逐渐形成")


class Event(BaseModel):
    """Trusted owner annotations only. A single ID identifies the original incident."""
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    kind: Literal["kept","broken","cooperate","disagree","repair"]
    importance: int = Field(default=1,ge=1,le=3)
    confidence: float = Field(default=1,gt=0,le=1)
    resolves: str | None = Field(default=None,pattern=r"^[a-zA-Z0-9_-]{1,80}$")


def short_sentence(text):
    # Strip sentence endings only. Keep quotation marks and attribution.
    return norm(text).rstrip("。.!?~,;、… \t\r\n")


def signal(text):
    line = short_sentence(text)
    if re.fullmatch(r"(?:我有点累了|我累了|别再提了|不要再提了|换个话题|先不聊这个了|别说了)",line):
        return "pause"
    # Only an affirmative standalone sentence can lift a contact boundary.
    # NFKC maps full-width question marks to ASCII. Do not trim either here.
    if norm(text).rstrip("。.！!~ \t\r\n") in ("可以继续聊了","继续刚才的话题"):
        return "resume"
    if line in ("没懂","没听懂","我没懂","什么意思","没听明白"):
        return "clarify"


def latest(q,r):
    state=_history(q,r)
    boundary=q("SELECT paused FROM boundary WHERE resident=?",r)
    if boundary:
        state["paused"]=bool(boundary[0]["paused"])
    return state


def _history(q,r):
    rows=q("SELECT detail FROM relationship_log WHERE resident=? ORDER BY ordinal DESC LIMIT 1",r)
    if rows:
        return json.loads(rows[0]["detail"])["after"]
    return dict(familiarity=0,trust=0,rapport=0,paused=False,open=[],stage=STAGES[0],
                summary="我还不太了解对方。",version=0,last=None,day=None,
                spent=[0,0,0],days=0,positive=0,negative=0)


def guidance(state,text):
    cue=signal(text)
    if cue=="pause" or (state["paused"] and cue!="resume"):
        return "尊重对方的暂停要求，不再主动提起之前的话题。可以正常回应新的话题。"
    if cue=="clarify":
        return "我先换个简单说法解释，不重复玩笑。"
    return state["summary"] if state["version"] else ""


def advance(old,day,stamp,repeat,cue,event):
    s={**old,"last":stamp,"day":day}
    if cue in ("pause","resume"):
        s["paused"]=cue=="pause"
    fresh=day!=old["day"]
    spent=[0,0,0] if fresh else old["spent"].copy()
    negative_spent=0 if fresh else old.get("negative_spent",0)
    familiar=int(not repeat and not cue)
    trust=rapport=0
    if event:
        weight=round(event.importance*event.confidence,2)
        if event.kind=="kept":
            trust=weight
        if event.kind=="cooperate":
            rapport=weight
        if event.kind in ("broken","disagree"):
            s["open"]=old["open"]+[event.id]
            if event.kind=="broken":
                trust=-weight
        if event.kind=="repair":
            s["open"]=[i for i in old["open"] if i!=event.resolves]
    if familiar and spent[0]==0:
        s["days"]+=1
    for i,(key,value,cap) in enumerate(zip(("familiarity","trust","rapport"),
                                           (familiar,trust,rapport),(3,4,3))):
        if key=="trust" and value<0:
            delta=-min(abs(value),cap-negative_spent)
            negative_spent=round(negative_spent-delta,2)
        else:
            delta=min(value,cap-spent[i])
            spent[i]=round(spent[i]+delta,2)
        s[key]=round(max(-100,min(100,old[key]+delta)),2)
    s["negative_spent"]=negative_spent
    s["spent"]=spent
    if s["trust"]>old["trust"]:
        s.update(positive=old["positive"]+1,negative=0)
    elif s["trust"]<old["trust"]:
        s.update(negative=old["negative"]+1,positive=0)
    if old["stage"]==STAGES[0] and s["days"]>=2 and s["familiarity"]>=4:
        s["stage"]=STAGES[1]
    elif event and event.kind in ("kept","cooperate","repair") and old["stage"]==STAGES[1] and s["positive"]>=2 and s["trust"]>=3 and s["rapport"]>=2 and not s["open"]:
        s["stage"]=STAGES[2]
    elif event and event.kind=="broken" and old["stage"]==STAGES[2] and s["trust"]<=1 and s["negative"]>=2:
        s["stage"]=STAGES[1]
    if (s["stage"],bool(s["open"]))!=(old["stage"],bool(old["open"])):
        s["version"]+=1
        s["summary"]={
            STAGES[0]:"我和对方刚认识。",
            STAGES[1]:"我和对方已经聊过几次，算熟悉了。",
            STAGES[2]:"我和对方一起做过事，逐渐有了默契。"
        }[s["stage"]]+("我还有没解决的分歧。" if s["open"] else "")+"我不能替对方判断感受。"
    return s


def record(q,r,turn,event):
    old=_history(q,r)
    stamp=turn["created"]
    day=datetime.fromtimestamp(stamp/1000,ZoneInfo(os.getenv("HOME_TIMEZONE","Asia/Shanghai"))).date().isoformat()
    text=turn["question"]
    key=re.sub(r"[\W_]+","",norm(text))
    fingerprint=hashlib.sha256(key.encode()).hexdigest()
    repeat=not key or bool(q("""SELECT 1 FROM relationship_log
        WHERE resident=? AND day_key=? AND fingerprint=? LIMIT 1""",r,day,fingerprint))
    cue=signal(text)
    state=advance(old,day,stamp,repeat,cue,event)
    detail=dict(before=old,after=state,repeat=repeat,cue=cue,
                event=event.model_dump() if event else None,algorithm=2)
    q("INSERT INTO relationship_log VALUES(?,?,?,?,?,?,?,?,?)",r,turn["request_id"],
      turn["ordinal"],day,fingerprint,event.id if event else None,
      event.kind if event else "chat",stamp,json.dumps(detail,ensure_ascii=False))


def changes(detail):
    """Summarize recorded values without rescoring old events under newer rules."""
    old,new=detail["before"],detail["after"]
    delta={name:round(new[name]-old[name],2) for name in ("trust","rapport","familiarity")}
    return dict(delta=delta,stage_changed=old["stage"]!=new["stage"],
                summary_changed=old["version"]!=new["version"],
                opened=[key for key in new["open"] if key not in old["open"]],
                resolved=[key for key in old["open"] if key not in new["open"]])
