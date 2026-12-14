"""Evidence for explicitly recorded memories. Never infer inner states from replies."""
from typing import Literal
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


def recall(q, r, text):
    # Select the newest version before filtering, so retired facts never resurface.
    rows = q("""SELECT m.topic,m.fact,m.source,m.revision,
                       COALESCE(e.kind,'legacy') AS kind
        FROM memory m JOIN
        (SELECT v.topic,MAX(v.revision) rev FROM memory v
         LEFT JOIN memory_evidence d ON d.resident=v.resident AND d.topic=v.topic
           AND d.revision=v.revision
         WHERE v.resident=? AND COALESCE(d.kind,'legacy')<>'dream' GROUP BY v.topic) x
        ON m.topic=x.topic AND m.revision=x.rev
        LEFT JOIN memory_evidence e ON e.resident=m.resident AND e.topic=m.topic
          AND e.revision=m.revision
        WHERE m.resident=? AND m.fact<>'' AND COALESCE(e.kind,'legacy')<>'dream'
        ORDER BY m.created DESC,m.topic""",r,r)
    folded = text.casefold()
    return [m for m in rows if m["topic"].casefold() in folded][:6]
