"""Agent-3 SDK 输出入口的强制校验与定向纠错反馈。

每次只验证本次提交的候选：解析 → 引用归一化 → normalize_root → 结构检查 →
路由合并 → TicketReport 预检。模型不能跳过；未知引用禁止猜测或静默删除。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Collection, Optional

from pydantic import ValidationError

from bugfix_contracts.analysis_report import RootCause, TicketReport
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_platform.sdk.analyze_refs import normalize_analysis_refs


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
            message="claims 必须是数组。缺失或为 null 时只能补 []，格式纠错不得新增结论或证据。",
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
        "Only fix the listed representation/reference errors. For invalid claim status/role "
        "use unverified/hypothesis, for invalid question status/kind use open/blocking.\n"
        + json.dumps(payload, ensure_ascii=False)
    )


def _field_errors(error: ValidationError, prefix: str = "") -> list[ValidationErrorDetail]:
    details = []
    for item in error.errors()[:6]:
        path = prefix
        for part in item["loc"]:
            path += f"[{part}]" if isinstance(part, int) else ("." if path else "") + part
        details.append(ValidationErrorDetail(path or "<root>", item.get("input"), item["msg"]))
    return details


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
    repo_paths: tuple[Path, ...] = (),
) -> ValidationResult:
    """校验一份候选分析；失败时带字段级错误，成功时带回合并后的 payload。"""
    from bugfix_platform.sdk.analyze import _merge_with_routed

    try:
        data = normalize_analysis_refs(raw, upstream_ids=upstream_ids)
    except (ValueError, TypeError, AttributeError) as err:
        path, _, message = str(err).partition(": ")
        return ValidationResult(False, [ValidationErrorDetail(
            path if message else "localization", None, message or str(err),
        )], raw=raw)
    # Normalize the private copy before comparing answers. A correction may omit
    # command logs owned by the platform, but it must keep regression steps.
    if isinstance(verify := data.get("suggestedVerify"), dict):
        verify.pop("commands", None)
        verify.pop("executed", None)
    root = data.get("rootCause") if isinstance(data.get("rootCause"), dict) else {}
    errors = _quality_errors(root) or (_duplicate_claim_errors(root) + _unknown_claim_errors(root))
    if errors:
        return ValidationResult(valid=False, errors=errors, raw=data)

    try:
        # 复用既有证据资格降级逻辑。
        from bugfix_platform.sdk.analyze import _normalize_payload
        normalized = _normalize_payload(data, upstream_ids, refs_normalized=True)
    except ValidationError as err:
        # normalize_root validates each item separately, so recover its index on failure.
        try:
            RootCause.model_validate(root)
        except ValidationError as nested:
            return ValidationResult(False, _field_errors(nested, "rootCause"), raw=data)
        return ValidationResult(False, _field_errors(err, "rootCause"), raw=data)
    except (ValueError, TypeError, AttributeError) as err:
        return ValidationResult(
            valid=False,
            errors=[ValidationErrorDetail(path="<rootCause>", actual=None, message=str(err))],
            raw=data,
        )

    try:
        merged = _merge_with_routed(
            routed, normalized, work_dir=work_dir, architecture=architecture,
            apply_fix=apply_fix, upstream=upstream, repo_paths=repo_paths,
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
        return ValidationResult(False, _field_errors(err), raw=data, payload=merged)
    return ValidationResult(valid=True, payload=merged, raw=data)


def repair_weakened(
    before: dict[str, Any], after: dict[str, Any], errors: list[ValidationErrorDetail],
) -> list[str]:
    """Allow only the reported field corrections, measured against the original candidate."""
    allowed = {err.path for err in errors}

    def changes(old: Any, new: Any, path: str) -> list[str]:
        if old == new:
            return []
        if isinstance(old, dict) and isinstance(new, dict):
            for key in old.keys() | new.keys():
                child = f"{path}.{key}" if path else key
                if problem := changes(old.get(key), new.get(key), child):
                    return problem
            return []
        if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
            for i, (left, right) in enumerate(zip(old, new)):
                if problem := changes(left, right, f"{path}[{i}]"):
                    return problem
            return []
        # Optional questions may be omitted, null or an empty array.
        if path == "rootCause.questions" and old in (None, []) and new in (None, []):
            return []
        if path in allowed:
            # A missing array may be made explicit, but it cannot introduce findings.
            if path == "rootCause.claims" and old is None and new == []:
                return []
            if path.startswith("rootCause.claims[") and (
                (path.endswith(".status") and new == "unverified")
                or (path.endswith(".role") and new == "hypothesis")
            ):
                return []
            if path.startswith("rootCause.questions[") and (
                (path.endswith(".status") and new == "open")
                or (path.endswith(".kind") and new == "blocking")
            ):
                return []
            if path.endswith(".claimId") or ".relatedClaimIds[" in path:
                return [] if isinstance(new, str) and new.strip() else [path]
            if path.endswith(".relatedClaimIds") and isinstance(new, list) and new:
                return []
            if path.endswith((".evidenceRefs", ".newEvidenceRefs")) and new == []:
                return []
            if path in {"suggestedVerify.steps", "rootCause.ruledOut", "localization.notes"}:
                return []
        return [f"changed protected field {path}"]

    return changes(before, after, "")
