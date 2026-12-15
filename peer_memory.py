"""Directed resident impressions from published dialogue. No model calls."""
import hashlib
import json
import os
import re

from fastapi import HTTPException
from pydantic import Field

import life
import relationship
from retrieval import norm

# Both references point to the observer's own copy. A single-resident backup
# must be restorable without the peer's profile or any of their private data.
SCHEMA = """CREATE TABLE IF NOT EXISTS peer_log(
 resident TEXT NOT NULL, peer TEXT NOT NULL, ordinal INTEGER NOT NULL,
 opening_id TEXT NOT NULL, reply_id TEXT NOT NULL, entry TEXT NOT NULL,
 incident TEXT, resolves TEXT, created BIGINT NOT NULL, fingerprint TEXT,
 detail TEXT NOT NULL, PRIMARY KEY(resident,peer,ordinal),
 UNIQUE(resident,peer,reply_id,entry), UNIQUE(resident,peer,incident),
 UNIQUE(resident,peer,resolves), CHECK(resident<>peer), CHECK(opening_id<>reply_id),
 FOREIGN KEY(resident,opening_id) REFERENCES shared_scene(resident,event_id),
 FOREIGN KEY(resident,reply_id) REFERENCES shared_scene(resident,event_id))"""

TOPICS = {
    "阅读": r"阅读|读书|看书|翻书|[读看]了会儿书|书签|小说",
    "散步": r"散步|散完步|散了会儿步|散散步",
    "绘画": r"绘画|画画|画布|画笔|画了|画一|画什么|水彩",
    "听音乐": r"音乐|听歌|曲子|钢琴|吉他",
    "照料植物": r"植物|花盆|浇水|浇花|养花|绿植",
}
STAGES = {"刚认识": "我和对方刚认识。", "熟悉": "我和对方已经聊过好几回了。",
          "聊得来": "我和对方渐渐有了聊得来的话题。"}
NOTES = {"kept": "我记得对方兑现了约定。", "broken": "我记得那个约定没有兑现。",
         "cooperate": "我和对方一起做过事。", "disagree": "我和对方有过分歧。",
         "repair": "我和对方谈开了一件事。"}
DAY = relationship.DAY


class Annotation(relationship.Event):
    reply_id: str = Field(pattern=r"^[0-9a-f]{32}$")


def enabled(state):
    return state["peer_memory"] and os.getenv("AUTO_MEMORY", "1") == "1"


def latest(q, r, peer):
    rows = q("""SELECT detail FROM peer_log WHERE resident=? AND peer=?
                ORDER BY ordinal DESC LIMIT 1""", r, peer)
    if rows:
        return json.loads(rows[0]["detail"])["after"]
    return dict(ordinal=0, last=None, updated=None, day=None, spent=[0, 0, 0],
                familiarity=0, rapport=0, trust=0, open=[], broken_days={}, space_until=0,
                stage="刚认识", version=0, summary="我还不太了解对方。", impression=None)


def wants_space(q, r, peer, state, stamp):
    return enabled(state) and stamp < latest(q, r, peer)["space_until"]


def view(q, r, peer, stamp):
    s = latest(q, r, peer)
    active = enabled(life.load(q, r, stamp))
    return dict(**s, resident=r, peer=peer, enabled=active,
                wants_space=active and stamp < s["space_until"],
                inactive_days=None if s["last"] is None else max(0, (stamp-s["last"]) // DAY))


def history(q, r, peer, before):
    rows = q("""SELECT ordinal,opening_id,reply_id,created,entry,detail FROM peer_log
                WHERE resident=? AND peer=? AND ordinal<? ORDER BY ordinal DESC LIMIT 50""",
             r, peer, before if before is not None else 2**63-1)
    for row in rows:
        row["detail"] = json.loads(row["detail"])
        row["changes"] = relationship.changes(row["detail"])
    return rows


def save(q, r, peer, stamp, old, opening, reply, origin, impression, *,
         reason, matched=None, fingerprint=None, event=None, source_day=None, space=False):
    """One unit of familiarity and rapport per local day. Trust needs evidence."""
    day = life.local(stamp).date().isoformat()
    s = dict(old, ordinal=old["ordinal"]+1, updated=max(old["updated"] or stamp, stamp),
             impression=impression, day=max(old["day"] or day, day))
    spent = s["spent"] = old["spent"].copy() if s["day"] == old["day"] else [0, 0, 0]
    if not event:
        s["last"] = max(old["last"] or stamp, stamp)
        if space:
            s["space_until"] = max(s["space_until"], stamp+2*DAY)
        if reason == "new":
            if not spent[0]:
                s["familiarity"] += 1
                spent[0] = 1
            elif not matched or spent[1]:
                reason = "daily_limit"
            if matched and not spent[1]:
                s["rapport"] += 1
                spent[1] = 1
    else:
        if event.kind in ("broken", "disagree"):
            s["open"] = old["open"] + [event.id]
        if event.kind == "broken":
            s["broken_days"] = {**old["broken_days"], event.id: source_day}
        if event.kind == "repair":
            s["open"] = [key for key in old["open"] if key != event.resolves]
            s["broken_days"] = {k:v for k,v in old["broken_days"].items() if k != event.resolves}
        if event.kind == "cooperate" and not spent[1]:
            s["rapport"] += 1
            spent[1] = 1
        if event.kind in ("kept", "broken"):
            weight = min(round(event.importance*event.confidence, 2), 4-spent[2])
            spent[2] = round(spent[2]+weight, 2)
            delta = weight if event.kind == "kept" else -weight
            s["trust"] = round(max(-100, min(100, old["trust"]+delta)), 2)
    # A disagreement alone never erases a long pattern of getting along.
    # Count days of the observed exchanges, not days of the owner's annotations.
    if old["stage"] == "聊得来":
        if s["trust"] < 0 and len(set(s["broken_days"].values())) >= 2:
            s["stage"] = "熟悉"
    elif s["familiarity"] >= 5 and s["rapport"] >= 3 and s["trust"] >= 0 and not s["open"]:
        s["stage"] = "聊得来"
    elif s["familiarity"] >= 3:
        s["stage"] = "熟悉"
    if (s["stage"], bool(s["open"])) != (old["stage"], bool(old["open"])):
        s["version"] += 1
        s["summary"] = STAGES[s["stage"]] + ("我还有没解决的分歧。" if s["open"] else "")
    detail = dict(algorithm=1, before=old, after=s, origin=origin, reason=reason,
                  matched=matched, event=event.model_dump() if event else None)
    q("""INSERT INTO peer_log VALUES(?,?,?,?,?,?,?,?,?,?,?)""", r, peer, s["ordinal"],
      opening, reply, "event" if event else "exchange", event.id if event else None,
      event.resolves if event else None, stamp, fingerprint, json.dumps(detail, ensure_ascii=False))
    return s


def pause(line):
    return (relationship.signal(line) == "pause" or
            relationship.short_sentence(line) in ("我想自己待会儿", "我想先静一静", "我想先一个人待会儿"))


def record_pair(q, opening, reply, stamp, origin):
    """Called only by the publisher inside the second speaker's transaction."""
    a, b = opening["speaker"], reply["speaker"]
    if a == b or os.getenv("AUTO_MEMORY", "1") != "1":
        return
    lines = [opening["text"], reply["text"]]
    keys = [re.sub(r"[\W_]+", "", norm(line)) for line in lines]
    fingerprint = hashlib.sha256("\n".join(sorted(keys)).encode()).hexdigest()
    pauses = [pause(line) for line in lines]
    topics = list(dict.fromkeys(topic for line in lines for topic, pattern in TOPICS.items()
                                if re.search(pattern, line)))
    for index, (r, peer) in enumerate(((a, b), (b, a))):
        state = life.load(q, r, stamp)
        if not enabled(state):
            continue
        old = latest(q, r, peer)
        matched = next((topic for topic in topics if topic in state["interests"]), None)
        impression = "我先开了口，对方接了话。" if index == 0 else "对方先开口，我接了话。"
        if (old["updated"] is not None and
                (stamp < old["updated"] or life.local(stamp).date().isoformat() < old["day"])):
            reason = "clock_rollback"
        elif any(pauses):
            reason = "pause"
            impression = "我想先歇一歇。" if pauses[index] else "我听见对方想暂停，先聊到这里。"
        elif not all(keys) or keys[0] == keys[1]:
            reason = "empty_or_echo"
        elif q("""SELECT 1 FROM peer_log WHERE resident=? AND peer=? AND fingerprint=?
                  AND created>? LIMIT 1""", r, peer, fingerprint, stamp-7*DAY):
            reason = "repeat"
        else:
            reason = "new"
            if matched:
                impression += f"我们聊到了{matched}，正好是我感兴趣的话题。"
            elif topics:
                impression += f"我记得我们提到了{topics[0]}。"
        save(q, r, peer, stamp, old, opening["event_id"], reply["event_id"], origin,
             impression, reason=reason, matched=matched, fingerprint=fingerprint,
             space=pauses[index] and reason == "pause")


def annotate(q, r, peer, event, stamp):
    """The authenticated owner may mark one incident on an observed exchange."""
    prior = q("""SELECT detail FROM peer_log WHERE resident=? AND peer=?
                 AND entry='event' AND (incident=? OR reply_id=?)""", r, peer, event.id, event.reply_id)
    if prior:
        detail = json.loads(prior[0]["detail"])
        if detail["event"] != event.model_dump():
            raise HTTPException(409, "这件事或这轮对话已经标注过")
        return detail["after"]
    if not enabled(life.load(q, r, stamp)):
        raise HTTPException(409, "当前未开启居民关系记忆")
    source = q("""SELECT opening_id,ordinal,detail FROM peer_log WHERE resident=? AND peer=?
                  AND reply_id=? AND entry='exchange'""", r, peer, event.reply_id)
    if not source:
        raise HTTPException(422, "找不到这个方向已记录的对话")
    source = source[0]
    evidence = json.loads(source["detail"])
    if evidence["origin"] == "local":
        raise HTTPException(422, "本地模拟台词不能作为真实事件依据")
    if evidence["reason"] in ("empty_or_echo", "repeat", "pause", "clock_rollback"):
        raise HTTPException(422, "重复、暂停或时间异常的对话不能用作事件依据")
    old = latest(q, r, peer)
    if stamp < old["updated"] or life.local(stamp).date().isoformat() < old["day"]:
        raise HTTPException(409, "请先确认系统时间")
    if event.kind == "repair":
        if event.resolves not in old["open"] or not q("""SELECT 1 FROM peer_log e JOIN peer_log x
                ON x.resident=e.resident AND x.peer=e.peer AND x.reply_id=e.reply_id
                WHERE e.resident=? AND e.peer=? AND e.incident=? AND x.entry='exchange'
                AND x.ordinal<?""", r, peer, event.resolves, source["ordinal"]):
            raise HTTPException(422, "修复需要同一方向尚未解决的事件及之后的对话")
    elif event.resolves is not None:
        raise HTTPException(422, "仅修复事件可指定 resolves")
    return save(q, r, peer, stamp, old, source["opening_id"], event.reply_id,
                evidence["origin"], NOTES[event.kind], reason="owner_annotation", event=event,
                source_day=evidence["after"]["day"])
