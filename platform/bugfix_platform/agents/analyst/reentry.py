"""L2/L3 动态重入：需要补查时请求一次 Agent-2，拿回证据再继续。

约束（都来自计划 17）：

* **只走一次往返**：请求带问题、范围、触发证据、预算和父尝试；回来即用，
  不把中间状态当最终结果发布。
* **保留原有证据**：原引用、已排除范围、反馈、候选状态都不能被新证据冲掉。
* **禁止振荡**：同一批证据上重复问同一个问题，直接拒绝并记 ``oscillation``；
  等级只按新证据变化，不能因为重算换个说法就升级或降级。
* **降级要有新证据**：只有能消除所有强制原因的新证据才允许降级。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

POLICY_VERSION = "reentry/1"
MAX_FOLLOWUP_TURNS = 8
MAX_FOLLOWUP_READS = 20


@dataclass(frozen=True)
class FollowupRequest:
    """一次补查请求。空字段表示"这一项没有"，不是"随便查"。"""

    defect_id: str
    parent_attempt_id: str
    reason_codes: tuple[str, ...]
    question: str = ""
    scopes: tuple[str, ...] = ()
    trigger_refs: tuple[str, ...] = ()
    focus_paths: tuple[str, ...] = ()
    cross_boundary: tuple[str, ...] = ()
    max_turns: int = MAX_FOLLOWUP_TURNS
    max_reads: int = MAX_FOLLOWUP_READS
    level: str = "L2"

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "policyVersion": POLICY_VERSION,
            "defectId": self.defect_id,
            "parentAttemptId": self.parent_attempt_id,
            "level": self.level,
            "reasonCodes": list(self.reason_codes),
            "budget": {"maxTurns": self.max_turns, "maxReads": self.max_reads},
        }
        if self.question:
            payload["question"] = self.question
        if self.scopes:
            payload["scopes"] = list(self.scopes)
        if self.trigger_refs:
            payload["triggerRefs"] = list(self.trigger_refs)
        if self.focus_paths:
            payload["focusPaths"] = list(self.focus_paths)
        if self.cross_boundary:
            payload["crossBoundary"] = list(self.cross_boundary)
        return payload


def build_followup(
    *,
    defect_id: str,
    parent_attempt_id: str,
    route_level: Optional[str],
    reason_codes: Sequence[str] = (),
    question: Optional[str] = None,
    scopes: Sequence[str] = (),
    trigger_refs: Sequence[str] = (),
    focus_paths: Sequence[str] = (),
    cross_boundary: Sequence[str] = (),
    remaining_turns: Optional[int] = None,
    already_asked: Sequence[str] = (),
) -> Optional[FollowupRequest]:
    """要不要补查、补什么。

    Returns:
        ``FollowupRequest``；不需要补查（L1、或没有缺口、或预算已尽）时返回
        ``None``——调用方据此保持"不再调 Agent-2"。
    """
    if route_level not in {"L2", "L3"}:
        return None
    if remaining_turns is not None and remaining_turns <= 0:
        return None
    reasons = [code for code in dict.fromkeys(reason_codes) if code]
    ask = (question or "").strip()
    if not reasons and not ask:
        return None
    signature = _signature(reasons, ask, scopes, trigger_refs)
    if signature in set(already_asked):
        # 同一批证据上重复问同一件事：拒绝，且不消耗预算。
        raise OscillationBlocked(signature)
    turns = MAX_FOLLOWUP_TURNS
    if remaining_turns is not None:
        turns = max(1, min(MAX_FOLLOWUP_TURNS, remaining_turns))
    return FollowupRequest(
        defect_id=defect_id,
        parent_attempt_id=parent_attempt_id,
        reason_codes=tuple(reasons),
        question=ask,
        scopes=tuple(dict.fromkeys(scopes)),
        trigger_refs=tuple(dict.fromkeys(trigger_refs)),
        focus_paths=tuple(dict.fromkeys(focus_paths)),
        cross_boundary=tuple(dict.fromkeys(cross_boundary)),
        max_turns=turns,
        level=str(route_level),
    )


class OscillationBlocked(RuntimeError):
    """同一证据上重复补查：拒绝，避免来回振荡烧预算。"""

    def __init__(self, signature: str) -> None:
        super().__init__(f"oscillation blocked: {signature}")
        self.signature = signature


def _signature(
    reasons: Iterable[str], question: str, scopes: Sequence[str], refs: Sequence[str],
) -> str:
    import hashlib

    body = "|".join([
        ",".join(sorted(dict.fromkeys(reasons))),
        question,
        ",".join(sorted(dict.fromkeys(scopes))),
        ",".join(sorted(dict.fromkeys(refs))),
    ])
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def merge_followup(
    knowledge: Any,
    *,
    request: FollowupRequest,
    followup: Any,
    history: Sequence[Mapping[str, Any]] = (),
) -> Any:
    """把补查结果并进原 ``code-knowledge``：保留旧证据，只补缺口。

    Args:
        knowledge: 补查前的 ``CodeKnowledge``。
        request: 本次请求。
        followup: Agent-2 回来的 ``CodeKnowledge``（可以是整份）。
        history: 之前的补查记录，用于去重与追溯。

    Returns:
        合并后的 ``CodeKnowledge``；进度段带 ``reentry`` 历史（空即不写）。
    """
    prior = {
        match.defectId: match for match in getattr(knowledge, "defectCodeMatches", ())
    }
    merged = []
    for fresh in getattr(followup, "defectCodeMatches", ()):
        old = prior.get(fresh.defectId)
        if old is None:
            merged.append(fresh)
            continue
        merged.append(_merge_match(old, fresh))
    replaced = {match.defectId for match in merged}
    for defect_id, match in prior.items():
        if defect_id not in replaced:
            merged.append(match)

    progress = dict(getattr(knowledge, "investigationProgress", {}) or {})
    record = {
        "policyVersion": POLICY_VERSION,
        "defectId": request.defect_id,
        "parentAttemptId": request.parent_attempt_id,
        "level": request.level,
        "reasonCodes": list(request.reason_codes),
        "question": request.question,
        "budget": {"maxTurns": request.max_turns, "maxReads": request.max_reads},
    }
    existing = [dict(item) for item in history if isinstance(item, Mapping)]
    progress["reentry"] = existing + [record]
    return knowledge.model_copy(update={
        "defectCodeMatches": merged,
        "investigationProgress": progress,
    })


def _merge_match(old: Any, fresh: Any) -> Any:
    """补查结果只能**加**证据：旧引用、已排除范围、反馈都保留。

    唯一的撤销：补查在 ``ruledOut`` 里点名的旧候选（如用户改了目标后不再成立）。
    """
    withdrawn = [str(item) for item in (getattr(fresh, "ruledOut", ()) or ()) if str(item).strip()]
    old_candidates = {
        _candidate_key(c): c for c in (getattr(old, "candidates", ()) or ())
        if not (getattr(c, "path", "") and any(str(c.path) in item for item in withdrawn))
    }
    for candidate in getattr(fresh, "candidates", ()) or ():
        old_candidates.setdefault(_candidate_key(candidate), candidate)
    ruled_out = list(dict.fromkeys(
        [str(item) for item in (getattr(old, "ruledOut", ()) or ())]
        + [str(item) for item in (getattr(fresh, "ruledOut", ()) or ())]
    ))
    facts: list[Any] = list(getattr(old, "facts", ()) or ())
    known = {_fact_key(fact) for fact in facts}
    for fact in getattr(fresh, "facts", ()) or ():
        if _fact_key(fact) not in known:
            facts.append(fact)
            known.add(_fact_key(fact))
    scopes = list(dict.fromkeys(
        [str(item) for item in (getattr(old, "searchedScopes", ()) or ())]
        + [str(item) for item in (getattr(fresh, "searchedScopes", ()) or ())]
    ))
    update: dict[str, Any] = {
        "candidates": list(old_candidates.values()),
        "ruledOut": ruled_out,
        "facts": facts,
        "searchedScopes": scopes,
        # 补查后仍可能没查完：状态以新结果为准，但不把旧结论丢掉。
        "investigationStatus": getattr(fresh, "investigationStatus", None)
        or getattr(old, "investigationStatus", None),
    }
    if getattr(fresh, "openQuestions", None):
        update["openQuestions"] = list(fresh.openQuestions)
    return old.model_copy(update={k: v for k, v in update.items() if v is not None})


def _candidate_key(candidate: Any) -> tuple[str, str]:
    return (
        str(getattr(candidate, "repoPath", "") or "."),
        str(getattr(candidate, "path", "") or ""),
    )


def _fact_key(fact: Any) -> str:
    return str(
        getattr(fact, "factId", None)
        or getattr(fact, "summary", None)
        or getattr(fact, "claim", None)
        or fact
    )


def downgrade_allowed(
    *, from_level: str, mandatory_reasons: Sequence[str], new_evidence: Mapping[str, Any]
) -> tuple[bool, str]:
    """降级只看证据：所有强制原因都被新证据消掉才允许。

    Returns:
        ``(是否允许, 原因码)``。原因码用于账本追溯。
    """
    if from_level == "L3":
        missing = [code for code in mandatory_reasons if code not in new_evidence]
        if missing:
            return False, "mandatory_reasons_remain"
        return True, "evidence_cleared"
    if from_level == "L2":
        if not new_evidence.get("located"):
            return False, "no_new_location_evidence"
        if new_evidence.get("shared_consumers") or new_evidence.get("cross_repo"):
            return False, "scope_still_wide"
        return True, "evidence_cleared"
    return False, "already_lowest"
