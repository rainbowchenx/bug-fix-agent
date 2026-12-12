"""Reconcile cumulative SDK bills across resume and multi-segment runs."""

from __future__ import annotations

from typing import Any

from bugfix_contracts.analysis_report import SdkUsage


def _session_key(message: Any) -> str | None:
    sid = getattr(message, "session_id", None)
    return sid if isinstance(sid, str) and sid else None


def reconcile_sdk_usage(usage: SdkUsage) -> None:
    """Derive rolled-up turns/tokens/cost from per-session maps."""
    if usage.billingSessionTurns:
        usage.turns = int(sum(usage.billingSessionTurns.values()))
    if usage.billingSessionCosts:
        usage.costUsd = float(sum(usage.billingSessionCosts.values()))
    else:
        usage.costUsd = None
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    for session_totals in usage.billingSessionTokens.values():
        for key, value in session_totals.items():
            totals[key] = totals.get(key, 0) + int(value)
    usage.inputTokens = totals["input"]
    usage.outputTokens = totals["output"]
    usage.cacheReadTokens = totals["cache_read"]
    usage.cacheWriteTokens = totals["cache_write"]
    if usage.costMissingSegments:
        usage.costComplete = False


def absorb_result_billing(usage: SdkUsage, message: Any, *, totals: dict[str, int] | None = None) -> None:
    """Apply one ``ResultMessage`` without double-counting resumed cumulative bills."""
    sid = _session_key(message)
    anon_key = f"__anon_{usage.sdkResults + 1}"
    bucket = sid or anon_key
    turns = getattr(message, "num_turns", None)
    if isinstance(turns, int) and turns >= 0:
        # 同会话的 num_turns / cost 是累计快照：只升不降，避免 stub 乱序或重读冲掉已知值。
        usage.billingSessionTurns[bucket] = max(usage.billingSessionTurns.get(bucket, 0), turns)
    if totals:
        previous = usage.billingSessionTokens.get(bucket) or {}
        merged = dict(previous)
        for key, value in totals.items():
            merged[key] = max(int(previous.get(key, 0)), int(value))
        usage.billingSessionTokens[bucket] = merged
    cost = getattr(message, "total_cost_usd", None)
    if isinstance(cost, (int, float)):
        usage.billingSessionCosts[bucket] = max(usage.billingSessionCosts.get(bucket, 0.0), float(cost))
    elif sid and sid in usage.billingSessionCosts:
        usage.costComplete = False
    else:
        usage.costMissingSegments += 1
        usage.costComplete = False
    reconcile_sdk_usage(usage)


def usage_cost_payload(usage: SdkUsage | None) -> dict[str, Any] | None:
    if usage is None or usage.costUsd is None:
        return None
    aggregate = "sum" if usage.costComplete else "partial"
    payload: dict[str, Any] = {"aggregate": aggregate, "cost": usage.costUsd}
    if not usage.costComplete:
        payload["costComplete"] = False
    if usage.costMissingSegments:
        payload["missingCostSegments"] = usage.costMissingSegments
    return payload


def aggregate_group_costs(costs: list[Any]) -> dict[str, Any]:
    """Roll up per-group investigation bills; keep partial known sums."""
    known = [float(c) for c in costs if isinstance(c, (int, float))]
    missing = sum(1 for c in costs if c is None)
    if not costs:
        return {"aggregate": "none"}
    payload: dict[str, Any] = {}
    if known:
        payload["cost"] = float(sum(known))
    if missing:
        payload["missingCostGroups"] = missing
        payload["aggregate"] = "partial" if known else "unknown"
        payload["costComplete"] = False
    else:
        payload["aggregate"] = "sum"
        payload["costComplete"] = True
    return payload