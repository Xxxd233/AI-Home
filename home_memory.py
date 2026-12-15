"""Evidence for explicitly recorded memories. Never infer inner states from replies."""
import json
from typing import Literal, Annotated
from retrieval import search
from pydantic import StringConstraints
Label = Annotated[str, StringConstraints(strip_whitespace=True,min_length=1,max_length=48)]
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_evidence(
 resident TEXT NOT NULL, topic TEXT NOT NULL, revision INTEGER NOT NULL,
 kind TEXT NOT NULL, speaker TEXT NOT NULL, excerpt TEXT NOT NULL,
 PRIMARY KEY(resident,topic,revision),
 FOREIGN KEY(resident,topic,revision) REFERENCES memory(resident,topic,revision))
"""

class Note(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    topic: str = Field(min_length=1, max_length=40)
    fact: str = Field(max_length=320)
    source: str = Field(min_length=1, max_length=80)
    kind: Literal["reported","spoken","inference","dream"] | None = None
    speaker: Literal["user","assistant"] = "user"
    excerpt: str = Field(default="", max_length=512)

    people: list[Label] = Field(default_factory=list, max_length=12)
    aliases: list[Label] = Field(default_factory=list, max_length=12)
    event_key: str = Field(default="", max_length=80)
    importance: int = Field(default=0,ge=0,le=5)

    @model_validator(mode="after")
    def validate_evidence(self):
        if not self.kind:
            if self.excerpt or self.speaker != "user":
                raise ValueError("引用需要标明记忆类型")
            return self
        if not self.excerpt or not self.fact.startswith("我"):
            raise ValueError("请填写原文片段及以我开头的第一人称记忆")
        if self.kind == "reported" and self.speaker != "user":
            raise ValueError("转述须引用对方的话")
        if self.kind == "spoken" and self.speaker != "assistant":
            raise ValueError("自己的发言须引用自己的话")
        return self


def save_note(q, resident, note, timestamp):
    turns = q("SELECT question,answer FROM turn WHERE resident=? AND request_id=?",
              resident, note.source)
    if not turns:
        raise ValueError("未找到该居民的原始对话")
    field = "question" if note.speaker == "user" else "answer"
    if note.kind and note.excerpt not in turns[0][field]:
        raise ValueError("引用片段与指定发言者的原文不符")
    revision = q("""INSERT INTO memory SELECT ?,?,COALESCE(MAX(revision),0)+1,?,?,?
        FROM memory WHERE resident=? AND topic=? RETURNING revision""",
        resident,note.topic,note.fact,note.source,timestamp,resident,note.topic)[0]
    if note.kind:
        q("INSERT INTO memory_evidence VALUES(?,?,?,?,?,?)",
          resident,note.topic,revision["revision"],note.kind,note.speaker,note.excerpt)
    if note.people or note.aliases or note.event_key or note.importance:
        q("INSERT INTO memory_labels VALUES(?,?,?,?,?,?,?)",resident,note.topic,
          revision["revision"],json.dumps(note.people),json.dumps(note.aliases),
          note.event_key,note.importance)
    return revision


def provenance(q, resident, topic, revision):
    rows = q("""SELECT m.*, e.kind, e.speaker, e.excerpt, t.question, t.answer,
                       t.created AS event_time, t.model
                FROM memory m JOIN turn t
                  ON t.resident=m.resident AND t.request_id=m.source
                LEFT JOIN memory_evidence e
                  ON e.resident=m.resident AND e.topic=m.topic AND e.revision=m.revision
                WHERE m.resident=? AND m.topic=? AND m.revision=?""",
             resident,topic,revision)
    if not rows:
        return None
    row = rows[0]
    row["kind"] = row["kind"] or ("legacy" if row["fact"] else "retired")
    return row


def recall(q,r,text,**options):
    return search(q,r,text,**options)


class Revision(BaseModel):
    """Manual edits keep the original speaker, excerpt, source and labels."""
    model_config=ConfigDict(extra="forbid", str_strip_whitespace=True)
    topic: str=Field(min_length=1,max_length=40)
    expected_head: int=Field(gt=0,strict=True,le=2147483647)
    revision: int=Field(gt=0,strict=True,le=2147483647)
    action: Literal["correct","retire"]
    fact: str|None=Field(default=None,max_length=320)


def history(q,r,topic,before=None):
    from retrieval import candidates
    head=q("SELECT MAX(revision) AS n FROM memory WHERE resident=? AND topic=?",r,topic)[0]["n"]
    current=candidates(q,r,(None,None,False),topic=topic)
    active=current[0]["revision"] if current else None
    # Compute replacement and retirement against the whole topic before paging.
    rows=q("""WITH versions AS (
        SELECT m.revision,m.fact,m.source,m.created,t.created AS event_ms,
            e.speaker,e.excerpt,COALESCE(e.kind,'legacy') AS kind,f.rule_name,
            MAX(CASE WHEN m.fact='' THEN m.revision END) OVER () AS retirement,
            MAX(CASE WHEN m.fact<>'' AND COALESCE(e.kind,'legacy')<>'dream'
                     THEN m.revision END) OVER (PARTITION BY m.source) AS newest
        FROM memory m JOIN turn t ON t.resident=m.resident AND t.request_id=m.source
        LEFT JOIN memory_evidence e ON e.resident=m.resident AND e.topic=m.topic AND e.revision=m.revision
        LEFT JOIN formation f ON f.resident=m.resident AND f.source=m.source AND f.topic=m.topic
             AND f.revision=m.revision AND f.action IN ('created','revised')
        WHERE m.resident=? AND m.topic=?)
        SELECT * FROM versions WHERE revision<? ORDER BY revision DESC LIMIT 51""",
        r,topic,max(0,min(before,2147483648)) if before is not None else 2147483648)
    page=rows[:50]
    for row in page:
        n=row["revision"]
        newest=row.pop("newest")
        cutoff=row.pop("retirement") or 0
        if not row["fact"]:
            status="retired"
        elif n<cutoff:
            status="withdrawn"
        elif row["kind"]=="dream":
            status="dream"
        elif newest!=n:
            status="corrected"
            row["replaced_by"]=newest
        else:
            status="current" if n==active else "historical"
        row["status"]=status
    return dict(head=head,current=active,items=page,next_before=page[-1]["revision"] if len(rows)>50 else None)


def revise(q,r,x,stamp):
    if x.expected_head!=q("SELECT MAX(revision) AS n FROM memory WHERE resident=? AND topic=?",
                          r,x.topic)[0]["n"]:
        raise LookupError("记忆版本已变化，请刷新后再操作")
    row=provenance(q,r,x.topic,x.revision)
    if not row or not row["fact"] or row["kind"]=="dream":
        raise ValueError("请选择一条有效的现实记忆")
    if q("""SELECT 1 FROM memory m LEFT JOIN memory_evidence e
          ON e.resident=m.resident AND e.topic=m.topic AND e.revision=m.revision
          WHERE m.resident=? AND m.topic=? AND m.revision>? AND
          (m.fact='' OR (m.source=? AND COALESCE(e.kind,'legacy')<>'dream'))""",
          r,x.topic,x.revision,row["source"]):
        raise LookupError("该记录已更正或撤回")
    if x.action=="retire":
        from retrieval import candidates
        active=candidates(q,r,(None,None,False),topic=x.topic)
        if x.fact is not None or not active or active[0]["revision"]!=x.revision:
            raise ValueError("撤回整个主题须选择当前记录并省略 fact")
        note=Note(topic=x.topic,source=row["source"],fact="")
    else:
        if not x.fact or x.fact==row["fact"]:
            raise ValueError("请填写更正后的记忆")
        labels=q("SELECT * FROM memory_labels WHERE resident=? AND topic=? AND revision=?",r,x.topic,x.revision)
        attrs={}
        if labels:
            item=labels[0]
            attrs=dict(people=json.loads(item["people"]),aliases=json.loads(item["aliases"]),
                       event_key=item["event_key"],importance=item["importance"])
        note=Note(topic=x.topic,source=row["source"],fact=x.fact,
                  kind=None if row["kind"]=="legacy" else row["kind"],
                  speaker=row["speaker"] or "user",excerpt=row["excerpt"] or "",**attrs)
    return save_note(q,r,note,stamp)
