"""Agent-3 SDK 输出入口的强制校验与定向纠错反馈。

每次只验证本次提交的候选：解析 → 引用归一化 → normalize_root → 结构检查 →
路由合并 → TicketReport 预检。模型不能跳过；未知引用禁止猜测或静默删除。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Collection, Optional

from bugfix_contracts.defect_batch import BatchTicket
from bugfix_platform.sdk.analyze_refs import coerce_string_lists, normalize_analysis_refs


@dataclass(frozen=True)
class ValidationErrorDetail:
    path: str
    actual: Any
    message: str
    availableIds: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    errors: list[ValidationErrorDetail] = field(default_factory=list)
    payload: Optional[dict[str, Any]] = None
    raw: Optional[dict[str, Any]] = None


def _claim_ids(root: dict[str, Any]) -> list[str]:
    return [
        str(claim.get("claimId"))
        for claim in (root.get("claims") or [])
        if isinstance(claim, dict) and claim.get("claimId")
    ]


def _unknown_claim_errors(root: dict[str, Any]) -> list[ValidationErrorDetail]:
    ids = _claim_ids(root)
    known = set(ids)
    errors: list[ValidationErrorDetail] = []
    for index, question in enumerate(root.get("questions") or []):
        if not isinstance(question, dict):
            continue
        related = question.get("relatedClaimIds") or []
        if isinstance(related, str):
            related = [related] if related.strip() else []
        for offset, claim_id in enumerate(related):
            if claim_id in known:
                continue
            errors.append(ValidationErrorDetail(
                path=f"rootCause.questions[{index}].relatedClaimIds[{offset}]",
                actual=claim_id,
                message="引用不存在。仅可引用已有 claim，保留原问题及阻塞状态。",
                availableIds=list(ids),
            ))
    return errors


def _duplicate_claim_errors(root: dict[str, Any]) -> list[ValidationErrorDetail]:
    seen: set[str] = set()
    errors: list[ValidationErrorDetail] = []
    for index, claim in enumerate(root.get("claims") or []):
        if not isinstance(claim, dict):
            continue
        claim_id = str(claim.get("claimId") or "")
        if not claim_id:
            continue
        if claim_id in seen:
            errors.append(ValidationErrorDetail(
                path=f"rootCause.claims[{index}].claimId",
                actual=claim_id,
                message="claimId 重复。每个 claim 必须有唯一 ID，保留原问题与证据。",
                availableIds=sorted(seen),
            ))
        seen.add(claim_id)
    return errors


def _quality_errors(root: dict[str, Any]) -> list[ValidationErrorDetail]:
    errors: list[ValidationErrorDetail] = []
    if not isinstance(root.get("claims"), list):
        errors.append(ValidationErrorDetail(
            path="rootCause.claims",
            actual=root.get("claims"),
            message="claims 必须是数组。",
        ))
    questions = root.get("questions")
    if questions is not None and not isinstance(questions, list):
        errors.append(ValidationErrorDetail(
            path="rootCause.questions",
            actual=questions,
            message="questions 必须是数组或 null。",
        ))
    return errors


def feedback_prompt(candidate: dict[str, Any], errors: list[ValidationErrorDetail]) -> str:
    """给原会话的定向纠错提示：只要求返回完整修正版。"""
    payload = {
        "valid": False,
        "errors": [
            {
                "path": err.path,
                "actual": err.actual,
                "message": err.message,
                "availableIds": err.availableIds,
            }
            for err in errors
        ],
        "previousCandidate": candidate,
    }
    import json
    return (
        "Previous analysis candidate failed platform validation. "
        "Return one complete corrected JSON analysis object. "
        "Do not invent certainty, delete unresolved blocking/choice questions, "
        "fabricate evidence, change the fix target, or raise confidence. "
        "Only fix the listed representation/reference errors.\n"
        + json.dumps(payload, ensure_ascii=False)
    )


def validate_analysis_candidate(
    ticket: BatchTicket,
    raw: dict[str, Any],
    *,
    routed: dict[str, Any],
    upstream_ids: Collection[str] = (),
    work_dir: Optional[str] = None,
    architecture: Optional[dict[str, Any]] = None,
    apply_fix: bool = False,
    upstream: Optional[dict[str, dict[str, Any]]] = None,
) -> ValidationResult:
    """校验一份候选分析；失败时带字段级错误，成功时带回合并后的 payload。"""
    from bugfix_contracts.analysis_report import TicketReport, normalize_root
    from bugfix_platform.sdk.analyze import _merge_with_routed
    from pydantic import ValidationError

    data = normalize_analysis_refs(coerce_string_lists(dict(raw)), upstream_ids=upstream_ids)
    root = data.get("rootCause") if isinstance(data.get("rootCause"), dict) else {}
    errors = _quality_errors(root) + _duplicate_claim_errors(root) + _unknown_claim_errors(root)
    if errors:
        return ValidationResult(valid=False, errors=errors, raw=data)

    try:
        # 复用既有证据资格降级逻辑。
        from bugfix_platform.sdk.analyze import _normalize_payload
        normalized = _normalize_payload(data, upstream_ids)
    except (ValueError, TypeError, AttributeError) as err:
        return ValidationResult(
            valid=False,
            errors=[ValidationErrorDetail(path="<rootCause>", actual=None, message=str(err))],
            raw=data,
        )

    root = normalized.get("rootCause") if isinstance(normalized.get("rootCause"), dict) else {}
    # normalize_root 已在 _normalize_payload 内跑过；再抓一遍未知引用以防漏网。
    try:
        normalize_root(dict(root))
    except ValueError as err:
        message = str(err)
        if "unknown claim" in message:
            return ValidationResult(valid=False, errors=_unknown_claim_errors(root) or [
                ValidationErrorDetail(path="rootCause.questions", actual=None, message=message,
                                      availableIds=_claim_ids(root))
            ], raw=data)
        if "duplicate" in message:
            return ValidationResult(valid=False, errors=_duplicate_claim_errors(root) or [
                ValidationErrorDetail(path="rootCause.claims", actual=None, message=message)
            ], raw=data)
        return ValidationResult(
            valid=False,
            errors=[ValidationErrorDetail(path="rootCause", actual=None, message=message)],
            raw=data,
        )

    try:
        merged = _merge_with_routed(
            routed, normalized, work_dir=work_dir, architecture=architecture,
            apply_fix=apply_fix, upstream=upstream,
        )
    except (ValueError, TypeError, AttributeError) as err:
        return ValidationResult(
            valid=False,
            errors=[ValidationErrorDetail(path="<merge>", actual=None, message=str(err))],
            raw=data,
        )

    probe = {**merged, "defectId": ticket.defectId}
    try:
        TicketReport.model_validate(probe)
    except ValidationError as err:
        details = []
        for item in err.errors()[:6]:
            loc = ".".join(str(x) for x in item.get("loc") or ()) or "<root>"
            details.append(ValidationErrorDetail(
                path=loc, actual=item.get("input"), message=str(item.get("msg") or "invalid"),
            ))
        return ValidationResult(valid=False, errors=details, raw=data, payload=merged)
    return ValidationResult(valid=True, payload=merged, raw=data)


def repair_weakened(
    before: dict[str, Any],
    after: dict[str, Any],
) -> list[str]:
    """比较纠错前后：拒绝删阻塞问题、凭空加证据、改目标或抬高置信度。"""
    problems: list[str] = []
    before_root = before.get("rootCause") if isinstance(before.get("rootCause"), dict) else {}
    after_root = after.get("rootCause") if isinstance(after.get("rootCause"), dict) else {}
    before_qs = {
        q.get("id"): q for q in (before_root.get("questions") or [])
        if isinstance(q, dict) and q.get("kind") in {"blocking", "choice"}
    }
    after_qs = {
        q.get("id"): q for q in (after_root.get("questions") or [])
        if isinstance(q, dict)
    }
    for qid, question in before_qs.items():
        if qid not in after_qs:
            problems.append(f"deleted unresolved question {qid}")
            continue
        if after_qs[qid].get("kind") not in {"blocking", "choice"} and question.get("status") != "resolved":
            problems.append(f"weakened question {qid}")
    before_claims = {
        c.get("claimId"): c for c in (before_root.get("claims") or []) if isinstance(c, dict)
    }
    after_claims = {
        c.get("claimId"): c for c in (after_root.get("claims") or []) if isinstance(c, dict)
    }
    for claim_id, claim in after_claims.items():
        prior = before_claims.get(claim_id)
        if prior is None:
            continue
        before_refs = set(prior.get("evidenceRefs") or [])
        after_refs = set(claim.get("evidenceRefs") or [])
        if after_refs - before_refs and claim.get("status") == "supported" and prior.get("status") != "supported":
            problems.append(f"fabricated support for {claim_id}")
        rank = {"unverified": 0, "conditional": 1, "supported": 2, "refuted": 0}
        if rank.get(str(claim.get("status")), 0) > rank.get(str(prior.get("status")), 0) and after_refs <= before_refs:
            # 同证据抬升可信度不允许
            if claim.get("status") == "supported" and prior.get("status") != "supported":
                problems.append(f"raised confidence for {claim_id}")
    before_fix = (before.get("proposedFix") or {}).get("summary") if isinstance(before.get("proposedFix"), dict) else None
    after_fix = (after.get("proposedFix") or {}).get("summary") if isinstance(after.get("proposedFix"), dict) else None
    if before_fix and after_fix and before_fix.strip() and after_fix.strip() and before_fix != after_fix:
        # 允许微调措辞，但目标文件集合被换掉时拦截
        before_files = set((before.get("proposedFix") or {}).get("targetFiles") or [])
        after_files = set((after.get("proposedFix") or {}).get("targetFiles") or [])
        if before_files and after_files and before_files != after_files:
            problems.append("changed fix target")
    before_conf = before.get("confidence")
    after_conf = after.get("confidence")
    order = {"low": 0, "medium": 1, "high": 2}
    if before_conf in order and after_conf in order and order[after_conf] > order[before_conf]:
        problems.append("raised ticket confidence")
    return problems
