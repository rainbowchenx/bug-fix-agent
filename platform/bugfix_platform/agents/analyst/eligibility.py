"""候选资格：这份补丁现在还能不能交付。

设计 §7.1 第 5 个检查点：在"反馈已持久化但还没续跑"、"续跑失败保留父轮"、
"报告从快照重建"这三个窗口里，都必须用同一套判断，不能因为窗口不同就放行旧候选。

判断只看可核查的东西：最新有效输入、目标版本、候选身份、当前工作区。历史快照
和 Git 提交原样保留——撤的是"现在这次交付"，不是历史。

读取反馈时区分三态：确实无反馈 / 已读到可核对状态 / 有痕迹但无法证明最新状态。
后者必须暂停交付，不能当成"没有否定"而放行。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional

from bugfix_contracts.repair import Feedback, InputRevision

# 一旦出现就暂停交付的原因（按严重度排序，报告只取第一条说明）。
PAUSING = (
    "feedback_unreadable",
    "candidate_rejected",
    "partially_resolved",
    "target_changed",
    "feedback_after_candidate",
    "workspace_changed",
    "no_candidate",
)

FeedbackKind = Literal["absent", "readable", "indeterminate"]


@dataclass(frozen=True)
class FeedbackLookup:
    kind: FeedbackKind
    feedback: Optional[Feedback] = None
    revision: Optional[InputRevision] = None
    detail: Optional[str] = None


@dataclass(frozen=True)
class Eligibility:
    allowed: bool
    reasons: tuple[str, ...] = ()
    detail: Optional[str] = None
    acceptedAt: Optional[str] = None
    """明确验收且版本吻合时记下这是"归档"，不是"新交付"。"""

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reasons": list(self.reasons),
            "detail": self.detail,
            **({"acceptedAt": self.acceptedAt} if self.acceptedAt else {}),
        }


def evaluate(
    root: str | Path,
    defect_id: str,
    *,
    snapshot: Any,
    workspace_digest: Optional[str] = None,
) -> Eligibility:
    """按最新有效输入判断这份候选是否仍可交付。

    Args:
        snapshot: 该候选对应的 ``AnalysisSnapshot``（只读，不被修改）。
        workspace_digest: 当前工作区摘要；给了才检查"补丁被用户改过/回退过"。
    """
    root = Path(root)
    report = getattr(snapshot, "ticketReport", None)
    if report is None or getattr(report, "outcome", None) != "patch_ready":
        return Eligibility(False, ("no_candidate",), "latest attempt has no candidate patch")
    if getattr(report, "repairShas", None) and workspace_digest:
        recorded = _workspace_record_digest(root, defect_id, snapshot)
        if recorded and recorded != workspace_digest:
            return Eligibility(
                False, ("workspace_changed",),
                "workspace differs from the snapshot this candidate was built on",
            )

    lookup = resolve_latest_feedback(root, defect_id)
    if lookup.kind == "indeterminate":
        return Eligibility(
            False,
            ("feedback_unreadable",),
            lookup.detail or (
                "feedback exists but the latest state cannot be verified; "
                "fix feedback-latest.json or re-import feedback before delivering"
            ),
        )

    revision = lookup.revision
    feedback = lookup.feedback
    snapshot_revision = _snapshot_revision(snapshot)
    reasons: list[str] = []

    acceptance = _latest_acceptance(feedback)
    binds = _feedback_binds_to_snapshot(feedback, snapshot)
    if acceptance == "accepted" and binds and not _reports_failure(feedback):
        # 明确验收且能对上这份候选：归档，不再当新交付。
        return Eligibility(
            True, ("accepted_archive",),
            "用户已明确验收：可归档，不再自动编辑",
            acceptedAt=revision.revisionId if revision is not None else None,
        )
    if acceptance == "partially_resolved" and binds and not _reports_failure(feedback):
        # 部分解决保留剩余目标：整票补丁不能当作已验收交付。
        reasons.append("partially_resolved")
    if (
        binds
        and (acceptance in {"rejected", "regression_reported"} or _reports_failure(feedback))
    ):
        reasons.append("candidate_rejected")
    target_now = _target_of(revision)
    target_then = _target_of(snapshot_revision) or _snapshot_target(snapshot)
    if target_now is not None and target_then is not None and _norm(target_now) != _norm(target_then):
        reasons.append("target_changed")
    if revision is not None and (
        snapshot_revision is None or revision.revisionId != snapshot_revision.revisionId
    ):
        # 有反馈而快照没有对应的有效输入（或它就是更新的那份）：资格待重判，
        # 先暂停交付。证明不了"候选对应现在的输入"，就不能当它还是当前的。
        reasons.append("feedback_after_candidate")

    if reasons:
        reasons = [reason for reason in PAUSING if reason in reasons] or list(dict.fromkeys(reasons))
        return Eligibility(
            False, tuple(reasons),
            {
                "feedback_unreadable": "反馈目录或指针存在，但无法证明最新状态",
                "candidate_rejected": "用户已否定这份候选（或报告仍失败）",
                "partially_resolved": "用户标为部分解决：剩余目标未完成，整票不可交付",
                "target_changed": "有效目标已改变，旧候选不再对应现在的目标",
                "feedback_after_candidate": "候选之后又有新反馈，资格需重判",
                "workspace_changed": "工作区与快照不一致",
            }.get(reasons[0], reasons[0]),
        )

    return Eligibility(True)


def assert_deliverable(root: str | Path, defect_id: str, *, snapshot: Any, **kwargs: Any) -> Eligibility:
    """提交前调用：不合格就抛错（消息里带第一条原因）。"""
    result = evaluate(root, defect_id, snapshot=snapshot, **kwargs)
    if not result.allowed:
        reasons = ",".join(result.reasons)
        raise ValueError(
            f"Candidate for {defect_id} is not deliverable ({reasons}): {result.detail}"
        )
    return result


def resolve_latest_feedback(root: Path | str, defect_id: str) -> FeedbackLookup:
    """读取最新反馈的三态结果。

    * ``absent``：无反馈目录且无指针——确实没有反馈。
    * ``readable``：指针与正文均可核对。
    * ``indeterminate``：有目录或指针，但截断、悬空、版本对不上或无权读取。
    """
    base = Path(root) / "defects" / defect_id
    folder = base / "feedback"
    pointer = base / "feedback-latest.json"
    has_folder = folder.is_dir()
    has_pointer = pointer.is_file()
    if not has_folder and not has_pointer:
        return FeedbackLookup("absent")

    revision_id: str | None = None
    if has_pointer:
        try:
            raw_pointer = json.loads(pointer.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError):
            return FeedbackLookup(
                "indeterminate",
                detail="feedback-latest.json is truncated or unreadable",
            )
        if not isinstance(raw_pointer, dict) or not isinstance(raw_pointer.get("revisionId"), str):
            return FeedbackLookup(
                "indeterminate",
                detail="feedback-latest.json is missing a revisionId",
            )
        revision_id = raw_pointer["revisionId"]
        if not revision_id.strip():
            return FeedbackLookup(
                "indeterminate",
                detail="feedback-latest.json has an empty revisionId",
            )

    if not has_folder:
        return FeedbackLookup(
            "indeterminate",
            detail="feedback pointer exists but the feedback directory is missing",
        )

    files = sorted(folder.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not files:
        return FeedbackLookup(
            "indeterminate",
            detail="feedback directory exists but contains no feedback files",
        )

    matched = False
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        rev_raw = payload.get("revision") or {}
        if not isinstance(rev_raw, dict):
            continue
        if revision_id is not None and rev_raw.get("revisionId") != revision_id:
            continue
        raw = payload.get("feedback")
        if not isinstance(raw, dict):
            continue
        try:
            feedback = Feedback.model_validate(raw)
            revision = InputRevision.model_validate(rev_raw)
        except Exception:  # noqa: BLE001
            continue
        if feedback.defectId != defect_id:
            continue
        matched = True
        return FeedbackLookup("readable", feedback=feedback, revision=revision)

    if revision_id is not None and not matched:
        return FeedbackLookup(
            "indeterminate",
            detail=f"feedback-latest points to {revision_id}, but no matching readable feedback exists",
        )
    return FeedbackLookup(
        "indeterminate",
        detail="feedback files exist but none could be validated",
    )


def _feedback_binds_to_snapshot(feedback: Optional[Feedback], snapshot: Any) -> bool:
    """拒绝/验收必须能对上当前候选；无绑定信息时保守视为指向当前票最新候选。"""
    if feedback is None:
        return False
    report = getattr(snapshot, "ticketReport", None)
    snap_attempt = getattr(report, "attemptId", None)
    bound_attempt = getattr(feedback, "attemptId", None)
    if bound_attempt and snap_attempt and bound_attempt != snap_attempt:
        return False
    bound_patch = getattr(feedback, "patchSetId", None)
    snap_patch = None
    patch = getattr(report, "patch", None)
    if patch is not None:
        snap_patch = getattr(patch, "bundleDigest", None) or getattr(patch, "path", None)
    if bound_patch and snap_patch and bound_patch != snap_patch:
        return False
    return True


def _snapshot_revision(snapshot: Any) -> Optional[InputRevision]:
    return getattr(snapshot, "effectiveRevision", None)


def _snapshot_target(snapshot: Any) -> Optional[str]:
    """快照里那份输入的目标：优先 effectiveRevision，其次票面 expected。"""
    report = getattr(snapshot, "ticketReport", None)
    ticket = getattr(report, "ticket", None)
    expected = getattr(ticket, "expected", None)
    return expected if (expected or "").strip() else None


def _target_of(revision: Optional[InputRevision]) -> Optional[str]:
    if revision is None:
        return None
    if "expected" in revision.model_fields_set:
        return (revision.expected or "").strip()
    return None


def _latest_acceptance(feedback: Optional[Feedback]) -> str:
    return str(getattr(feedback, "acceptance", "pending") or "pending")


def _reports_failure(feedback: Optional[Feedback]) -> bool:
    if feedback is None:
        return False
    if str(getattr(feedback, "kind", "")) == "report_failure":
        return True
    from bugfix_platform.agents.analyst.revisions import is_negative_acceptance

    return is_negative_acceptance(feedback)


def _norm(text: Optional[str]) -> str:
    return " ".join(str(text or "").split()).lower()


def _workspace_record_digest(root: Path, defect_id: str, snapshot: Any) -> Optional[str]:
    """快照记录的补丁后工作区摘要（与当前工作区比对用）。"""
    workspace = getattr(snapshot, "workspaceSnapshot", None)
    if workspace is None:
        return None
    return getattr(workspace, "contentDigest", None)
