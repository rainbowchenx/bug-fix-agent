"""Feedback import and defect continuation for formal entry points."""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Sequence

from bugfix_contracts.analysis_report import AnalysisReport
from bugfix_contracts.repair import InputRevision, TaskContext
from bugfix_platform.agents.analyst.attempt_store import AttemptStoreBusy, store_lock
from bugfix_platform.agents.analyst.sessions import SessionDecision
from bugfix_platform.agents.analyst.analysis_store import create_feedback_form as create_feedback_form


class ResumeRequestError(ValueError):
    """The requested continuation cannot run with the supplied artifacts."""


@dataclass
class ResumeRound:
    succeeded: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    review: dict[str, str] = field(default_factory=dict)


@dataclass
class _TicketPlan:
    """单票续跑参数；批量时按票收集，单票时就是一行。"""

    defectId: str
    revision: Optional[InputRevision] = None
    sessionId: Optional[str] = None
    parentAttemptId: Optional[str] = None


@dataclass
class _BatchInputs:
    apply_fix: bool
    execute: bool
    on_decision: Optional[Callable[[SessionDecision], None]]
    agent3_mcp_tools: Sequence[str]
    extra_skill_dirs: Sequence[str | Path] | None
    repair_skill_path: Optional[str | Path]
    project_integrations: bool
    analyze_mode: Optional[str]
    agent3_max_turns: int | None
    on_round: Callable[[ResumeRound], None] | None
    batch: bool


def resume_defects(
    root: Path,
    defect_ids: Sequence[str] | None = None,
    *,
    execute: bool = False,
    apply_fix: bool = False,
    on_decision: Callable[[SessionDecision], None] | None = None,
    agent3_mcp_tools: Sequence[str] = (),
    extra_skill_dirs: Sequence[str | Path] | None = None,
    repair_skill_path: str | Path | None = None,
    project_integrations: bool = False,
    analyze_mode: str | None = None,
    agent3_max_turns: int | None = None,
    on_round: Callable[[ResumeRound], None] | None = None,
) -> AnalysisReport | None:
    """批量续跑：只重算有反馈的票，未填的票保留上一轮结果。

    未指定票号时，选择已填写表单或已导入新反馈的票。
    每票都会带上它自己的上一轮结论
    （``previousAttempt``），不是从零重跑。
    """
    from bugfix_platform.workflow.gates import ticket_selection
    try:
        selection = ticket_selection(defect_ids, "defect_ids")
    except ValueError as exc:
        raise ResumeRequestError(str(exc)) from exc
    ids = [_require_file_id(x) for x in selection] if selection else None
    with store_lock(Path(root)):
        return _resume_locked(
            Path(root), ids,
            _BatchInputs(
                apply_fix=apply_fix, execute=execute,
                on_decision=on_decision, agent3_mcp_tools=agent3_mcp_tools,
                extra_skill_dirs=extra_skill_dirs, repair_skill_path=repair_skill_path,
                project_integrations=project_integrations, analyze_mode=analyze_mode,
                agent3_max_turns=agent3_max_turns,
                on_round=on_round, batch=True,
            ),
        )


def resume_defect(
    root: Path,
    defect_id: str,
    revision_id: str | None = None,
    *,
    execute: bool = False,
    apply_fix: bool = False,
    on_decision: Callable[[SessionDecision], None] | None = None,
    agent3_mcp_tools: Sequence[str] = (),
    feedback_file: Path | None = None,
    extra_skill_dirs: Sequence[str | Path] | None = None,
    repair_skill_path: str | Path | None = None,
    project_integrations: bool = False,
    analyze_mode: str | None = None,
    agent3_max_turns: int | None = None,
    on_round: Callable[[ResumeRound], None] | None = None,
) -> AnalysisReport | None:
    """单票续跑；``revision_id`` / ``feedback_file`` 只对单票有意义。"""
    _require_file_id(defect_id)
    if feedback_file is not None and (revision_id is not None or not (execute or apply_fix)):
        raise ResumeRequestError("feedback_file requires execution and cannot be combined with revision_id")
    with store_lock(Path(root)):
        return _resume_locked(
            Path(root), [defect_id],
            _BatchInputs(
                apply_fix=apply_fix, execute=execute,
                on_decision=on_decision, agent3_mcp_tools=agent3_mcp_tools,
                extra_skill_dirs=extra_skill_dirs, repair_skill_path=repair_skill_path,
                project_integrations=project_integrations, analyze_mode=analyze_mode,
                agent3_max_turns=agent3_max_turns,
                on_round=on_round, batch=False,
            ),
            revision_id=revision_id,
            feedback_file=feedback_file,
        )


def import_run_feedback(root: Path, source: Path) -> InputRevision:
    """导入一份反馈 JSON 或填写后的 Markdown 表，按 feedbackId 幂等。"""
    with store_lock(Path(root)):
        return _import_feedback_file(root, source)


def _require_file_id(value: str) -> str:
    if not value or value in {".", ".."} or re.search(r'[<>:"/\\|?*\x00-\x1f]', value):
        raise ResumeRequestError(f"Invalid artifact identifier: {value!r}")
    return value


def _import_feedback_file(
    root: Path, source: Path, *, defect_id: str | None = None, attempt_id: str | None = None,
    archive: bool = True,
) -> InputRevision:
    from bugfix_contracts.repair import Feedback
    from bugfix_platform.agents.analyst.feedback import import_feedback
    from bugfix_platform.agents.analyst.feedback_document import archive_feedback_form, parse_feedback_form

    from bugfix_platform.agents.analyst.analysis_store import read_form_text

    text = read_form_text(source)
    form = source.suffix.lower() in {".md", ".markdown"} or "BUGFIX_FEEDBACK_FORM" in text
    feedback = parse_feedback_form(text, store=root) if form else Feedback.model_validate(json.loads(text))
    _require_file_id(feedback.defectId)
    _require_file_id(feedback.feedbackId)
    if defect_id is not None and feedback.defectId != defect_id:
        raise ResumeRequestError(f"feedback defectId {feedback.defectId!r} does not match {defect_id!r}")
    if feedback.attemptId:
        _require_file_id(feedback.attemptId)
        if attempt_id is not None and feedback.attemptId != attempt_id:
            raise ResumeRequestError(f"stale feedback for attempt {feedback.attemptId}; current attempt: {attempt_id}")
    if attempt_id is not None and not feedback.attemptId:
        feedback = feedback.model_copy(update={"attemptId": attempt_id})
    revision = import_feedback(Path(root), feedback, already_locked=True)
    if form and archive:
        archive_feedback_form(root, feedback, text)
    return revision


def filled_ticket_ids(root: Path | str) -> list[str]:
    """Include pending imports as well as filled forms. Validate per ticket under the store lock."""
    from bugfix_platform.agents.analyst.analysis_store import _form_has_user_text
    from bugfix_platform.agents.analyst.sessions import load_latest_attempt, load_revision

    ids = []
    defects = Path(root) / "defects"
    for folder in sorted({p.parent for name in ("feedback-form.md", "feedback-latest.json")
                          for p in defects.glob(f"*/{name}")}):
        try:
            pending = _form_has_user_text(folder / "feedback-form.md")
            if not pending and (folder / "feedback-latest.json").is_file():
                latest = load_latest_attempt(Path(root), folder.name)
                revision = load_revision(Path(root), folder.name)
                pending = revision is not None and (not latest or latest.revisionId != revision.revisionId)
        except (OSError, ValueError, KeyError):
            pending = True  # Isolate read errors during planning so other tickets proceed.
        if pending:
            ids.append(folder.name)
    return ids


def _import_ticket_form(base: Path, defect_id: str, parent_id: str | None) -> InputRevision | None:
    """Import a filled ticket form. A blank or absent form has no revision."""
    from bugfix_platform.agents.analyst.analysis_store import _form_has_user_text

    form = base / "defects" / defect_id / "feedback-form.md"
    if not _form_has_user_text(form):
        return None
    if parent_id is None:
        raise ResumeRequestError("no initial Agent3 attempt to attach feedback")
    return _import_feedback_file(base, form, defect_id=defect_id, attempt_id=parent_id, archive=False)


def _resume_locked(
    base: Path,
    defect_ids: Optional[Sequence[str]],
    options: _BatchInputs,
    *,
    revision_id: str | None = None,
    feedback_file: Path | None = None,
) -> AnalysisReport | None:
    """批量续跑主体；``defect_ids`` 为 None 时扫描已填表单。"""
    from bugfix_contracts.code_knowledge import validate_code_knowledge
    from bugfix_contracts.defect_batch import load_defect_batch
    from bugfix_platform.agents.analyst.analysis_store import _form_has_user_text, read_form_text
    from bugfix_platform.agents.analyst.feedback_document import _meta, stale_form_message
    from bugfix_platform.agents.analyst.report import resume_failure_reason
    from bugfix_platform.agents.analyst.report_store import (
        load_or_rebuild_analysis_report, merge_analysis_report, publish_analysis_report,
    )
    from bugfix_platform.agents.analyst.run import run_analyst
    from bugfix_platform.agents.analyst.sessions import resume_from_store

    batch_path = base / "defect-batch.json"
    knowledge_path = base / "code-knowledge.json"
    batch = load_defect_batch(batch_path) if batch_path.is_file() else None
    requested = list(defect_ids) if defect_ids is not None else filled_ticket_ids(base)
    if not requested:
        raise ResumeRequestError(
            "没有可续跑的票，请填写票级反馈表或导入新的反馈"
        )
    known = {t.defectId for t in batch.tickets} if batch is not None else None
    if known is not None and defect_ids is not None:
        unknown = [x for x in requested if x not in known]
        if unknown:
            raise ResumeRequestError(f"unknown defect: {', '.join(unknown)}")
    previous = None
    knowledge = None
    if options.apply_fix or options.execute:
        if batch is None or not knowledge_path.is_file():
            raise ResumeRequestError("resume execution needs defect-batch.json and code-knowledge.json")
        knowledge = validate_code_knowledge(json.loads(knowledge_path.read_text(encoding="utf-8")))
        previous = load_or_rebuild_analysis_report(
            base,
            product_line=batch.productLine,
            work_dir=knowledge.workDir,
            apply_fix=options.apply_fix,
        )
    if not options.apply_fix and not options.execute:
        for defect_id in requested:
            decision = resume_from_store(base, defect_id, revision_id)
            if options.on_decision is not None:
                options.on_decision(decision)
        return None
    assert knowledge is not None and batch is not None
    work_dir = previous.workDir if previous is not None else knowledge.workDir

    requested_set = set(requested)
    round_result = ResumeRound(skipped=[t.defectId for t in batch.tickets if t.defectId not in requested_set])
    plans: list[_TicketPlan] = []
    for defect_id in requested:
        try:
            _require_file_id(defect_id)
            if known is not None and defect_id not in known:
                raise ResumeRequestError(f"unknown defect: {defect_id}")
            plan = _plan_ticket(
                base, defect_id, sink=options,
                revision_id=revision_id, feedback_file=feedback_file,
                require_form=defect_ids is None,
            )
        except (OSError, ValueError, KeyError) as err:
            if not options.batch:
                raise ResumeRequestError(f"{defect_id}: {err}") from err
            round_result.failed[defect_id] = str(err)
        else:
            plans.append(plan)
    merged = previous
    if plans:
        report = run_analyst(
            work_dir=work_dir,
            defect_batch=batch,
            code_knowledge=knowledge,
            apply_fix=options.apply_fix,
            ticket_ids=[p.defectId for p in plans],
            revisions={p.defectId: p.revision for p in plans if p.revision is not None},
            session_ids={p.defectId: p.sessionId for p in plans if p.sessionId},
            parent_attempt_ids={p.defectId: p.parentAttemptId for p in plans if p.parentAttemptId},
            artifact_dir=base,
            already_locked=True,
            agent3_mcp_tools=options.agent3_mcp_tools,
            extra_skill_dirs=options.extra_skill_dirs,
            repair_skill_path=options.repair_skill_path,
            project_integrations=options.project_integrations,
            analyze_mode=options.analyze_mode,
            agent3_max_turns=options.agent3_max_turns,
            preserve_filled_form=revision_id is not None,
        )
        _write_round(base, report)
        prior_ids = {ticket.defectId for ticket in previous.tickets} if previous else set()
        parents = {plan.defectId for plan in plans if plan.parentAttemptId}
        committed = []
        for item in report.tickets:
            failure = resume_failure_reason(
                item.outcome, item.deliveryError, item.blockers.detail if item.blockers else None,
            )
            if failure is not None:
                round_result.failed[item.defectId] = failure
                if item.defectId in parents and item.defectId in prior_ids:
                    continue
            else:
                round_result.succeeded.append(item.defectId)
                if revision_id is not None and item.attemptId:
                    form = base / "defects" / item.defectId / "feedback-form.md"
                    if _form_has_user_text(form):
                        bound = _meta(read_form_text(form)).get("attemptId")
                        if bound != item.attemptId:
                            reason = stale_form_message(item.defectId, bound or "?", item.attemptId)
                            round_result.review[item.defectId] = reason
                            print(f"[resume] {item.defectId}: {reason}", file=sys.stderr)
            committed.append(item)
        merged = merge_analysis_report(report.model_copy(update={"tickets": committed}), previous)
        publish_analysis_report(base, merged, already_locked=True)
    if round_result.failed:
        _write_failures(base, round_result, previous)
    if options.on_round is not None:
        options.on_round(round_result)
    return merged


def _plan_ticket(
    base: Path,
    defect_id: str,
    *,
    sink: _BatchInputs,
    revision_id: str | None,
    feedback_file: Path | None,
    require_form: bool,
) -> _TicketPlan:
    """收集单票的 revision / 会话 / 父尝试；父尝试让模型接着上一轮往下走。"""
    from bugfix_platform.agents.analyst.feedback import load_latest_feedback
    from bugfix_platform.agents.analyst.sessions import (
        choose_session, load_latest_attempt, load_revision, write_session_decision,
    )

    latest = load_latest_attempt(base, defect_id)
    if latest is None and (base / "defects" / defect_id / "latest.json").exists():
        raise ResumeRequestError(f"cannot read latest attempt for {defect_id}")
    parent_id = latest.attemptId if latest else None
    if feedback_file is not None:
        if parent_id is None:
            raise ResumeRequestError(f"no initial Agent3 attempt to attach feedback for {defect_id}")
        revision = _import_feedback_file(base, feedback_file, defect_id=defect_id, attempt_id=parent_id)
    elif revision_id is not None:
        revision = load_revision(base, defect_id)
    else:
        revision = _import_ticket_form(base, defect_id, parent_id)
        if revision is None:
            revision = load_revision(base, defect_id)
            if require_form and (not revision or (latest and latest.revisionId == revision.revisionId)):
                raise ResumeRequestError("feedback form is empty or missing, no new feedback imported")
    current_id = revision.revisionId if revision is not None else None
    if revision_id is not None and revision_id != current_id:
        raise ResumeRequestError(f"stale or unknown revision {revision_id}; current revision: {current_id or 'none'}")
    if current_id is not None:
        feedback = load_latest_feedback(base, defect_id, revision_id=current_id)
        if feedback is None:
            raise ResumeRequestError(f"cannot read feedback for revision {current_id}")
        already_used = latest is not None and latest.revisionId == current_id
        if feedback.attemptId and feedback.attemptId != parent_id and not already_used:
            raise ResumeRequestError(f"stale feedback for attempt {feedback.attemptId}; current attempt: {parent_id or 'none'}")
    decision = choose_session(TaskContext(defectId=defect_id, revision=revision), latest)
    write_session_decision(base, defect_id, decision)
    if sink.on_decision is not None:
        sink.on_decision(decision)
    return _TicketPlan(
        defectId=defect_id, revision=revision,
        sessionId=decision.sessionId, parentAttemptId=parent_id,
    )


def _write_failures(
    base: Path,
    result: ResumeRound,
    previous: AnalysisReport | None,
) -> None:
    old = {t.defectId: t.outcome for t in previous.tickets} if previous else {}
    failures = []
    for defect_id, reason in result.failed.items():
        failure = {"defectId": defect_id, "reason": reason}
        if defect_id in old:
            failure["kept"] = old[defect_id]
        failures.append(failure)
        print(f"[resume] {defect_id}: {reason}", file=sys.stderr)
    round_dir = base / "rounds"
    round_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    (round_dir / f"resume-failures-{stamp}.json").write_text(
        json.dumps(failures, ensure_ascii=False, indent=2), encoding="utf-8",
    )


def _write_round(base: Path, report: AnalysisReport) -> None:
    dumped = report.model_dump()
    round_dir = base / "rounds"
    round_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    names = "-".join(t.defectId for t in report.tickets) or "resume"
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", names)[:120]
    (round_dir / f"{safe}-{stamp}.json").write_text(
        json.dumps(dumped, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
