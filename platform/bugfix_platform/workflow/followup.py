"""补查往返：把 Agent-3 的补查请求交给 Agent-2 跑**一次**，再合并回来。

为什么只跑一次：补查是"同一批证据上再问一次"，来回多轮只会在同一批证据上
绕圈（振荡）。所以这里：

* 只调一次 ``cartographer``，并且只针对请求里那些票；
* 合并走 ``analyst.reentry.merge_followup``：旧引用、已排除范围、其他票全部保留；
* 中间状态不发布——合并后的 knowledge 才是新版本，失败就保持原样。

Agent 之间不互相 import：组合发生在 ``workflow`` 层。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence

MAX_ROUNDS = 1


@dataclass(frozen=True)
class FollowupOutcome:
    """一次补查往返的结果。空字段表示"这一项没发生"。"""

    merged: Any = None
    requested: tuple[str, ...] = ()
    asked: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ran(self) -> bool:
        return self.merged is not None and bool(self.requested)

    def as_progress(self) -> dict[str, Any]:
        if not self.ran and not self.skipped:
            return {}
        payload: dict[str, Any] = {}
        if self.requested:
            payload["requested"] = list(self.requested)
            payload["asked"] = list(self.asked)
        if self.skipped:
            payload["skipped"] = list(self.skipped)
        return payload


def collect_requests(report: Any) -> list[dict[str, Any]]:
    """从报告里挑出待补查的票（每票最多一条请求）。"""
    requests: list[dict[str, Any]] = []
    seen: set[str] = set()
    for ticket in getattr(report, "tickets", ()) or ():
        request = getattr(ticket, "followupRequest", None)
        if not isinstance(request, dict):
            continue
        defect_id = str(request.get("defectId") or getattr(ticket, "defectId", "") or "")
        if not defect_id or defect_id in seen:
            continue
        seen.add(defect_id)
        requests.append({**request, "defectId": defect_id})
    return requests


def run_followup_round(
    *,
    knowledge: Any,
    report: Any,
    cartographer: Callable[..., Any],
    rounds_done: int = 0,
    merge: Optional[Callable[..., Any]] = None,
    **cartography_kwargs: Any,
) -> FollowupOutcome:
    """按报告里的请求跑一次补查并合并；不合适就原样返回。

    Args:
        knowledge: 当前 ``code-knowledge``。
        report: 当前 ``analysis-report``。
        cartographer: ``run_cartographer``（或替身）。
        rounds_done: 这张批已经补查过几轮；到上限就不再问。
        merge: 合并函数，缺省用 ``analyst.reentry.merge_followup``。
        cartography_kwargs: 透传给 ``cartographer``（work_dir、defect_batch 等）。

    Returns:
        ``FollowupOutcome``；``merged is None`` 表示这轮没补查（没请求 / 到上限 /
        调用失败），调用方继续保持原 knowledge。
    """
    requests = collect_requests(report)
    if not requests:
        return FollowupOutcome()
    if rounds_done >= MAX_ROUNDS:
        # 已经补过一次：同一批证据不再问第二遍，避免来回振荡烧预算。
        return FollowupOutcome(skipped=[
            {"defectId": item["defectId"], "reason": "rounds_exhausted"} for item in requests
        ])
    from bugfix_platform.agents.analyst.reentry import merge_followup

    merge_fn = merge or merge_followup
    defect_ids = [str(item["defectId"]) for item in requests]
    probe = {
        "policyVersion": "reentry/1",
        "requests": [
            {
                "defectId": item["defectId"],
                "question": item.get("question", ""),
                "scopes": item.get("scopes", []),
                "focusPaths": item.get("focusPaths", []),
                "triggerRefs": item.get("triggerRefs", []),
                "budget": item.get("budget", {}),
                **{
                    key: item[key] for key in (
                        "parentAttemptId", "target", "targetVersion", "ruledOut",
                        "constraints", "openQuestions",
                    ) if item.get(key)
                },
            }
            for item in requests
        ],
    }
    kwargs = dict(cartography_kwargs)
    kwargs["ticket_ids"] = defect_ids
    kwargs["probe_evidence"] = probe
    try:
        fresh = cartographer(**kwargs)
    except Exception as err:  # noqa: BLE001 - 补查失败不能让整批失败
        return FollowupOutcome(skipped=[
            {"defectId": item["defectId"], "reason": f"cartographer_failed: {err}"[:200]}
            for item in requests
        ])
    if getattr(fresh, "defectCodeMatches", None) is None:
        return FollowupOutcome(skipped=[
            {"defectId": item["defectId"], "reason": "no_matches"} for item in requests
        ])
    merged = knowledge
    history: Sequence[Mapping[str, Any]] = []
    for item in requests:
        kwargs_request = _request_for(item)
        merged = merge_fn(merged, request=kwargs_request, followup=fresh, history=history)
        progress = dict(getattr(merged, "investigationProgress", {}) or {})
        history = list(progress.get("reentry") or ())
    return FollowupOutcome(
        merged=merged,
        requested=tuple(defect_ids),
        asked=[{"defectId": item["defectId"], "question": item.get("question", "")} for item in requests],
    )


def _request_for(item: Mapping[str, Any]) -> Any:
    from bugfix_platform.agents.analyst.reentry import FollowupRequest

    budget = item.get("budget") or {}
    return FollowupRequest(
        defect_id=str(item["defectId"]),
        parent_attempt_id=str(item.get("parentAttemptId") or ""),
        reason_codes=tuple(str(code) for code in item.get("reasonCodes") or ()),
        question=str(item.get("question") or ""),
        scopes=tuple(str(scope) for scope in item.get("scopes") or ()),
        trigger_refs=tuple(str(ref) for ref in item.get("triggerRefs") or ()),
        focus_paths=tuple(str(path) for path in item.get("focusPaths") or ()),
        cross_boundary=tuple(str(item_) for item_ in item.get("crossBoundary") or ()),
        max_turns=int(budget.get("maxTurns") or 8),
        max_reads=int(budget.get("maxReads") or 20),
        level=str(item.get("level") or "L2"),
    )
