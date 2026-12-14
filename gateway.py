"""The same provider chain serves first and subsequent model calls."""
import json, os, time
import httpx
from store import db, now

class Unavailable(Exception):
    pass

def generate(resident, request_id, messages, tools=None):
    for p in json.loads(os.getenv("PROVIDERS","[]")):
        start = time.monotonic()
        status, pin, pout, cost = "unconfigured", None, None, None
        try:
            key = os.getenv(p["key_env"])
            if not key:
                continue
            body = dict(model=p["model"], messages=messages,stream=False)
            if tools:
                body["tools"] = tools
            response = httpx.post(p["base"].rstrip("/")+"/chat/completions",
                headers={"Authorization":"Bearer "+key}, json=body,timeout=35)
            status = str(response.status_code)
            if response.status_code != 200:
                continue
            status="invalid_response"
            data=response.json()
            u=data.get("usage") or {}
            pin,pout=u.get("prompt_tokens"),u.get("completion_tokens")
            if type(pin)!=int or type(pout)!=int:
                pin=pout=None
            elif "usd_in" in p and "usd_out" in p:
                cost=(pin*p["usd_in"]+pout*p["usd_out"])/1e6
            msg=data["choices"][0]["message"]
            if not isinstance(msg.get("content"),str) or not msg["content"].strip():
                if not (tools and msg.get("tool_calls")):
                    continue
            status="ok"
            return msg,p["id"]+"/"+p["model"]
        except httpx.HTTPError as exc:
            status=type(exc).__name__
        except (ValueError,KeyError,TypeError,IndexError,AttributeError):
            status="invalid_response"
        finally:
            with db() as q:
                q("INSERT INTO attempt VALUES(?,?,?,?,?,?,?,?,?,?)",resident,request_id,
                  p["id"],p["model"],status,int(1000*(time.monotonic()-start)),pin,pout,cost,now())
    raise Unavailable
