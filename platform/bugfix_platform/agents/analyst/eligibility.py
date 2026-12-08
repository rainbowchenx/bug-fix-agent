"""候选资格：这份补丁现在还能不能交付。

设计 §7.1 第 5 个检查点：在"反馈已持久化但还没续跑"、"续跑失败保留父轮"、
"报告从快照重建"这三个窗口里，都必须用同一套判断，不能因为窗口不同就放行旧候选。

判断只看可核查的东西：最新有效输入、目标版本、候选身份、当前工作区。历史快照
和 Git 提交原样保留——撤的是"现在这次交付"，不是历史。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from bugfix_contracts.repair import Feedback, InputRevision

# 一旦出现就暂停交付的原因（按严重度排序，报告只取第一条说明）。
PAUSING = (
    "candidate_rejected",
    "target_changed",
    "feedback_after_candidate",
    "workspace_changed",
    "no_candidate",
)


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

    revision = _latest_revision(root, defect_id)
    feedback = _latest_feedback(root, defect_id)
    snapshot_revision = _snapshot_revision(snapshot)
    reasons: list[str] = []

    acceptance = _latest_acceptance(feedback)
    if acceptance in {"accepted", "partially_resolved"} and not _reports_failure(feedback):
        # 明确验收且能对上输入：归档，不再当新交付；也不因为"有更新反馈"而误判。
        return Eligibility(
            True, ("accepted_archive",),
            "用户已明确验收：可归档，不再自动编辑",
            acceptedAt=revision.revisionId if revision is not None else None,
        )
    if acceptance == "rejected" or acceptance == "regression_reported" or _reports_failure(feedback):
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
        reasons = list(dict.fromkeys(reasons))
        return Eligibility(
            False, tuple(reasons),
            {
                "candidate_rejected": "用户已否定这份候选（或报告仍失败）",
                "target_changed": "有效目标已改变，旧候选不再对应现在的目标",
                "feedback_after_candidate": "候选之后又有新反馈，资格需重判",
                "workspace_changed": "工作区与快照不一致",
            }[reasons[0]],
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


def _latest_revision(root: Path, defect_id: str) -> Optional[InputRevision]:
    from bugfix_platform.agents.analyst.sessions import load_revision

    try:
        return load_revision(root, defect_id, None)
    except (OSError, ValueError):
        return None


def _latest_feedback(root: Path, defect_id: str) -> Optional[Feedback]:
    from bugfix_platform.agents.analyst.feedback import load_latest_feedback

    try:
        return load_latest_feedback(root, defect_id)
    except (OSError, ValueError):
        return None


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
