"""Feedback import and defect continuation for formal entry points."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Callable, Optional, Sequence

from bugfix_contracts.analysis_report import AnalysisReport
from bugfix_contracts.repair import InputRevision, TaskContext
from bugfix_platform.agents.analyst.attempt_store import AttemptStoreBusy, store_lock
from bugfix_platform.agents.analyst.sessions import SessionDecision


class ResumeRequestError(ValueError):
    """The requested continuation cannot run with the supplied artifacts."""


@dataclass
class _TicketPlan:
    """单票续跑参数；批量时按票收集，单票时就是一行。"""

    defectId: str
    revision: Optional[InputRevision] = None
    sessionId: Optional[str] = None
    parentAttemptId: Optional[str] = None
    note: str = ""


@dataclass
class _BatchInputs:
    base: Path
    apply_fix: bool
    execute: bool
    on_decision: Optional[Callable[[SessionDecision], None]]
    agent3_mcp_tools: Sequence[str]
    repair_skill_path: Optional[str | Path]
    project_integrations: bool
    analyze_mode: Optional[str]
    failures: list[dict[str, str]] = field(default_factory=list)


def resume_defects(
    root: Path,
    defect_ids: Sequence[str] | None = None,
    *,
    execute: bool = False,
    apply_fix: bool = False,
    on_decision: Callable[[SessionDecision], None] | None = None,
    agent3_mcp_tools: Sequence[str] = (),
    repair_skill_path: str | Path | None = None,
    project_integrations: bool = False,
    analyze_mode: str | None = None,
) -> AnalysisReport | None:
    """批量续跑：只重算有反馈的票，未填的票保留上一轮结果。

    ``defect_ids`` 省略时扫描 ``defects/<票号>/feedback-form.md``，取所有
    用户已填写且绑定最新 attempt 的票。每票都会带上它自己的上一轮结论
    （``previousAttempt``），不是从零重跑。
    """
    ids = [_require_file_id(x) for x in defect_ids] if defect_ids is not None else None
    with store_lock(Path(root)):
        return _resume_locked(
            Path(root), ids,
            _BatchInputs(
                base=Path(root), apply_fix=apply_fix, execute=execute,
                on_decision=on_decision, agent3_mcp_tools=agent3_mcp_tools,
                repair_skill_path=repair_skill_path,
                project_integrations=project_integrations, analyze_mode=analyze_mode,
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
    repair_skill_path: str | Path | None = None,
    project_integrations: bool = False,
    analyze_mode: str | None = None,
) -> AnalysisReport | None:
    """单票续跑；``revision_id`` / ``feedback_file`` 只对单票有意义。"""
    _require_file_id(defect_id)
    if feedback_file is not None and (revision_id is not None or not (execute or apply_fix)):
        raise ResumeRequestError("feedback_file requires execution and cannot be combined with revision_id")
    with store_lock(Path(root)):
        return _resume_locked(
            Path(root), [defect_id],
            _BatchInputs(
                base=Path(root), apply_fix=apply_fix, execute=execute,
                on_decision=on_decision, agent3_mcp_tools=agent3_mcp_tools,
                repair_skill_path=repair_skill_path,
                project_integrations=project_integrations, analyze_mode=analyze_mode,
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
    if form:
        archive_feedback_form(root, feedback, text)
    return revision


def filled_ticket_ids(root: Path | str) -> list[str]:
    """扫票级表单：只返回用户填过、且绑定当前最新 attempt 的票号。"""
    from bugfix_platform.agents.analyst.analysis_store import _form_has_user_text, read_form_text
    from bugfix_platform.agents.analyst.feedback_document import _meta
    from bugfix_platform.agents.analyst.sessions import load_latest_attempt

    base = Path(root)
    hits: list[str] = []
    for form in sorted((base / "defects").glob("*/feedback-form.md")):
        if not _form_has_user_text(form):
            continue
        try:
            meta = _meta(read_form_text(form))
        except OSError:
            continue
        defect_id = (meta.get("defectId") or "").strip()
        form_attempt = (meta.get("attemptId") or "").strip()
        if not defect_id or defect_id != form.parent.name:
            continue
        try:
            latest = load_latest_attempt(base, defect_id)
        except (OSError, ValueError):
            continue
        if latest is None or latest.attemptId != form_attempt:
            # 已消费的旧表单：绑定的是上一轮，重跑前会被新一轮表单替换。
            continue
        hits.append(defect_id)
    return hits


def _import_ticket_form(base: Path, defect_id: str, parent_id: str | None) -> InputRevision | None:
    """把票级表单导入成本轮 revision；没填或已过期时返回 None。"""
    from bugfix_platform.agents.analyst.analysis_store import _form_has_user_text

    form = base / "defects" / defect_id / "feedback-form.md"
    if not form.is_file() or not _form_has_user_text(form):
        return None
    try:
        return _import_feedback_file(base, form, defect_id=defect_id, attempt_id=parent_id)
    except (ResumeRequestError, ValueError) as err:
        # 表单绑定的 attempt 已经落后（用户重新跑过一轮）时退回已导入的 revision，
        # 不能让一张过期表把整批续跑卡死。
        print(f"[resume] {defect_id} 表单未能导入：{err}", file=__import__("sys").stderr)
        return None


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
    from bugfix_platform.agents.analyst.report_store import (
        load_or_rebuild_analysis_report, merge_analysis_report, publish_analysis_report,
    )
    from bugfix_platform.agents.analyst.run import run_analyst
    from bugfix_platform.agents.analyst.feedback import load_latest_feedback
    from bugfix_platform.agents.analyst.sessions import (
        choose_session, load_latest_attempt, load_revision, resume_from_store, write_session_decision,
    )

    batch_path = base / "defect-batch.json"
    knowledge_path = base / "code-knowledge.json"
    batch = load_defect_batch(batch_path) if batch_path.is_file() else None
    requested = list(defect_ids) if defect_ids is not None else filled_ticket_ids(base)
    if not requested:
        raise ResumeRequestError(
            "没有可续跑的票：请在 defects/<票号>/feedback-form.md 的 ANSWER 标记之间填写后重试"
        )
    if batch is not None:
        known = {t.defectId for t in batch.tickets}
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

    plans: list[_TicketPlan] = []
    for defect_id in requested:
        plans.append(
            _plan_ticket(
                base, defect_id, sink=options,
                revision_id=revision_id if len(requested) == 1 else None,
                feedback_file=feedback_file if len(requested) == 1 else None,
            )
        )
    if not plans:
        raise ResumeRequestError("没有可续跑的票")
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
        repair_skill_path=options.repair_skill_path,
        project_integrations=options.project_integrations,
        analyze_mode=options.analyze_mode,
    )
    _write_round(base, report)
    merged = _merge_with_rollback(report, previous, base, options.failures)
    publish_analysis_report(base, merged, already_locked=True)
    return merged


def _plan_ticket(
    base: Path,
    defect_id: str,
    *,
    sink: _BatchInputs,
    revision_id: str | None,
    feedback_file: Path | None,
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
    else:
        # 批量续跑的输入就是票级表单；不导入它，填了等于没填。
        revision = _import_ticket_form(base, defect_id, parent_id)
        if revision is None:
            revision = load_revision(base, defect_id)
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


def _merge_with_rollback(
    report: AnalysisReport,
    previous: AnalysisReport | None,
    base: Path,
    failures: list[dict[str, str]],
) -> AnalysisReport:
    """重跑变差的票回滚到上一轮结论，避免续跑把可用的结果改坏。"""
    from bugfix_platform.agents.analyst.report_store import merge_analysis_report

    merged = merge_analysis_report(report, previous)
    if previous is None:
        return merged
    old = {t.defectId: t for t in previous.tickets}
    tickets = []
    for item in merged.tickets:
        prior = old.get(item.defectId)
        if (
            prior is not None
            and item.outcome == "other_blocked"
            and prior.outcome != "other_blocked"
        ):
            reason = str((item.blockers.detail if item.blockers else "") or "retry failed")
            failures.append({"defectId": item.defectId, "reason": reason, "kept": prior.outcome})
            print(
                f"[resume] {item.defectId} 重跑失败（{reason[:120]}），保留上一轮 {prior.outcome}",
                file=__import__("sys").stderr,
            )
            tickets.append(prior)
            continue
        tickets.append(item)
    if failures:
        round_dir = Path(base) / "rounds"
        round_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        (round_dir / f"resume-failures-{stamp}.json").write_text(
            json.dumps(failures, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    if len(tickets) == len(merged.tickets) and not failures:
        return merged
    payload = merged.model_dump()
    payload["tickets"] = [t.model_dump() for t in tickets]
    from bugfix_contracts.analysis_report import validate_analysis_report
    return validate_analysis_report(payload)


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
