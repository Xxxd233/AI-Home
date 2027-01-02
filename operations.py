"""One unacknowledged web operation per resident, serialized by the resident lock.

Store in the resident's persisted state so both backup formats carry the cursor.
The revision prevents a stale device racing a completed acknowledgement.
"""
import hashlib
from fastapi import HTTPException
import life
import spending


def attempted(q,r,key):
    return bool(q("""SELECT 1 FROM attempt WHERE resident=? AND request_id=?
                    AND status NOT IN (?,?,?,?) LIMIT 1""",r,key,*spending.SKIPPED))


def read(q,r,stamp):
    op=life.load(q,r,stamp).get("web_op",{})
    key=op.get("request_id")
    result=dict(revision=op.get("revision",0),request_id=key,status="idle")
    if key:
        if q("SELECT 1 FROM turn WHERE resident=? AND request_id=?",r,key):
            result["status"]="completed"
        elif q("SELECT 1 FROM attempt WHERE resident=? AND request_id=? AND status='pending'",r,key):
            result["status"]="running"
        elif attempted(q,r,key):
            result["status"]="unconfirmed"
        else:
            result["status"]="reserved"
    return result


def claim(q,r,x,options,stamp):
    state=life.load(q,r,stamp)
    op=state.get("web_op",{})
    if x.web_revision!=op.get("revision",0):
        raise HTTPException(409,"操作已更新，请重新打开聊天核对")
    fingerprint=hashlib.sha256((options+"\n"+x.text).encode()).hexdigest()
    if op.get("request_id"):
        if (op["request_id"],op["fingerprint"])!=(x.request_id,fingerprint):
            raise HTTPException(409,"已有待确认操作，请重新打开聊天核对后再发")
        return
    state["web_op"]=dict(request_id=x.request_id,revision=x.web_revision,fingerprint=fingerprint)
    life.save(q,r,state)


def finish(q,r,key,revision,discard,stamp):
    state=life.load(q,r,stamp)
    op=state.get("web_op",{})
    if op.get("request_id")!=key or op.get("revision")!=revision:
        raise HTTPException(409,"操作已更新，请重新打开聊天")
    if not discard and not q("SELECT 1 FROM turn WHERE resident=? AND request_id=?",r,key):
        raise HTTPException(409,"回复尚未确认")
    state["web_op"]=dict(revision=revision+1)
    life.save(q,r,state)
    return dict(revision=revision+1)
