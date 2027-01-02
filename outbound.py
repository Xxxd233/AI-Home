"""Source restrictions shared by chat, tools, media, TTS and diary review."""
import json
from fastapi import HTTPException


def screening(q, resident, source):
    rows=q("""SELECT t.question,c.options FROM turn t LEFT JOIN chat_options c
              ON c.resident=t.resident AND c.request_id=t.request_id
              WHERE t.resident=? AND t.request_id=?""",resident,source)
    if not rows:
        return False
    row=rows[0]
    if row["options"] is not None:
        try:
            opts=json.loads(row["options"])
        except (ValueError,TypeError):
            return True
        if not isinstance(opts,dict) or "screening" in opts or "review_identity" in opts:
            return True
        if "auto_memory" in opts:
            return False
    # Pre-metadata diaries have a fixed internal question.
    return row["question"]=="【自主观影日记】"


def require_public(q,resident,source):
    if source and screening(q,resident,source):
        raise HTTPException(403,"私人观影日记仅允许已授权的反思线路读取")


def public_rows(q,resident,rows,field):
    return [row for row in rows if not screening(q,resident,row[field])]
