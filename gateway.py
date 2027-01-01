"""Ordered OpenAI-compatible routes, shared by chat and tool continuation."""
import asyncio
import logging
import json
import math
import os
import threading
from functools import wraps
from fastapi import HTTPException
import time
import uuid
from urllib.parse import urlsplit

import httpx

import spending
from store import db, now

SHARE_OUTPUT_TOKENS=128


class Cancelled(Exception):
    """The background job lost permission before dispatch."""


class Unconfirmed(Exception):
    """A sent request could not be reconciled with the local ledger."""


class Unavailable(Exception):
    pass


class BudgetBlocked(Unavailable):
    """No affordable route could complete the request."""


def providers(variable="PROVIDERS"):
    try:
        items = json.loads(os.getenv(variable, "[]"))
        valid = isinstance(items, list) and len(items) <= 12
        if not valid:
            raise ValueError
        ids = set()
        for item in items:
            for k in ("id", "key_env", "base", "model"):
                if not isinstance(item[k], str) or not item[k].strip():
                    raise ValueError
            if item["key_env"].upper() in ("HOME_ARCHIVE_KEY","HOME_TOKEN","DB_PASSWORD","DATABASE_URL"):
                raise ValueError
            url = urlsplit(item["base"])
            if (not url.hostname or url.username is not None or url.query or url.fragment
                    or url.scheme not in ("https","http") or item["id"] in ids
                    or (url.scheme == "http" and url.hostname not in ("localhost","127.0.0.1","::1"))):
                raise ValueError
            ids.add(item["id"])
            for k in ("usd_in", "usd_out", "timeout_s"):
                if k in item:
                    v = item[k]
                    if type(v) not in (float,int) or not math.isfinite(v) or v < 0:
                        raise ValueError
            if not 1 <= item.setdefault("timeout_s", 35) <= 180:
                raise ValueError
        return items
    except (ValueError, TypeError, KeyError, OverflowError):
        raise RuntimeError("PROVIDERS 配置无效，请检查线路 ID、地址、模型、密钥变量名和数字范围") from None


class Circuit:
    """Skip a failing route for 60 seconds after two consecutive transient failures."""
    def __init__(self):
        self.state = {}
        self.lock = threading.Lock()

    def remaining(self, name):
        with self.lock:
            return max(0, math.ceil(self.state.get(name,(0,0))[1] - time.monotonic()))

    def record(self, name, transient):
        with self.lock:
            if not transient:
                self.state.pop(name,None)
                return
            n = self.state.get(name,(0,0))[0]+1
            self.state[name] = (n, time.monotonic()+60 if n >= 2 else 0)


circuit = Circuit()


def valid_call(calls):
    if not isinstance(calls,list) or len(calls)!=1:
        return False
    c = calls[0]
    fn = c["function"]
    topic = json.loads(fn["arguments"])["topic"]
    return (c.get("type")=="function" and isinstance(c.get("id"),str) and bool(c["id"])
            and fn["name"]=="recall" and isinstance(topic,str) and 0<len(topic.strip())<=80
            and len(topic)<=80)


def circuit_id(phase, name):
    group={"screening":"video","question":"reviewer"}.get(phase,phase)
    return (group,name) if group in ("video","vision","audio","reviewer","initiative") else name


def generate(resident, request_id, messages, tools=None, *, run_id=None, preferred=None, only=None, phase=None,
             before_send=None):
    run_id = run_id or uuid.uuid4().hex
    stage = "after_tool" if messages[-1]["role"]=="tool" else "chat"
    if phase:
        stage = phase
    routes = [only] if only else sorted(providers(),key=lambda p:p["id"]!=preferred)
    blocked = None
    for seq,p in enumerate(routes,1):
        start = time.monotonic()
        status, pin, pout, cost, charge = "unconfigured", None, None, None, None
        transient = False
        pending = False
        try:
            key = os.getenv(p["key_env"])
            if not key:
                continue
            circuit_key=circuit_id(phase,p["id"])
            if circuit.remaining(circuit_key):
                status = "cooldown"
                continue
            body = dict(model=p["model"], messages=messages,stream=False)
            if phase:
                body["max_tokens"]={"question":64,"initiative":SHARE_OUTPUT_TOKENS,"visit":128}.get(phase,800)
            if tools:
                body["tools"] = tools
            # Commit a durable marker before sending a potentially billable request.
            with db() as q:
                stamp=now()
                needs_limit=phase in ("visit","vision","audio","video","screening") or (phase in ("question","reflection") and run_id.startswith("auto-"))
                reserved,reason=spending.admit(q,p,body,stamp,require_limit=needs_limit)
                status="budget_blocked" if reason else "pending"
                q("""INSERT INTO attempt(resident,request_id,provider,model,status,ms,created,run_id,
                  stage,seq,reserved_microusd) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  resident,request_id,p["id"],p["model"],status,0,stamp,run_id,stage,seq,reserved)
            if reason:
                blocked=reason
                continue
            pending=True
            # Budget admission may block. Check the live job after commit, with
            # no policy lock held. Dispatch starts at the last successful check.
            status="cancelled"
            try:
                if before_send is None:
                    with db() as q:
                        allowed=spending.permits_dispatch(q,now(),require_limit=needs_limit)
                else:
                    allowed=before_send()
                if not allowed or spending.day_bounds(now())[0]!=spending.day_bounds(stamp)[0]:
                    raise Cancelled
            except Cancelled:
                raise
            except Exception as exc:
                logging.exception("发送前复核失败，本次尝试未发送")
                raise Cancelled from exc
            status="dispatch_error"
            response = httpx.post(p["base"].rstrip("/")+"/chat/completions",
                headers={"Authorization":"Bearer "+key}, json=body,
                timeout=httpx.Timeout(p["timeout_s"],connect=min(5,p["timeout_s"])))
            status = str(response.status_code)
            if response.status_code != 200:
                transient = response.status_code in (408,429) or response.status_code>=500
                continue
            status="invalid_response"
            data=response.json()
            u=data.get("usage") or {}
            pin,pout=u.get("prompt_tokens"),u.get("completion_tokens")
            if type(pin)!=int or type(pout)!=int or not (0<=pin<2**31 and 0<=pout<2**31):
                pin=pout=None
            elif not pin or not pout:
                # Some gateways send zero-filled placeholder usage on success.
                pin=pout=None
            elif "usd_in" in p and "usd_out" in p:
                cost=(pin*p["usd_in"]+pout*p["usd_out"])/1e6
                charge=spending.price(p,pin,pout)
            choice=data["choices"][0]
            if choice.get("finish_reason")=="length":
                status="truncated"
                continue
            msg=choice["message"]
            if msg.get("tool_calls"):
                if not tools or not valid_call(msg["tool_calls"]):
                    continue
            elif not isinstance(msg.get("content"),str) or not msg["content"].strip():
                continue
            status="ok"
            return msg,p["id"]+"/"+p["model"],p["id"]
        except httpx.HTTPError as exc:
            status=type(exc).__name__
            transient=True
        except (ValueError,KeyError,TypeError,IndexError,AttributeError):
            status="invalid_response"
        finally:
            if status not in spending.SKIPPED:
                circuit.record(circuit_key,transient)
            if pending:
                try:
                    with db() as q:
                        policy=spending.lock_policy(q)
                        updated=q("""UPDATE attempt SET status=?,ms=?,input_tokens=?,output_tokens=?,
                             estimated_usd=?,charge_microusd=?
                             WHERE resident=? AND request_id=? AND run_id=? AND stage=? AND seq=?
                             AND status='pending' RETURNING status""",
                          status,int(1000*(time.monotonic()-start)),pin,pout,cost,charge,
                          resident,request_id,run_id,stage,seq)
                        if len(updated)!=1:
                            raise Unconfirmed
                        spending.after_call(q,policy,stamp,cost is None and status!="cancelled")
                except Exception as exc:
                    raise Unconfirmed from exc
            elif status in ("unconfigured","cooldown"):
                with db() as q:
                    q("""INSERT INTO attempt(resident,request_id,provider,model,status,ms,created,run_id,stage,seq)
                         VALUES(?,?,?,?,?,?,?,?,?,?)""",resident,request_id,p["id"],p["model"],
                      status,0,now(),run_id,stage,seq)
    if blocked:
        raise BudgetBlocked(blocked)
    raise Unavailable


def check_media_key(q, r, request_id):
    from fastapi import HTTPException
    if q("""SELECT 1 FROM attempt WHERE resident=? AND request_id=?
            AND status NOT IN ('budget_blocked','cancelled','unconfigured','cooldown')
            LIMIT 1""", r, request_id):
        raise HTTPException(409, "该编号已使用，请核对调用记录")


def media_call(r, request_id, messages, route, phase, *, authorize=None):
    """Interactive calls hold the resident lock. Background calls supply a final authorization check."""
    from fastapi import HTTPException
    admission_day = spending.day_bounds(now())[0]

    def allowed():
        if authorize is not None:
            return authorize(admission_day)
        with db() as q:
            stamp = now()
            return (spending.day_bounds(stamp)[0] == admission_day
                    and spending.permits_dispatch(q, stamp, require_limit=True))

    try:
        return generate(r, request_id, messages, only=route,
                        phase=phase, before_send=allowed)
    except BudgetBlocked as exc:
        raise HTTPException(409, spending.REASONS.get(str(exc), "请先启用全屋预算")) from None
    except (Cancelled, Unconfirmed):
        raise HTTPException(409, "调用被取消或待核对，请查看账本") from None
    except Unavailable:
        raise HTTPException(503, "指定媒体线路暂不可用") from None


# Acquire before consuming request.stream(), across all media routes.
uploads = threading.BoundedSemaphore(2)


UPLOAD_SECONDS=60


async def upload_chunks(request):
    stream=request.stream().__aiter__()
    deadline=asyncio.get_running_loop().time()+UPLOAD_SECONDS
    while True:
        try:
            async with asyncio.timeout_at(deadline):
                chunk=await anext(stream)
        except StopAsyncIteration:
            return
        except TimeoutError:
            raise HTTPException(408,"读取上传超时") from None
        yield chunk


def bounded_upload(receive):
    @wraps(receive)
    async def guarded(*args, **kwargs):
        if not uploads.acquire(blocking=False):
            raise HTTPException(429, "已有两个媒体任务，请稍后再试")
        try:
            return await receive(*args, **kwargs)
        finally:
            uploads.release()
    return guarded
