"""Household guard for all model routes. Only the owner can change the policy.

The database serializes admission and settlement on one policy row. Transactions
end before network I/O. The attempt table is the ledger, including previous
versions' charges and calls made while the guard was disabled.
"""
from datetime import timedelta
from decimal import Decimal, ROUND_CEILING
import json
import uuid

from pydantic import BaseModel, ConfigDict, Field

import life

SCHEMA = """
CREATE TABLE IF NOT EXISTS house_budget(
 id INTEGER PRIMARY KEY, daily_microusd BIGINT, revision BIGINT NOT NULL,
 updated BIGINT, latest_day TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS budget_notice(
 id TEXT PRIMARY KEY, target TEXT NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL,
 created BIGINT NOT NULL, remaining_microusd BIGINT, acknowledged BIGINT,
 UNIQUE(target,day,kind));
CREATE INDEX IF NOT EXISTS unread_budget ON budget_notice(acknowledged,created);
"""

SKIPPED = ("unconfigured", "cooldown", "budget_blocked", "cancelled")
# Read old placeholder usage conservatively without rewriting restored records.
# Shared by household totals, resident summaries and per-request traces.
UNKNOWN_SQL = """(estimated_usd IS NULL OR
    (status='ok' AND input_tokens=0 AND output_tokens=0 AND estimated_usd=0
     AND COALESCE(charge_microusd,0)=0))"""
REASONS = {
    "low": "今日预算剩余不超过 20%。",
    "critical": "今日预算剩余不超过 5%。",
    "exhausted": "今日预算或次数已经用完。",
    "insufficient": "剩余额度不足以预留本次费用。",
    "unpriced": "模型线路没有完整的正数费率，已跳过。",
    "unknown": "存在费用待核对的请求，请查看调用记录。",
    "overrun": "返回用量超过费用预留，已暂停当日后续模型请求。",
    "clock": "本地日期回退，已暂停模型请求，请核对服务器时间。",
}


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, strict=True)
    # Required even when disabling. Zero pauses requests, null removes the cap.
    daily_microusd: int | None = Field(ge=0, le=10**12, strict=True)


def price(route, inputs, outputs):
    """USD per million tokens equals micro-USD per token. Round up per call."""
    amount = inputs * Decimal(str(route["usd_in"])) + outputs * Decimal(str(route["usd_out"]))
    return int(amount.to_integral_value(rounding=ROUND_CEILING))


def day_bounds(stamp):
    start = life.local(stamp).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return start.date().isoformat(), int(start.timestamp()*1000), int(end.timestamp()*1000)


def notice(q, target, day, kind, stamp, remaining):
    # The empty target is reserved for the household. Valid resident IDs are nonempty.
    q("""INSERT INTO budget_notice(id,target,day,kind,created,remaining_microusd)
         VALUES(?,?,?,?,?,?) ON CONFLICT(target,day,kind) DO NOTHING""",
      uuid.uuid4().hex, target, day, kind, stamp, remaining)


def display(row):
    return {**row, "scope": "initiative" if row["target"] else "household",
            "message": REASONS[row["kind"]]}


def lock_policy(q):
    # First statement is a write, both for SQLite and for PostgreSQL's row lock.
    return q("""INSERT INTO house_budget(id,revision,latest_day) VALUES(1,0,'')
                ON CONFLICT(id) DO UPDATE SET id=1 RETURNING *""")[0]


def report(q, stamp, policy=None, *, require_policy=False):
    # One statement snapshot for both policy and ledger on SQLite and PostgreSQL.
    # Writers may supply the policy they already locked (including a day override).
    day, start, end = day_bounds(stamp)
    row = q(f"""WITH totals AS (
        SELECT COUNT(*) AS calls,
        COALESCE(SUM(charge_microusd),0) AS spent,
        COALESCE(SUM(CASE WHEN charge_microusd IS NULL THEN estimated_usd END),0) AS legacy,
        COALESCE(SUM(CASE WHEN {UNKNOWN_SQL} THEN reserved_microusd END),0) AS held,
        COUNT(CASE WHEN status='pending' THEN 1 END) AS pending,
        COUNT(CASE WHEN {UNKNOWN_SQL} THEN 1 END) AS unpriced,
        COUNT(CASE WHEN {UNKNOWN_SQL} AND reserved_microusd IS NULL THEN 1 END) AS uncovered,
        COUNT(CASE WHEN charge_microusd>reserved_microusd THEN 1 END) AS overruns
        FROM attempt WHERE created>=? AND created<? AND status NOT IN (?,?,?,?)
    )
    SELECT totals.*, p.daily_microusd, p.revision, p.updated, p.latest_day
    FROM totals LEFT JOIN house_budget AS p ON p.id=1""", start, end, *SKIPPED)[0]
    if policy is None:
        if row["revision"] is None:
            if require_policy:
                return None
            policy = dict(daily_microusd=None, revision=0, updated=None, latest_day="")
        else:
            policy = row
    limit = policy["daily_microusd"]
    # Legacy attempts only have dollar estimates, without integer reservations.
    legacy = Decimal(str(row["legacy"])) * 1000000
    spent = int(row["spent"]) + int(legacy.to_integral_value(rounding=ROUND_CEILING))
    held = int(row["held"])
    left = None if limit is None else max(0,limit-spent-held)
    rollback = day < policy["latest_day"]
    if limit is None:
        level = "disabled"
    elif limit == 0:
        level = "exhausted"
    elif rollback:
        level = "clock"
    elif row["overruns"]:
        level = "overrun"
    elif row["uncovered"]:
        level = "unknown"
    elif not left:
        level = "exhausted"
    elif left*100 <= 5*limit:
        level = "critical"
    elif left*100 <= 20*limit:
        level = "low"
    else:
        level = "normal"
    return dict(day=day, daily_microusd=limit, revision=policy["revision"], updated=policy["updated"],
                spent_microusd=spent, held_microusd=held, remaining_microusd=left,
                calls=row["calls"], pending=row["pending"], unpriced=row["unpriced"],
                uncovered=row["uncovered"], overruns=row["overruns"], clock_rollback=rollback,
                level=level, provider_balance=None)


def permits_dispatch(q, stamp, *, require_limit):
    """Authorize at the statement snapshot, with the existing hold included.

    No later read can mix that snapshot with a different policy or settlement.
    Keep the same Decimal rounding as admission, without a second reservation.
    """
    view = report(q, stamp, require_policy=True)
    if view is None:
        return False
    limit = view["daily_microusd"]
    if limit is None:
        return not require_limit
    return (limit > 0 and not view["clock_rollback"] and not view["uncovered"]
            and not view["overruns"]
            and view["spent_microusd"] + view["held_microusd"] <= limit)


def warn(q, view, stamp):
    # A concurrent in-flight request may release its hold in a moment. Wait for
    # settlement before declaring the money spent or warning about thresholds.
    if view["pending"] and view["level"] in ("low","critical","exhausted"):
        return
    if view["level"] in REASONS:
        notice(q, "", view["day"], view["level"], stamp, view["remaining_microusd"])


def resume(q, stamp):
    # Single-worker startup. A pending request here was interrupted by restart.
    view = report(q, stamp)
    if view["daily_microusd"] is not None and view["pending"]:
        notice(q,"",view["day"],"unknown",stamp,view["remaining_microusd"])
    # Keep the hold and duplicate protection, but no worker will settle it.
    if q("UPDATE attempt SET status='interrupted' WHERE status='pending' RETURNING status"):
        warn(q,report(q,stamp),stamp)


def configure(q, change, stamp):
    policy = lock_policy(q)
    if change.expected_revision != policy["revision"]:
        return None
    day = day_bounds(stamp)[0]
    latest = max(policy["latest_day"],day) if change.daily_microusd is not None else policy["latest_day"]
    policy = q("""UPDATE house_budget SET daily_microusd=?,revision=revision+1,updated=?,latest_day=?
                  WHERE id=1 RETURNING *""", change.daily_microusd, stamp, latest)[0]
    view = report(q, stamp, policy)
    warn(q, view, stamp)
    return view


def admit(q, route, body, stamp, *, require_limit=False, speech_cost=None):
    """Caller writes a pending attempt with this reservation in the SAME transaction."""
    policy = lock_policy(q)
    if policy["daily_microusd"] is None:
        # Optional background conversations must never run with an uncapped account.
        return None, "limit_required" if require_limit else None
    view = report(q, stamp, policy)
    if view["day"] > policy["latest_day"]:
        q("UPDATE house_budget SET latest_day=? WHERE id=1",view["day"])
    reason = None
    if view["level"] in ("clock","exhausted","unknown","overrun"):
        reason = view["level"]
        if reason == "exhausted" and view["pending"] and view["daily_microusd"]:
            reason = "insufficient"
    elif speech_cost is not None:
        if type(speech_cost) is not int or speech_cost <= 0:
            reason = "unpriced"
        elif speech_cost <= view["remaining_microusd"]:
            return speech_cost, None
        else:
            reason = "insufficient"
    elif not all(0 < route.get(k,0) <= 100000 for k in ("usd_in","usd_out")):
        reason = "unpriced"
    else:
        # Text-only cost estimate. Keep the ordinary chat output unchanged when
        # the guard is disabled. Provider-specific tokenization/fees can differ.
        output = body.setdefault("max_tokens", 2048)
        inputs = max(2048, len(json.dumps(body,ensure_ascii=False).encode()) + 256)
        cost = price(route, inputs, output)
        if cost <= view["remaining_microusd"]:
            return cost, None
        reason = "insufficient"
    notice(q,"",view["day"],reason,stamp,view["remaining_microusd"])
    return None, reason


def after_call(q, policy, stamp, unknown):
    if policy["daily_microusd"] is None:
        return
    # A request finishing after midnight belongs to its original admission day.
    view = report(q, stamp, {**policy, "latest_day": ""})
    if unknown:
        notice(q,"",view["day"],"unknown",stamp,view["remaining_microusd"])
    warn(q,view,stamp)
