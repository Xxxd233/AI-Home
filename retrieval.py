"""Local Chinese memory retrieval. Query time is the source turn's timestamp."""
import json
import time as clock
import os
import re
import unicodedata
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo

SCHEMA = """CREATE TABLE IF NOT EXISTS memory_labels(
 resident TEXT NOT NULL, topic TEXT NOT NULL, revision INTEGER NOT NULL,
 people TEXT NOT NULL, aliases TEXT NOT NULL, event_key TEXT NOT NULL, importance INTEGER NOT NULL,
 PRIMARY KEY(resident,topic,revision),
 FOREIGN KEY(resident,topic,revision) REFERENCES memory(resident,topic,revision))"""

# Bidirectional, deliberately small vocabulary. Per-memory aliases extend it.
CONCEPTS = (
    ("暗号", "口令", "接头词"),
    ("饮料", "饮品", "喝的", "喝了什么", "喝了啥", "喝什么"),
    ("下雨", "雨天", "下着雨"),
    ("电影", "影片", "观影"),
    ("睡觉", "入睡", "睡着"),
    ("生日", "生辰"),
    ("衣服", "衣裳", "穿搭"),
)
NOISE = set("我你他她的了是吗呢啊呀和还在把都就也有没么这那个说看去")
SKIP = re.compile(r"记不记得|记得|记忆|告诉|什么|怎么|之前|以前|后来|时候|上次|最近|当时|现在|第一次|最早|今天|昨天|前天|上周|上个月|我们|他们|一下|是不是|好像")


def norm(s):
    return unicodedata.normalize("NFKC", s).casefold().strip()


def grams(s):
    result = set()
    for word in re.findall(r"[a-z0-9_-]+|[\u3400-\u9fff]+", SKIP.sub(" ", s)):
        if word.isascii():
            if len(word) >= 2:
                result.add(word)
        else:
            result.update(word[i:i+2] for i in range(len(word)-1)
                          if not NOISE.intersection(word[i:i+2]))
    return result


def window(text, instant=None):
    zone = ZoneInfo(os.getenv("HOME_TIMEZONE","Asia/Shanghai"))
    day = (instant or datetime.now(zone)).astimezone(zone).date()
    first = "第一次" in text or "最早" in text
    date = re.search(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)",text)
    if date:
        try:
            start = datetime.strptime(date[1],"%Y-%m-%d").date()
        except ValueError:
            return (0,0,first)
        end = start + timedelta(days=1) if start.year < 9999 else start
    elif "上个月" in text:
        end = day.replace(day=1)
        start = (end-timedelta(days=1)).replace(day=1)
    elif "上周" in text:
        end = day-timedelta(days=day.weekday())
        start = end-timedelta(days=7)
    else:
        offset = next((n for n,key in enumerate(("今天","昨天","前天")) if key in text),None)
        if offset is None:
            return None,None,first
        start = day-timedelta(days=offset)
        end = start+timedelta(days=1)
    def ms(d):
        return int(datetime.combine(d,time.min,zone).timestamp()*1000)
    return ms(start),ms(end),first


def candidates(q, resident, bounds, *, topic=None, spoken=False, compare=False):
    lo,hi,first = bounds
    dated = lo is not None
    params = [resident]
    date_filter = ""
    topic_filter = ""
    if topic is not None:
        topic_filter = "AND m.topic=?"
        params.append(topic)
    output_filter = "AND kind='spoken' AND speaker='assistant' ORDER BY event_ms DESC,ordinal DESC,topic LIMIT 24" if spoken else ""
    if dated:
        date_filter = "AND t.created>=? AND t.created<?"
        params.extend([lo,hi])
    # Retirement invalidates the entire preceding history. Dreams cannot mask reality.
    # Same-source corrections replace earlier readings even in historical queries.
    difference = "MIN(fact) OVER(PARTITION BY topic) <> MAX(fact) OVER(PARTITION BY topic)" if compare else "0"
    direction = "ASC" if first else "DESC"
    return q(f"""WITH eligible AS (
      SELECT m.topic,m.revision,m.source,m.fact,t.created AS event_ms,t.ordinal,
        COALESCE(e.kind,'legacy') AS kind,e.speaker,e.excerpt,l.people,l.aliases,l.event_key,l.importance,
        ROW_NUMBER() OVER(PARTITION BY m.topic,m.source ORDER BY m.revision DESC) AS correction
      FROM memory m JOIN turn t ON t.resident=m.resident AND t.request_id=m.source
      LEFT JOIN memory_evidence e ON e.resident=m.resident AND e.topic=m.topic AND e.revision=m.revision
      LEFT JOIN memory_labels l ON l.resident=m.resident AND l.topic=m.topic AND l.revision=m.revision
      WHERE m.resident=? AND m.fact<>'' AND COALESCE(e.kind,'legacy')<>'dream'
        AND NOT EXISTS (SELECT 1 FROM memory z WHERE z.resident=m.resident
          AND z.topic=m.topic AND z.revision>m.revision AND z.fact='')
        {topic_filter} {date_filter}
    ), ranked AS (
      SELECT *,{difference} AS differs,
        ROW_NUMBER() OVER(PARTITION BY topic ORDER BY
        event_ms {direction}, ordinal {direction}, revision DESC) AS pos
      FROM eligible WHERE correction=1
    ) SELECT * FROM ranked WHERE pos=1 {output_filter}""",*params)


def match(key, query):
    if not key:
        return False
    if key.isascii():
        return bool(re.search(r"(?<![a-z0-9_])"+re.escape(key)+r"(?![a-z0-9_])",query))
    return key in query


def rank(row, query, tokens):
    topic = norm(row["topic"])
    fact = norm(row["fact"])
    terms = [topic]+[norm(a) for a in json.loads(row["aliases"] or "[]")]
    reasons = []
    points = 0
    if match(topic,query):
        points = 100
        reasons.append("主题")
    elif any(match(k,query) for k in terms[1:]):
        points = 85
        reasons.append("别名")
    elif any(any(k in query for k in group) and
             any(k in term for term in terms for k in group) for group in CONCEPTS):
        points = 65
        reasons.append("近义词")
    if row["person_hit"]:
        for name in row["names"]:
            query = query.replace(name," ")
        tokens = grams(query)
    overlap = tokens & grams(topic+" "+fact)
    if overlap:
        points += min(32, 10*len(overlap))
        reasons.append("词片段")
    if row["person_hit"]:
        if not points and query.strip(" ？！?。") and tokens:
            return 0,[]
        if not points and not row.get("person_only"):
            return 0,[]
        points += 35
        reasons.append("人物")
    if not points or (reasons==["词片段"] and len(overlap)<2 and
                      not any(k in topic or len(k)>=3 or k==query for k in overlap)):
        return 0,[]
    return points+(row["importance"] or 0)*2-(5 if row["kind"]=="inference" else 0),reasons


def fade(row, now_ms):
    """Soft ranking adjustment only. Never change stored importance or eligibility."""
    age_days=max(0,now_ms-row["event_ms"])/86400000
    importance=row["importance"] or 0
    return round((12-2*importance)*(1-2**(-age_days/(30+15*importance))))


def recollection(row, now_ms):
    """Render a derived view only. Different wording is not proof of contradiction."""
    origin = {"reported":"对方告诉我的", "spoken":"我说过的话",
              "inference":"我的推测", "legacy":"来源未分类"}[row["kind"]]
    days = max(0,now_ms-row["event_ms"]) // 86400000
    threshold = 30 + 15*(row["importance"] or 0)
    stage = "清晰"
    fact = row["fact"]
    if days >= 3*threshold:
        stage = "主题"
        fact = "我只记得这个话题，细节已经模糊了。"
    elif days >= threshold:
        stage = "片段"
        # Never keep half a claim. Only preserve an explicit standalone feeling.
        feeling = re.search(r"(?:^|[。！？])(我当时(?:很|有点|特别)?(?:开心|高兴|紧张|着急|难过|害怕|失落|安心|兴奋|生气|感动))[。！]?$",fact)
        fact = "我还有些印象，但细节需要核实。"
        if feeling and row["kind"]=="spoken" and row["fact"].strip()==row["excerpt"].strip():
            fact = feeling[1]+"，其他细节我记不清了。"
    if row["differs"]:
        stage = "待核实"
        fact = "我对这件事有不同的记录，可能记错了，也可能后来有变化。我想先确认一下。"
    return dict(fact=fact,origin=origin,clarity=stage)


def search(q,r,text,*,bounds=None,person=None,related=False,limit=6,budget=2000,natural_at=None):
    query = norm(text)
    bounds = bounds or window(query)
    rows = candidates(q,r,bounds,compare=natural_at is not None and not bounds[2])
    tokens = grams(query)
    people = {norm(person)} if person else set()
    for row in rows:
        row["names"] = {norm(n) for n in json.loads(row["people"] or "[]")}
        if not person:
            people.update(n for n in row["names"] if match(n,query))
    direct, extras = [],[]
    now_ms=clock.time_ns()//1000000
    for row in rows:
        row["person_hit"] = bool(people & row["names"])
        row["person_only"] = query.strip(" ？！?。") in row["names"]
        if people and not row["person_hit"]:
            continue
        score,why = rank(row,query,tokens)
        if score and bounds[0] is None and not bounds[2] and "主题" not in why:
            penalty=fade(row,now_ms)
            if penalty:
                score=max(1,score-penalty)
                why.append("时间降权")
        row["score"],row["reasons"] = score,why
        (direct if score else extras).append(row)
    def order(x):
        return (-x["score"],-x["event_ms"],x["topic"])
    direct.sort(key=order)
    if related:
        keys = {x["event_key"] for x in direct[:2] if x["event_key"]}
        for row in sorted(extras,key=order):
            if row["event_key"] in keys:
                row["reasons"]=["同一事件"]
                direct.append(row)
    hits=[]
    used=2
    for row in direct:
        view={k:row[k] for k in ("topic","fact","kind","source","revision","event_ms","score","reasons")}
        view["event_date"]=datetime.fromtimestamp(row["event_ms"]/1000,
            ZoneInfo(os.getenv("HOME_TIMEZONE","Asia/Shanghai"))).date().isoformat()
        if natural_at is not None:
            view.update(recollection(row,natural_at))
        size=len(json.dumps(view,ensure_ascii=False))+2
        if used+size>budget:
            continue
        hits.append(view)
        used+=size
        if len(hits)>=limit:
            break
    return hits
