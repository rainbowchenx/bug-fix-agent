"""文件反馈导入与旧补丁状态判断。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from bugfix_contracts.repair import Feedback, InputRevision, PatchSet, WorkspaceSnapshot


def import_feedback(root: Path, feedback: Feedback, *, already_locked: bool = False) -> InputRevision:
    """按 feedbackId 幂等；相同文字不同 ID 仍是新一轮。"""
    from bugfix_platform.agents.analyst.attempt_store import store_lock

    def _import() -> InputRevision:
        return _import_feedback_locked(Path(root), feedback)

    if already_locked:
        return _import()
    with store_lock(Path(root)):
        return _import()


def _import_feedback_locked(root: Path, feedback: Feedback) -> InputRevision:
    batch_path = Path(root) / "defect-batch.json"
    original_ticket = None
    if batch_path.is_file():
        from bugfix_contracts.defect_batch import load_defect_batch
        batch = load_defect_batch(batch_path)
        original_ticket = next((t for t in batch.tickets if t.defectId == feedback.defectId), None)
        if original_ticket is None:
            raise ValueError(f"unknown defect: {feedback.defectId}")
    base = Path(root) / "defects" / feedback.defectId / "feedback"
    base.mkdir(parents=True, exist_ok=True)
    dest = base / f"{feedback.feedbackId}.json"
    if dest.is_file():
        existing = json.loads(dest.read_text(encoding="utf-8"))
        stored = existing.get("feedback") or {}
        if stored.get("feedbackId") == feedback.feedbackId:
            comparable = {k: v for k, v in feedback.model_dump().items() if k != "parentRevisionId"}
            stored_cmp = {k: v for k, v in stored.items() if k != "parentRevisionId"}
            if comparable != stored_cmp and stored != feedback.model_dump():
                raise ValueError("feedbackId conflicts with existing content")
            return InputRevision.model_validate(existing["revision"])
        if stored != feedback.model_dump():
            raise ValueError("feedbackId conflicts with existing content")
        return InputRevision.model_validate(existing["revision"])
    if feedback.attemptId:
        from bugfix_platform.agents.analyst.analysis_store import load_analysis_snapshot, snapshot_path
        snap = snapshot_path(root, feedback.defectId, feedback.attemptId)
        if snap.is_file() or feedback.formId:
            try:
                load_analysis_snapshot(root, feedback.defectId, feedback.attemptId)
            except OSError as err:
                raise ValueError(f"unknown parent attempt: {feedback.attemptId}") from err
    from bugfix_platform.agents.analyst.revisions import merge_revision
    parent = None
    from bugfix_platform.agents.analyst.sessions import load_revision
    try:
        parent = load_revision(root, feedback.defectId, None)
    except ValueError:
        raise
    # 校验必须在"用最新版本替换父版本"之前：显式声明了父轮就必须是最新轮，
    # 否则这是过期反馈，写到最新票上会覆盖别人的修改。
    if feedback.parentRevisionId and parent is not None:
        if feedback.parentRevisionId != parent.revisionId and not _is_ancestor_revision(
            root, feedback.defectId, feedback.parentRevisionId, parent.revisionId
        ):
            raise ValueError(
                f"stale feedback: parent revision {feedback.parentRevisionId} "
                f"is not the latest ({parent.revisionId}) and not its ancestor"
            )
    # 补丁/表单归属：错票的反馈不能落到这张票上。
    if feedback.patchSetId:
        _verify_patch_belongs(root, feedback)
    if feedback.formId:
        _verify_form_belongs(root, feedback)
    if parent is None:
        if original_ticket is not None:
            ticket = original_ticket
            parent = InputRevision(revisionId=ticket.revisionId or f"{feedback.defectId}:v0",
                defectId=feedback.defectId, observed=ticket.observed, expected=ticket.expected,
                steps=ticket.steps, attachments=ticket.attachmentRefs or [])
    if parent is None:
        parent = InputRevision(revisionId=f"{feedback.defectId}:v0", defectId=feedback.defectId)
    merge_source = feedback.model_copy(update={"parentRevisionId": parent.revisionId})
    revision = merge_revision(parent, merge_source)
    from bugfix_platform.agents.analyst.revisions import classify_feedback

    # 一条消息可能同时"报告失败 + 改目标"：把拆出来的每项变化连同出处落盘，
    # 事后可审计，也供续跑判断该撤销什么。
    detected = [
        {"kind": change.kind, "field": change.field,
         "source": change.source, "evidence": change.evidence}
        for change in classify_feedback(merge_source)
    ]
    temporary = dest.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(
            {"feedback": feedback.model_dump(), "revision": revision.model_dump(),
             "detectedChanges": detected},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    temporary.replace(dest)
    pointer = base.parent / "feedback-latest.json"
    pointer_tmp = pointer.with_suffix(".tmp")
    pointer_tmp.write_text(
        json.dumps({"revisionId": revision.revisionId, "attemptId": feedback.attemptId}),
        encoding="utf-8",
    )
    pointer_tmp.replace(pointer)
    return revision


def load_latest_feedback(root: Path, defect_id: str, *, revision_id: str | None = None) -> Optional[Feedback]:
    folder = Path(root) / "defects" / defect_id / "feedback"
    if not folder.is_dir():
        return None
    pointer = folder.parent / "feedback-latest.json"
    if revision_id is None and pointer.is_file():
        revision_id = json.loads(pointer.read_text(encoding="utf-8"))["revisionId"]
    files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        if revision_id is not None and (payload.get("revision") or {}).get("revisionId") != revision_id:
            continue
        raw = payload.get("feedback")
        if not isinstance(raw, dict):
            continue
        try:
            feedback = Feedback.model_validate(raw)
        except Exception:  # noqa: BLE001
            continue
        if feedback.defectId == defect_id:
            return feedback
    return None


def classify_patch_state(
    patch: PatchSet,
    snapshot: WorkspaceSnapshot,
    worktree: Path | None = None,
) -> dict[str, Any]:
    """比较当前文件内容与补丁后镜像。无法确认则 unknown，不用 dirty 冒充已应用。"""
    if snapshot.head and patch.baselineHead and snapshot.head != patch.baselineHead:
        return {
            "application": "unknown",
            "reason": "HEAD changed; re-check file contents before replay",
        }
    if worktree is None:
        return {
            "application": "unknown",
            "reason": "no current files to compare",
        }
    work = Path(worktree)
    marks: list[str] = []
    for item in patch.patches:
        current = work / item.path
        data = current.read_bytes() if current.is_file() else b""
        digest = hashlib.sha256(data).hexdigest()[:16]
        if item.digest and digest == item.digest[:16]:
            marks.append("applied")
        else:
            marks.append("mismatch")
    if marks and all(m == "applied" for m in marks):
        return {"application": "applied", "reason": "current content matches patch digest"}
    if marks and any(m == "applied" for m in marks):
        return {
            "application": "partially_applied",
            "reason": "some patch paths match digest, others do not",
        }
    return {
        "application": "unknown",
        "reason": "current content does not match patch; unrelated edits possible",
    }


def _verify_patch_belongs(root: Path, feedback: Feedback) -> None:
    """补丁集必须属于这张票（存在即校验，不存在留给上层报未知）。"""
    candidate = Path(root) / "defects" / feedback.defectId / "patches" / f"{feedback.patchSetId}.json"
    if candidate.is_file():
        return
    other = [
        path for path in (Path(root) / "defects").glob(f"*/patches/{feedback.patchSetId}.json")
        if path.is_file()
    ]
    if other:
        raise ValueError(
            f"patchSetId {feedback.patchSetId} belongs to another defect: {other[0].parent.parent.name}"
        )


def _verify_form_belongs(root: Path, feedback: Feedback) -> None:
    """表单里的票 ID 必须与反馈一致；表单绑定的是别的票就拒绝。"""
    import re

    form_path = Path(root) / "defects" / feedback.defectId / "feedback" / f"{feedback.formId}.md"
    if not form_path.is_file():
        return
    text = form_path.read_text(encoding="utf-8", errors="replace")
    match = re.search(r"^defectId[:\s]+(\S+)", text, re.M)
    if match and match.group(1) != feedback.defectId:
        raise ValueError(
            f"form {feedback.formId} belongs to {match.group(1)}, not {feedback.defectId}"
        )


def _is_ancestor_revision(root: Path, defect_id: str, ancestor: str, latest: str) -> bool:
    """``ancestor`` 是否在 ``latest`` 的父链上。

    表单会一直带着首次绑定时的父轮 ID：那是同一张票的祖先，属于"后续补充"，
    应当合并到最新版；只有完全不在链上的旧 ID 才是过期反馈。
    """
    from bugfix_platform.agents.analyst.sessions import load_revision

    seen: set[str] = set()
    current = latest
    for _ in range(64):
        if current == ancestor:
            return True
        if current in seen:
            return False
        seen.add(current)
        try:
            revision = load_revision(root, defect_id, current)
        except (OSError, ValueError):
            return False
        if revision is None:
            return False
        current = revision.parentRevisionId or ""
        if not current:
            return False
    return False
