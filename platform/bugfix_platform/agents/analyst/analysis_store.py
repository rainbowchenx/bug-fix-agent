"""逐票分析快照：先写 snapshot，再写 attempt，再写表单钩子，最后原子 latest。"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from bugfix_contracts.analysis_report import AnalysisSnapshot, TicketReport
from bugfix_contracts.repair import AnalysisSnapshotRef, AttemptRecord, Question
from bugfix_platform.agents.analyst.attempt_store import save_attempt, store_lock

_ANSWER_BODY = re.compile(
    r"<!--\s*ANSWER:(?P<qid>[^>]+)\s*-->(?P<body>.*?)<!--\s*/ANSWER:(?P=qid)\s*-->",
    re.S,
)


class SnapshotConflict(ValueError):
    """同一 attempt 已有不同 digest 的快照，拒绝覆盖。"""


def snapshot_digest(payload: dict[str, Any]) -> str:
    body = {k: v for k, v in payload.items() if k != "digest"}
    if isinstance(ticket := body.get("ticketReport"), dict):
        added_optional = {
            "baselineShas", "repairShas", "diagnosticPatch", "deliveryError", "repairUsage",
            "formatRepairUsage", "routeDecision", "phaseSeconds",
        }
        ticket = {
            key: value for key, value in ticket.items() if key not in added_optional or value is not None
        }
        if isinstance(ticket_input := ticket.get("ticket"), dict):
            optional_inputs = {"acceptanceCriteria", "searchHints", "hintReasons"}
            ticket["ticket"] = {
                key: value for key, value in ticket_input.items()
                if key not in optional_inputs or value is not None
            }
        if isinstance(usage := ticket.get("analysisUsage"), dict):
            added_counts = {
                "batchReadCalls", "batchReadRanges",
                "duplicateSearchesBlocked", "upstreamReadsBlocked", "upstreamSearchesReused", "upstreamReferencesUsed",
            }
            billing_noise = {
                "billingSessionCosts", "billingSessionTurns", "billingSessionTokens",
                "costUsd", "costMissingSegments",
            }
            ticket["analysisUsage"] = {
                key: value
                for key, value in usage.items()
                if (key not in added_counts or value)
                and (key not in billing_noise or value)
                and (key != "costComplete" or value is False)
            }
        if isinstance(usage := ticket.get("repairUsage"), dict):
            billing_noise = {
                "billingSessionCosts", "billingSessionTurns", "billingSessionTokens",
                "costUsd", "costMissingSegments",
            }
            billing_noise.update({"readCalls", "grepGlobCalls", "shellCalls", "shellEditCalls", "editCalls", "elapsedMs"})
            ticket["repairUsage"] = {
                key: value
                for key, value in usage.items()
                if (key not in billing_noise or value)
                and (key not in {"firstEditMs", "afterLastEditMs"} or value is not None)
                and (key != "costComplete" or value is False)
            }
        if isinstance(loc := ticket.get("localization"), dict) and isinstance(loc.get("candidates"), list):
            ticket["localization"] = {**loc, "candidates": [
                {key: value for key, value in candidate.items() if key != "evidenceId" or value is not None}
                for candidate in loc["candidates"]
            ]}
        body["ticketReport"] = ticket
    blob = json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def snapshot_path(root: Path | str, defect_id: str, attempt_id: str) -> Path:
    return Path(root) / "defects" / defect_id / "attempts" / attempt_id / "analysis.json"


def load_analysis_snapshot(root: Path | str, defect_id: str, attempt_id: str) -> AnalysisSnapshot:
    path = snapshot_path(root, defect_id, attempt_id)
    return AnalysisSnapshot.model_validate_json(path.read_text(encoding="utf-8"))


def read_form_text(path: Path) -> str:
    """表单是给人手改的；记事本在中文 Windows 上默认存 GBK。"""
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def write_form_text(path: Path, text: str) -> None:
    """原样写回；默认的 newline 转换会把已有的 \\r\\n 变成 \\r\\r\\n。"""
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def _form_has_user_text(path: Path) -> bool:
    if not path.is_file():
        return False
    text = read_form_text(path)
    for match in _ANSWER_BODY.finditer(text.replace("\r\n", "\n")):
        if match.group("body").strip():
            return True
    return False


_FORM_ATTEMPT = re.compile(r"^attemptId:[ \t]*(\S*)", re.M)


def form_attempt_id(path: Path) -> str | None:
    try:
        found = _FORM_ATTEMPT.search(read_form_text(path))
    except OSError:
        return None
    return found.group(1) if found else None


def _should_reset_form(latest_form: Path, attempt_id: str) -> bool:
    """票级表单代表「当前这一轮待填」；绑定到旧 attempt 的表单必须让位。

    已填过的表单只在绑定当前轮时保留，否则下一轮续跑扫到的永远是一张过期表。
    """
    if not latest_form.is_file():
        return True
    if not _form_has_user_text(latest_form):
        return True
    return form_attempt_id(latest_form) != attempt_id


def _archive_consumed_form(base: Path, defect_id: str, latest_form: Path) -> Path:
    """保留用户填过的内容，用户可在 forms-archive 里回查。"""
    dest = base / "defects" / defect_id / "feedback" / "forms-archive"
    dest.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    temporary = dest / f"consumed-{stamp}.md.tmp"
    write_form_text(temporary, read_form_text(latest_form))
    return temporary.replace(dest / f"consumed-{stamp}.md")


def needs_feedback_form(entry: dict[str, Any]) -> bool:
    if entry.get("outcome") in {"needs_ticket_info", "needs_design_input"}:
        return True
    return any(
        question.get("kind") in {"blocking", "choice"}
        and question.get("status", "open") in {"open", "reopened"}
        for question in (entry.get("rootCause") or {}).get("questions") or []
    )


def create_feedback_form(root: Path, defect_id: str) -> Path:
    """Materialize the current form on request, never overwrite filled answers."""
    from bugfix_platform.agents.analyst.feedback_document import render_feedback_form
    from bugfix_platform.agents.analyst.sessions import load_latest_attempt

    if not defect_id or defect_id in {".", ".."} or Path(defect_id).name != defect_id or "\\" in defect_id:
        raise ValueError("无效票号")
    with store_lock(root):
        attempt = load_latest_attempt(root, defect_id)
        if not attempt:
            raise ValueError(f"未找到 {defect_id} 的有效分析记录")
        snapshot = load_analysis_snapshot(root, defect_id, attempt.attemptId)
        if (snapshot.ticketReport.defectId != defect_id or snapshot.ticketReport.attemptId != attempt.attemptId
                or snapshot_digest(snapshot.model_dump()) != snapshot.digest
                or (attempt.analysisDigest and attempt.analysisDigest != snapshot.digest)):
            raise ValueError("分析快照与当前票据不一致")
        dest = root / "defects" / defect_id / "feedback-form.md"
        if _form_has_user_text(dest):
            bound = form_attempt_id(dest)
            if bound != attempt.attemptId:
                from bugfix_platform.agents.analyst.feedback_document import stale_form_message
                raise ValueError(stale_form_message(defect_id, bound or "?", attempt.attemptId))
        else:
            staged = dest.with_suffix(".md.tmp")
            write_form_text(staged, render_feedback_form(snapshot))
            staged.replace(dest)
        return dest


def _complete_commit(
    base: Path,
    attempt: AttemptRecord,
    dest: Path,
    digest: str,
    payload: dict[str, Any],
    form_text: str,
    *,
    update_latest: bool = True,
    promote: bool = True,
    preserve_filled_form: bool = False,
) -> AnalysisSnapshotRef:
    ref = AnalysisSnapshotRef(path=str(dest), digest=digest, attemptId=attempt.attemptId)
    bound = attempt.model_copy(update={"analysisRef": ref, "analysisDigest": digest})
    attempt_path = dest.parent / "attempt.json"
    recovering = not attempt_path.is_file()
    if recovering:
        saved = save_attempt(base, bound, already_locked=True, update_latest=False)
    else:
        saved = attempt_path
    if not promote:
        return ref
    from bugfix_platform.agents.analyst.attempt_store import _write_latest
    latest = base / "defects" / attempt.defectId / "latest.json"
    latest_id = None
    if latest.is_file():
        try:
            latest_id = json.loads(latest.read_text(encoding="utf-8")).get("attemptId")
        except (OSError, json.JSONDecodeError):
            latest_id = None
    incomplete_child = (
        latest_id is not None
        and latest_id != attempt.attemptId
        and attempt.parentAttemptId == latest_id
    )
    advance = bool(
        update_latest
        or recovering
        or not latest.is_file()
        or latest_id in {None, attempt.attemptId}
        or incomplete_child
    )
    latest_form = base / "defects" / attempt.defectId / "feedback-form.md"
    if not advance:
        return ref
    keep_form = preserve_filled_form and _form_has_user_text(latest_form)
    def template() -> str:
        from bugfix_platform.agents.analyst.feedback_document import render_feedback_form
        return form_text or render_feedback_form(AnalysisSnapshot.model_validate(payload))

    if keep_form and _should_reset_form(latest_form, attempt.attemptId):
        # A stale, filled ticket form must be preserved. Only this conflict needs a second template.
        current = dest.parent / "feedback-form.md"
        if not current.exists():
            write_form_text(current, template())
    # New workflow uses the batch workbook. Keep rewriting a form only when one already exists
    # or a caller still supplies form_text, so older batches remain readable.
    if not keep_form and (latest_form.exists() or form_text) \
            and _should_reset_form(latest_form, attempt.attemptId):
        staged = latest_form.with_suffix(".md.tmp")
        write_form_text(staged, template())
        old_form = latest_form.read_bytes() if latest_form.is_file() else None
        archived = (
            _archive_consumed_form(base, attempt.defectId, latest_form)
            if _form_has_user_text(latest_form) else None
        )
        try:
            staged.replace(latest_form)
            try:
                _write_latest(base, attempt.defectId, attempt.attemptId, saved)
            except OSError:
                if old_form is None:
                    latest_form.unlink()
                else:
                    staged.write_bytes(old_form)
                    staged.replace(latest_form)
                raise
        except OSError:
            if archived is not None:
                archived.unlink()
            raise
    else:
        _write_latest(base, attempt.defectId, attempt.attemptId, saved)
    return ref


def save_analysis_snapshot(
    root: Path | str,
    attempt: AttemptRecord,
    snapshot: AnalysisSnapshot,
    *,
    already_locked: bool = False,
    form_text: str = "",
    promote: bool = True,
    preserve_filled_form: bool = False,
) -> AnalysisSnapshotRef:
    """Save the immutable attempt and optionally advance its current form and pointer."""

    def _write(base: Path) -> AnalysisSnapshotRef:
        dest = snapshot_path(base, attempt.defectId, attempt.attemptId)
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload = snapshot.model_dump()
        digest = snapshot.digest or snapshot_digest(payload)
        payload["digest"] = digest
        if dest.is_file():
            existing = json.loads(dest.read_text(encoding="utf-8"))
            if existing.get("digest") == digest:
                return _complete_commit(
                    base, attempt, dest, digest, existing, form_text,
                    update_latest=False, promote=promote, preserve_filled_form=preserve_filled_form,
                )
            raise SnapshotConflict(
                f"attempt {attempt.attemptId} already stored with a different digest"
            )
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(dest)
        return _complete_commit(
            base, attempt, dest, digest, payload, form_text,
            promote=promote, preserve_filled_form=preserve_filled_form,
        )

    if already_locked:
        return _write(Path(root))
    with store_lock(Path(root)) as base:
        return _write(base)


def _ledger_from_entry(
    report: TicketReport,
    resolutions: Optional[list] = None,
    previous_ledger: Optional[list] = None,
    round_ledger: Optional[list] = None,
) -> list[dict[str, Any]]:
    by_id: dict[str, Question] = {}
    for raw in previous_ledger or []:
        question = raw if isinstance(raw, Question) else Question.model_validate(raw)
        by_id[question.id] = question
    for question in list(report.rootCause.questions or []) if report.rootCause else []:
        by_id[question.id] = question
    for raw in round_ledger or []:
        question = raw if isinstance(raw, Question) else Question.model_validate(raw)
        by_id[question.id] = question
    resolved = set()
    insufficient = set()
    for item in resolutions or []:
        qid = getattr(item, "questionId", None) or (item.get("questionId") if isinstance(item, dict) else None)
        disp = getattr(item, "disposition", None) or (item.get("disposition") if isinstance(item, dict) else None)
        if not qid:
            continue
        if disp == "resolved":
            resolved.add(str(qid))
        elif disp == "insufficient":
            insufficient.add(str(qid))
    out = []
    for question in by_id.values():
        if question.id in resolved:
            question = question.model_copy(update={"status": "resolved"})
        elif question.id in insufficient and question.status == "resolved":
            question = question.model_copy(update={"status": "open"})
        out.append(question.model_dump())
    return out


def build_snapshot_from_entry(
    entry: dict[str, Any],
    *,
    revision=None,
    workspace=None,
    parent_attempt_id: Optional[str] = None,
    resolutions: Optional[list] = None,
    previous_ledger: Optional[list] = None,
    round_ledger: Optional[list] = None,
) -> AnalysisSnapshot:
    report = TicketReport.model_validate(entry)
    payload = {
        "ticketReport": report.model_dump(),
        "effectiveRevision": revision.model_dump() if revision is not None else None,
        "workspaceSnapshot": workspace.model_dump() if workspace is not None else None,
        "questionResolutions": [r.model_dump() if hasattr(r, "model_dump") else r for r in (resolutions or [])],
        "questionLedger": _ledger_from_entry(
            report, resolutions, previous_ledger, round_ledger=round_ledger
        ),
        "parentAttemptId": parent_attempt_id,
        "baseRevisionId": getattr(revision, "revisionId", None) if revision is not None else None,
    }
    digest = snapshot_digest(payload)
    return AnalysisSnapshot.model_validate({**payload, "digest": digest})
