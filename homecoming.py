"""Opt-in, resident-local summaries of completed simulated activities."""
import re
import uuid

import interests

MINUTE = 60_000
ACTIVITIES = {
    "阅读": ("看了会儿书", "读了几回书"),
    "散步": ("出去散了散步", "出去散了几次步"),
    "绘画": ("画了会儿画", "画了几次画"),
    "听音乐": ("听了会儿音乐", "听了几回音乐"),
    "照料植物": ("照料了一下植物", "照料了几次植物"),
}
QUESTION = re.compile(
    r"(?:我回来了[，,。！! ]*)?(?:我不在(?:的时候|这段时间|这几天|时)?|你?(?:这段时间|这几天|最近))"
    r"[，, ]*你?(?:都|在|都在)?(?:[做干忙]了?些?(?:什么|啥)|干嘛|过得怎么样)[呀啊呢吗？?！!。 ]*"
)


def window(stamp):
    return dict(since=stamp, simulated_ms=0, gap_ms=0, gap_count=0, completed={})


def configure(s, stamp, paused):
    if not (s["enabled"] and s["autonomy"] and s["homecoming"]) or paused:
        s.update(away=None, recap=None)
    elif s["away"] is None:
        s["away"] = window(max(s["last"], stamp))


def gap(s, stamp):
    w = s.get("away")
    if w:
        duration = stamp - max(s["last"], w["since"])
        if duration > 0:
            w["gap_ms"] += duration
            w["gap_count"] += 1


def step(s, stamp):
    w = s.get("away")
    if w and stamp > w["since"]:
        w["simulated_ms"] += min(MINUTE, stamp - w["since"])


def completed(s, stamp, name):
    w = s.get("away")
    if not w or stamp <= w["since"] or name not in interests.OPTIONS:
        return
    entry = w["completed"].setdefault(name, dict(count=0, days=0, last_day=""))
    if s["day"] > entry["last_day"]:
        entry["days"] += 1
        entry["last_day"] = s["day"]
    entry["count"] += 1
    entry["last_at"] = stamp


def ready(s, stamp):
    w = s.get("away")
    return bool(w and stamp >= s["last"] and stamp - w["since"] >= s["away_minutes"] * MINUTE)


def describe(items):
    if not items:
        return None
    phrases = []
    for item in items:
        once, repeated = ACTIVITIES[item["activity"]]
        if not phrases and item["days"] >= 3:
            frequency = "有不少天都" if item["days"] >= 7 else "有好几天都"
            phrases.append(frequency + once)
        else:
            phrases.append(repeated if item["count"] > 1 else once)
    return "我这阵子" + "，也".join(phrases) + "。"


def summarize(s, stamp):
    """Use only counters and fixed labels. Never read conversations, dreams or diaries."""
    w = s["away"]
    share = s.get("share")
    blocked = set()
    if share and not share["read"]:
        blocked.add(share["activity"])
    if s.get("share_draft"):
        blocked.add(s["share_draft"]["activity"])
    items = [
        dict(activity=name, count=e["count"], days=e["days"], last_at=e["last_at"])
        for name, e in w["completed"].items()
        if name in ACTIVITIES and name not in blocked
    ]
    items.sort(key=lambda e: (e["days"], e["count"], e["last_at"]), reverse=True)
    highlights = items[:2]
    return dict(since=w["since"], until=stamp, elapsed_ms=stamp-w["since"],
                simulated_ms=w["simulated_ms"], gap_ms=w["gap_ms"], gap_count=w["gap_count"],
                highlights=highlights, text=describe(highlights))


def arrival(s, stamp, *, manual=False):
    """Return a delta. A chat applies it only after the turn commits."""
    if not s.get("away") or stamp < max(s["last"], s["away"]["since"]):
        return {}
    if not ready(s, stamp):
        return {} if manual else dict(away=window(stamp))
    card = summarize(s, stamp)
    card.update(id=uuid.uuid4().hex, read=False)
    changes = dict(away=window(stamp), recap=card)
    candidate = s.get("share_candidate")
    if candidate and any(i["activity"] == candidate["activity"] for i in card["highlights"]):
        changes["share_candidate"] = None
    return changes


def view(s, stamp):
    w = s.get("away")
    return dict(active=bool(w), since=w["since"] if w else None, away_minutes=s["away_minutes"],
                ready=ready(s, stamp), card=s.get("recap") if w else None)


def prompt(s, stamp, question):
    if not s.get("away") or not QUESTION.fullmatch(question.strip()):
        return ""
    if ready(s, stamp):
        card = summarize(s, stamp)
    else:
        # A greeting may have closed the window before the actual question.
        card = s.get("recap")
        if not card or card["read"] or not 0 <= stamp - card["until"] < 24*60*MINUTE:
            return ""
    evidence = card["text"] or "我没有可分享的完整活动记录。"
    if card["gap_ms"]:
        evidence += f"这期间生活模拟暂停了约 {card['gap_ms']//MINUTE} 分钟。"
    return ("\n上次一段没聊天期间的小屋模拟近况，仅供这次提问参考。"
            "我可以选择是否分享，不虚构细节、不推断对方去向，也不把模拟说成现实操作。" + evidence)
