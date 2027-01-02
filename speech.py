"""Owner-requested speech for one existing reply. Never synthesize arbitrary client text."""
import io
import re
import unicodedata


def private_text(text):
    normalized=unicodedata.normalize("NFKC",text)
    compact="".join(c for c in normalized if unicodedata.category(c)!="Cf")
    if len(compact.splitlines())>1 or re.search(
            r"(?i)@|`|//|(?:https?|ftp|mailto|file|data|tel|sms|javascript):|\bwww[.。]",compact):
        return True
    # Inspect Unicode labels before case folding. A sentence-ending ideographic
    # stop followed by a short uppercase exclamation is ordinary prose.
    for match in re.finditer(r"[\w-]+([.。])(?=([\w-]+))",compact):
        label=match[2]
        end=match.end()+len(label)
        if match[1]=="。" and label.isascii() and label.isalpha() and label.isupper() and len(label)<=3 and compact[end:end+1]=="!":
            continue
        if any(ch.isalpha() for ch in label):
            return True
    return bool(re.search(r"(?:\d{1,3}\.){3}\d{1,3}|[.。]\d+[/?#]",compact))


import life
import os
import struct
import threading
import time
import uuid
import wave

import httpx
from fastapi import HTTPException, Response

import outbound
import gateway
import spending
from store import db

active = {}
guard = threading.Lock()
LIMIT = 8 * 1024 * 1024


def stop(r, source=None):
    with guard:
        job = active.get(r)
        if job and (source is None or source == job[0]):
            job[1].set()
            return True
        return False


def settings(r):
    try:
        routes = [p for p in gateway.providers("TTS_PROVIDERS") if p.get("resident")==r]
    except RuntimeError:
        raise HTTPException(409,"语音配置无效") from None
    if len(routes)!=1:
        raise HTTPException(409,"请为该居民配置一条语音线路")
    p = routes[0]
    rate = p.get("usd_per_million_chars")
    if (type(rate) not in (float,int) or not 0<rate<=100000 or
            not isinstance(p.get("voice"),str) or not p["voice"].strip() or
            not os.getenv(p["key_env"])):
        raise HTTPException(409,"请检查声线、字符单价和密钥")
    return p


def style(text):
    if any(k in text for k in ("晚安","休息","慢慢","别急","没关系")):
        return 0.9, "温和放慢，句间稍作停顿"
    if text.endswith(("！","!")):
        return 1.06, "轻快自然，重音清晰"
    return 1.0, "自然交谈，按标点停顿"


def clean(data):
    with wave.open(io.BytesIO(data),"rb") as src:
        frames, channels, rate = src.getnframes(),src.getnchannels(),src.getframerate()
        if (channels not in (1,2) or src.getsampwidth()!=2 or not 8000<=rate<=48000
                or not 0<frames<=rate*90):
            raise ValueError
        pcm=src.readframes(frames)
        if len(pcm)!=frames*channels*2:
            raise ValueError
    out=io.BytesIO()
    with wave.open(out,"wb") as dst:
        dst.setparams((channels,2,rate,frames,"NONE","not compressed"))
        dst.writeframes(pcm)
    return out.getvalue()


def synthesize(r,source,auto,lock,get):
    cancel=threading.Event()
    with guard:
        if r in active:
            raise HTTPException(409,"该居民正在合成语音")
        active[r]=(source,cancel)
    try:
        return render(r,source,auto,lock,get,cancel)
    finally:
        with guard:
            active.pop(r,None)


def render(r,source,auto,lock,get,cancel):
    key="tts:"+source
    run=uuid.uuid4().hex
    with lock(r),db() as q:
        get(q,r)
        rows=q("SELECT answer FROM turn WHERE resident=? AND request_id=?",r,source)
        if not rows:
            raise HTTPException(404)
        outbound.require_public(q,r,source)
        text=rows[0]["answer"].strip()
        if auto and (not text or len(text)>100 or private_text(text)
                     or not 7<=life.local(gateway.now()).hour<23):
            return Response(status_code=204)
        if not 1<=len(text)<=300:
            raise HTTPException(422,"只能朗读 1 至 300 字的回复")
        p=settings(r)
        gateway.check_media_key(q,r,key)
        cost=spending.price(dict(usd_in=p["usd_per_million_chars"],usd_out=0),len(text),0)
        stamp=gateway.now()
        reserved,reason=spending.admit(q,p,{},stamp,require_limit=True,speech_cost=cost)
        q("""INSERT INTO attempt(resident,request_id,provider,model,status,ms,created,run_id,
             stage,seq,reserved_microusd) VALUES(?,?,?,?,?,0,?,?,'tts',1,?)""",
          r,key,p["id"],p["model"],"budget_blocked" if reason else "pending",stamp,run,reserved)
    if reason:
        raise HTTPException(409,spending.REASONS.get(reason,"请先开启全屋预算"))
    started=time.monotonic()
    status="cancelled"
    charge=None
    try:
        speed,hint=style(text)
        body=dict(model=p["model"],voice=p["voice"],input=text,response_format="wav",speed=speed)
        if p.get("instructions") is True:
            body["instructions"]=hint
        with db() as q:
            current=gateway.now()
            if (spending.day_bounds(current)[0]!=spending.day_bounds(stamp)[0]
                    or not spending.permits_dispatch(q,current,require_limit=True)):
                raise HTTPException(409,"额度发生变化")
        if cancel.is_set():
            raise HTTPException(409,"已停止")
        status="unconfirmed"
        with httpx.stream("POST",p["base"].rstrip("/")+"/audio/speech",json=body,
                          headers={"Authorization":"Bearer "+os.environ[p["key_env"]]},
                          timeout=p["timeout_s"],follow_redirects=False) as resp:
            if resp.status_code!=200:
                raise HTTPException(503,"语音线路暂不可用")
            data=bytearray()
            for chunk in resp.iter_bytes():
                if cancel.is_set():
                    raise HTTPException(409,"已停止，费用待核对")
                if len(data)+len(chunk)>LIMIT or time.monotonic()-started>p["timeout_s"]:
                    raise HTTPException(502,"语音响应过大或超时")
                data.extend(chunk)
        audio=clean(data)
        charge=cost
        status="ok"
        if cancel.is_set():
            raise HTTPException(409,"合成已完成，已停止返回语音")
        return Response(audio,media_type="audio/wav",headers={"Cache-Control":"no-store"})
    except (httpx.HTTPError,ValueError,wave.Error,EOFError,struct.error,OSError,RuntimeError):
        raise HTTPException(502,"语音合成失败，费用待核对") from None
    finally:
        with db() as q:
            policy=spending.lock_policy(q)
            q("""UPDATE attempt SET status=?,ms=?,estimated_usd=?,charge_microusd=?
                 WHERE resident=? AND run_id=? AND status='pending'""",status,
              int(1000*(time.monotonic()-started)),charge/1e6 if charge else None,charge,r,run)
            spending.after_call(q,policy,stamp,status=="unconfirmed")


def report(q,r):
    day,start,end=spending.day_bounds(gateway.now())
    rows=q("""SELECT status,charge_microusd,reserved_microusd FROM attempt
             WHERE resident=? AND stage='tts' AND created>=? AND created<?""",r,start,end)
    sent=[a for a in rows if a["status"] not in spending.SKIPPED]
    return dict(day=day,calls=len(sent),
                estimated_microusd=sum(a["charge_microusd"] or 0 for a in sent),
                held_microusd=sum(a["reserved_microusd"] or 0 for a in sent if a["charge_microusd"] is None))
