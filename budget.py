"""Resident-scoped estimates. Only automated notes can debit this allowance.

The reservation is part of the life snapshot. Commit it under the resident lock
BEFORE calling the gateway. An uncertain call keeps its reservation for the day.
"""
from datetime import timedelta
from decimal import Decimal, ROUND_CEILING
import os
import re

import gateway
import life

INPUT_ALLOWANCE = 2048
SPEND_QUERY = re.compile(
    r"你(?:自己|今天|今日|现在|的|一共|目前|已经|还|总共|用了){0,4}"
    r"(?:花了多少|花费|消耗了多少|多少钱|费用|预算|账单|余额)"
    r"|^(?:查账|今日账单|今天的账单)[？?。！!]*$"
)


def price(route, inputs, outputs):
    # USD per million tokens is also micro-USD per token. Round up per call.
    amount = inputs * Decimal(str(route["usd_in"])) + outputs * Decimal(str(route["usd_out"]))
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


def dedicated_route():
    routes = gateway.providers("INITIATIVE_PROVIDERS")
    if len(routes) != 1:
        return None
    route = routes[0]
    if (route["key_env"] != "INITIATIVE_KEY" or not os.getenv("INITIATIVE_KEY", "").strip()
            or not all(0 < route.get(k, 0) <= 100000 for k in ("usd_in", "usd_out"))):
        return None
    for other in gateway.providers() + gateway.providers("REFLECTION_PROVIDERS"):
        if other["id"] == route["id"] or other["key_env"] == route["key_env"]:
            return None
    return dict(route, timeout_s=min(15, route["timeout_s"]))


def meter(s, stamp):
    day = life.local(stamp).date().isoformat()
    saved = s.get("share_meter")
    if saved and saved["day"] >= day:
        return saved
    return dict(day=day, runs=[])


def allowance(s, stamp):
    ledger = meter(s, stamp)
    runs = ledger["runs"]
    limit = s["daily_share_microusd"]
    spent = sum(run.get("amount_microusd", 0) for run in runs)
    held = sum(run["reserved_microusd"] for run in runs if "amount_microusd" not in run)
    remaining = max(0, limit - spent - held)
    calls = max(0, s["daily_share_calls"] - len(runs))
    rollback = ledger["day"] > life.local(stamp).date().isoformat()
    if not (s["enabled"] and s["share_daily"] and s["autonomy"] and s["share_model"]
            and s["daily_share_calls"] and limit):
        level = "disabled"
    elif rollback or held or any(run["status"] == "overrun" for run in runs):
        level = "pending"
    elif not remaining or not calls:
        level = "exhausted"
    elif remaining * 100 <= 5 * limit:
        level = "critical"
    elif remaining * 100 <= 20 * limit:
        level = "low"
    else:
        level = "normal"
    return dict(day=ledger["day"], limit_microusd=limit, spent_microusd=spent,
                held_microusd=held, remaining_microusd=remaining,
                call_limit=s["daily_share_calls"], calls_used=len(runs),
                calls_left=calls, level=level, clock_rollback=rollback)


def check(view):
    """Check configuration and funds only. Contact permissions are checked separately."""
    blocked = {"disabled": "自主留言开关或额度未开放", "exhausted": "今日自主留言额度用完",
               "pending": "自主留言费用或日期待核对"}
    if view["level"] in blocked:
        return None, None, blocked[view["level"]]
    try:
        route = dedicated_route()
    except RuntimeError:
        route = None
    if not route:
        return None, None, "缺少独立且已定价的分享线路"
    cost = price(route, INPUT_ALLOWANCE, gateway.SHARE_OUTPUT_TOKENS)
    if gateway.circuit.remaining(route["id"]):
        return None, cost, "分享线路冷却中"
    if cost > view["remaining_microusd"]:
        return None, cost, "剩余额度不足以预留本次费用"
    return route, cost, None


def reserve(s, stamp, key):
    """Return a priced route or a local refusal. Caller must persist s on success."""
    route, cost, reason = check(allowance(s, stamp))
    if reason:
        return None, reason
    ledger = meter(s, stamp)
    if any(run["id"] == key for run in ledger["runs"]):
        return None, "已经处理过这次分享"
    ledger["runs"].append(dict(id=key, at=stamp, reserved_microusd=cost, status="reserved"))
    s["share_meter"] = ledger
    return route, None


def settle(q, r, s, key, route):
    """Reconcile even a discarded draft. Never take usage or price from generated text."""
    ledger = s.get("share_meter", {})
    run = next((x for x in ledger.get("runs", []) if x["id"] == key), None)
    if not run or run["status"] != "reserved":
        return
    rows = q("""SELECT input_tokens,output_tokens FROM attempt
        WHERE resident=? AND request_id=? AND run_id=? AND stage='initiative'""",
        r, "initiative:" + key, key)
    if len(rows) != 1 or rows[0]["input_tokens"] is None or rows[0]["output_tokens"] is None:
        run["status"] = "unconfirmed"
        return
    row = rows[0]
    amount = price(route, row["input_tokens"], row["output_tokens"])
    status = "overrun" if amount > run["reserved_microusd"] else "estimated"
    run.update(status=status, amount_microusd=amount)
    s["autonomous_cost"] = round(s["autonomous_cost"] + amount / 1e6, 6)


def report(q, r, s, stamp):
    start = life.local(stamp).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    rows = q("""SELECT COALESCE(stage,'legacy') AS stage, COUNT(*) AS calls,
        COUNT(*)-COUNT(estimated_usd) AS unpriced, COALESCE(SUM(estimated_usd),0) AS known_usd
        FROM attempt WHERE resident=? AND created>=? AND created<?
        AND status NOT IN ('cooldown','unconfigured')
        GROUP BY COALESCE(stage,'legacy') ORDER BY stage""",
        r, int(start.timestamp()*1000), int(end.timestamp()*1000))
    day = start.date().isoformat()
    view = allowance(s, stamp)
    _, required, reason = check(view)
    view.update(required_microusd=required, can_reserve=reason is None, blocked_by=reason)
    return dict(day=day, stages=rows, known_usd=sum(x["known_usd"] for x in rows),
                unpriced=sum(x["unpriced"] for x in rows), provider_balance=None,
                activity_minutes=s["spent_minutes"] if s["day"] == day else 0,
                daily_minutes=s["daily_minutes"], initiative=view)


def context(view):
    share = view["initiative"]
    return (f"我今天截至本轮前的全部模型调用已知估算为 {view['known_usd']:.8f} 美元，"
            f"另有 {view['unpriced']} 次费用未知。供应商余额未知。"
            f"我的自主留言已使用 {share['calls_used']}/{share['call_limit']} 次，"
            f"剩余预算 {share['remaining_microusd']/1e6:.6f} 美元。"
            f"另有待核对的预留 {share['held_microusd']/1e6:.6f} 美元。"
            "以上均为系统估算，实际扣款以供应商为准。")
