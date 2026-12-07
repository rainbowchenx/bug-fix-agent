"""跨轮有效状态：把父链合并成一份"现在到底要修什么"的输入。

设计约束（批次 D 任务 22）：

* 分析、收尾、编辑、报告用**同一份**有效输入（不是各自拼一份）。
* 累积的自由文本只作出处，**不再整段当现象**塞进 ``observed``。
* 目标变化 → 撤销旧目标相关的分析复用、候选资格与验证结论。
* 已应用旧补丁先核对工作区，保护用户修改。
* 已回答的问题只有新冲突 + 明确理由才重开。
* 会话恢复不了也要能从快照 + 父链重建：本模块只依赖落盘记录。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.repair import InputRevision

INVALIDATIONS = {
    "target_changed": "目标变了：旧分析复用、候选资格与验证结论全部作废",
    "patch_unverified": "旧补丁已应用但工作区对不上：先核对再动",
    "hypothesis_denied": "用户否定了假设：该方案不得再次进入编辑",
    "stale_candidates": "定位候选来自旧目标：需要重新定位",
}


@dataclass(frozen=True)
class FailedPatch:
    patchSetId: Optional[str]
    application: str
    acceptance: str
    reason: str


@dataclass(frozen=True)
class EffectiveState:
    defectId: str
    revision: Optional[InputRevision]
    targets: tuple[str, ...] = ()
    """用户明确要的结果（可能多条：原票 + 后续补充）。"""
    facts: tuple[str, ...] = ()
    deniedHypotheses: tuple[str, ...] = ()
    failedPatches: tuple[FailedPatch, ...] = ()
    openQuestions: tuple[str, ...] = ()
    answeredQuestions: tuple[str, ...] = ()
    provenance: tuple[str, ...] = ()
    """父链上的 revisionId，顺序从旧到新；用于审计"这条目标从哪轮来"。"""
    invalidations: tuple[str, ...] = ()
    sessionReusable: bool = True
    workspaceNote: Optional[str] = None

    def ticket(self, ticket: BatchTicket) -> BatchTicket:
        """把有效状态写成待分析/待编辑的票：两处用同一份。"""
        updates: dict[str, Any] = {}
        if self.revision is not None:
            updates["revisionId"] = self.revision.revisionId
            for name in ("observed", "expected", "steps"):
                if name in self.revision.model_fields_set:
                    updates[name] = getattr(self.revision, name)
            if "attachments" in self.revision.model_fields_set:
                updates["attachmentRefs"] = list(self.revision.attachments)
        if self.targets:
            updates["expected"] = key_target(self.targets)
        return ticket.model_copy(update=updates) if updates else ticket

    def summary(self) -> dict[str, object]:
        """进 attempt / 报告的有效状态：目标、否定项、失效原因、父链来源。"""
        return {
            "targets": list(self.targets),
            "facts": list(self.facts),
            "deniedHypotheses": list(self.deniedHypotheses),
            "failedPatches": [
                {"patchSetId": p.patchSetId, "application": p.application,
                 "acceptance": p.acceptance}
                for p in self.failedPatches
            ],
            "openQuestions": list(self.openQuestions),
            "answeredQuestions": list(self.answeredQuestions),
            "provenance": list(self.provenance),
            "invalidations": list(self.invalidations),
            "sessionReusable": self.sessionReusable,
            **({"workspaceNote": self.workspaceNote} if self.workspaceNote else {}),
        }

    def allows_analysis_reuse(self) -> bool:
        """目标变了就不能复用旧分析结论（事实、引用、验证结论）。

        定位候选仍可当**线索**用——它是"这附近有相关代码"，不是"根因就在这"。
        """
        return "target_changed" not in self.invalidations

    def allows_reuse(self, hypothesis: str) -> bool:
        """已否定的方案在没有新证据时不得再次进入编辑。"""
        text = (hypothesis or "").strip()
        return not any(_same_scheme(text, denied) for denied in self.deniedHypotheses)


def key_target(targets: Sequence[str]) -> str:
    """多条目标按顺序拼成一条"当前要满足什么"，稳定可比较。"""
    return "；".join(dict.fromkeys(t.strip() for t in targets if t and t.strip()))


def build_effective_state(
    root: str | Path,
    ticket: BatchTicket,
    *,
    revision: Optional[InputRevision] = None,
    previous: Optional[dict[str, Any]] = None,
    previous_target: Optional[str] = None,
    workspace_digest: Optional[str] = None,
    applied_patch_digest: Optional[str] = None,
    notes: Iterable[str] = (),
) -> EffectiveState:
    """合并父链 + 当前反馈，得到唯一有效输入。

    Args:
        previous: 上一轮的 attempt 载荷（含 ``rootCause.ruledOut``、
            ``suggestedVerify``、``questionLedger`` 等）。
        previous_target: 上一轮生效的期望值，用于判定"目标变了"。
        workspace_digest / applied_patch_digest: 已应用补丁的工作区核对。
    """
    parent = _load_parent_revision(root, ticket.defectId, revision)
    provenance = _provenance(root, ticket.defectId, revision)
    targets = _targets(ticket, parent, revision)
    denied = _denied(previous) + _denied_from_text(revision)
    patches = _failed_patches(previous)
    open_questions = _open_questions(previous)
    answered = _answered(revision, previous)

    invalidations: list[str] = []
    current_target = key_target(targets)
    if previous_target and targets and normalise(previous_target) != normalise(current_target):
        invalidations.append("target_changed")
        invalidations.append("stale_candidates")
    if denied:
        invalidations.append("hypothesis_denied")
    workspace_note = None
    if application_applied(previous):
        if applied_patch_digest and workspace_digest and applied_patch_digest != workspace_digest:
            invalidations.append("patch_unverified")
            workspace_note = (
                "上一轮的补丁已应用，但工作区内容与该补丁的摘要不一致："
                "先核对用户自己的修改，再决定是否覆盖。"
            )

    return EffectiveState(
        defectId=ticket.defectId,
        revision=revision,
        targets=targets,
        facts=_facts(ticket, parent, revision, previous),
        deniedHypotheses=denied,
        failedPatches=patches,
        openQuestions=open_questions,
        answeredQuestions=answered,
        provenance=provenance,
        invalidations=tuple(dict.fromkeys(invalidations)),
        sessionReusable="target_changed" not in invalidations,
        workspaceNote=workspace_note or ("\n".join(notes) or None),
    )


def normalise(text: Optional[str]) -> str:
    return " ".join(str(text or "").split()).lower()


def reopen_allowed(*, question_id: str, answered: Sequence[str], new_evidence: Sequence[str],
                   reason: Optional[str]) -> bool:
    """已回答的问题：只有新证据 + 明确理由才允许重开。"""
    if question_id not in set(answered):
        return True
    return bool(new_evidence) and bool((reason or "").strip())


def _load_parent_revision(root: str | Path, defect_id: str, revision: Optional[InputRevision]) -> Optional[InputRevision]:
    if revision is None or not revision.parentRevisionId:
        return None
    from bugfix_platform.agents.analyst.sessions import load_revision

    try:
        return load_revision(Path(root), defect_id, revision.parentRevisionId)
    except (OSError, ValueError):
        return None


def _provenance(root: str | Path, defect_id: str, revision: Optional[InputRevision]) -> tuple[str, ...]:
    """父链 revisionId（旧→新），最多 32 跳，防环。"""
    if revision is None:
        return ()
    from bugfix_platform.agents.analyst.sessions import load_revision

    chain: list[str] = []
    current = revision
    seen: set[str] = set()
    for _ in range(32):
        chain.append(current.revisionId)
        parent_id = current.parentRevisionId
        if not parent_id or parent_id in seen:
            break
        seen.add(parent_id)
        try:
            parent = load_revision(Path(root), defect_id, parent_id)
        except (OSError, ValueError):
            break
        if parent is None:
            break
        current = parent
    return tuple(reversed(chain))


def _targets(ticket: BatchTicket, parent: Optional[InputRevision], revision: Optional[InputRevision]) -> tuple[str, ...]:
    """目标取"最新明确的那个"，清空就真的空，不回退到旧目标。"""
    latest = revision.expected if revision is not None and "expected" in revision.model_fields_set else None
    if revision is not None and "expected" in revision.model_fields_set:
        return (latest.strip(),) if (latest or "").strip() else ()
    if parent is not None and "expected" in parent.model_fields_set and (parent.expected or "").strip():
        return (parent.expected.strip(),)
    return (ticket.expected.strip(),) if (ticket.expected or "").strip() else ()


def _facts(ticket: BatchTicket, parent: Optional[InputRevision], revision: Optional[InputRevision],
           previous: Optional[dict[str, Any]]) -> tuple[str, ...]:
    """已确认事实：票面现象 + 各轮显式补充；自由文本只留出处，不当现象。"""
    facts: list[str] = []
    for source in (ticket.observed, parent.observed if parent else None, revision.observed if revision else None):
        if (source or "").strip():
            facts.append(source.strip())
    for claim in ((previous or {}).get("rootCause") or {}).get("claims") or ():
        if isinstance(claim, dict) and claim.get("status") == "supported" and claim.get("text"):
            facts.append(str(claim["text"]))
    return tuple(dict.fromkeys(facts))


def _denied(previous: Optional[dict[str, Any]]) -> tuple[str, ...]:
    ruled_out = ((previous or {}).get("rootCause") or {}).get("ruledOut") or []
    return tuple(str(x).strip() for x in ruled_out if str(x).strip())


def _denied_from_text(revision: Optional[InputRevision]) -> tuple[str, ...]:
    """用户明确否定过的方案（只取能识别的），保留原话。"""
    if revision is None:
        return ()
    text = revision.feedbackText or ""
    cues = ("不要", "不要再", "不是这个原因", "排除", "别再")
    if any(cue in text for cue in cues):
        return (text.strip(),)
    return ()


def _failed_patches(previous: Optional[dict[str, Any]]) -> tuple[FailedPatch, ...]:
    if not previous:
        return ()
    patches: list[FailedPatch] = []
    for key in ("patchSet", "previousAttempt"):
        payload = previous.get(key) or {}
        if not isinstance(payload, dict):
            continue
        acceptance = str(payload.get("acceptance") or previous.get("acceptance") or "pending")
        application = str(previous.get("application") or payload.get("application") or "unknown")
        if acceptance in {"rejected", "regression_reported"} or application in {"applied", "partially_applied"}:
            patches.append(FailedPatch(
                patchSetId=payload.get("patchSetId") or previous.get("patchSetId"),
                application=application,
                acceptance=acceptance,
                reason=str(previous.get("feedbackText") or ""),
            ))
    return tuple(patches)


def _open_questions(previous: Optional[dict[str, Any]]) -> tuple[str, ...]:
    questions = ((previous or {}).get("rootCause") or {}).get("openQuestions") or []
    return tuple(str(q).strip() for q in questions if str(q).strip())


def _answered(revision: Optional[InputRevision], previous: Optional[dict[str, Any]]) -> tuple[str, ...]:
    ids = [answer.questionId for answer in (revision.questionAnswers if revision else ()) or ()]
    for item in ((previous or {}).get("questionLedger") or ()):
        if isinstance(item, dict) and item.get("status") == "resolved" and item.get("id"):
            ids.append(str(item["id"]))
    return tuple(dict.fromkeys(ids))


def application_applied(previous: Optional[dict[str, Any]]) -> bool:
    return str(((previous or {}).get("application") or "")).lower() in {"applied", "partially_applied"}


def _same_scheme(left: str, right: str) -> bool:
    """朴素的方案同一性：关键名词重合即视为同一方案，宁可保守判"已否定"。"""
    left_words = {w for w in normalise(left).replace("，", " ").replace("。", " ").split() if len(w) > 1}
    right_words = {w for w in normalise(right).replace("，", " ").replace("。", " ").split() if len(w) > 1}
    if not left_words or not right_words:
        return False
    shared = left_words & right_words
    return len(shared) >= max(1, min(len(left_words), len(right_words)) // 2)
