from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from textwrap import dedent
from typing import Any, Mapping, Optional, Sequence
from uuid import uuid4

from bugfix_platform.agents.analyst.attempt_store import AttemptStoreBusy
from bugfix_platform.agents.analyst.batch_worktree import BatchStateError, BatchWorktree
from bugfix_platform.agents.analyst.checks import run_check
from bugfix_platform.agents.analyst.commit_message import normalize_commit_message
from bugfix_platform.agents.analyst.context import build_task_context
from bugfix_platform.agents.analyst.evidence import validate_edit_decision
from bugfix_platform.agents.analyst.feedback import classify_patch_state
from bugfix_platform.agents.analyst.loop import assertion_removal_warning, run_ticket
from bugfix_platform.agents.analyst.report import render_report, resume_failure_reason
from bugfix_platform.agents.analyst.route import route_ticket, slice_ticket
from bugfix_platform.agents.analyst.sessions import load_latest_attempt
from bugfix_platform.agents.analyst.workspace import (
    collect_patch,
    prepare_workspace,
    workspace_digest,
    workspace_snapshot,
)
from bugfix_contracts import CodeKnowledge, is_match_pool
from bugfix_contracts.code_knowledge import DefectCodeMatch
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.analysis_report import SdkUsage, TicketReport
from bugfix_contracts.repair import (
    REPAIR_SCHEMA_VERSION,
    AttemptRecord,
    EditDecision,
    Evidence,
    InputRevision,
    PatchSet,
    TaskContext,
    VerificationRun,
    WorkspaceSnapshot,
)
from bugfix_platform.sdk.analyze import (
    AnalyzeRequest, AnalyzeRunner, extract_source_fragment, resolve_analyze_max_turns,
)
from bugfix_platform.sdk.analyze_evidence import (
    bind_upstream_locations, select_investigation, upstream_reference_ids,
)
from bugfix_platform.sdk.cartography import profile_reading_playbook
from bugfix_platform.sdk.codegraph import CodeGraphStatus
from bugfix_platform.sdk.fix import FixRequest, FixResult, FixRunner
from bugfix_platform.sdk.project_mcp import ProjectMcp
from bugfix_platform.sdk.skill_inject import InjectedSkill, repair_skill_commands
from bugfix_platform.sdk.turn_budget import TicketTurnBudget


@dataclass
class TicketAttemptInputs:
    work_dir: str
    out_dir: str | None
    locked: bool
    revisions: Mapping[str, InputRevision]
    sessions: Mapping[str, str]
    parents: Mapping[str, str]
    matches: Mapping[str, DefectCodeMatch]
    knowledge: CodeKnowledge
    runner: AnalyzeRunner
    injected: Sequence[InjectedSkill]
    codegraph: CodeGraphStatus
    project_mcp: ProjectMcp
    repair_skill: InjectedSkill | None
    want_fix: bool
    fixer: FixRunner | None
    fix_fn: FixRunner | None
    fix_skills: Sequence[InjectedSkill]
    remaining: int | None
    analyze_sources: list[str]
    skill_reads: set[str]
    batch: BatchWorktree | None = None
    source_dir: str | None = None
    preserve_filled_form: bool = False
    agent3_max_turns: int | None = None


def run_ticket_attempt(raw: BatchTicket, inputs: TicketAttemptInputs) -> dict[str, Any]:
    revision = inputs.revisions.get(raw.defectId)
    ticket = _promote_after_revision(_ticket_with_revision(raw, revision), revision)
    if not is_match_pool(ticket.pool):
        entry = _sideline_entry(ticket)
        bases = inputs.batch.heads() if inputs.batch else None
        parent_id = inputs.parents.get(ticket.defectId)
        entry["baselineShas"] = bases
        return _persist_ticket_entry(
            inputs.out_dir,
            entry,
            _attempt_from_entry(
                entry, revision=revision, session_id=inputs.sessions.get(ticket.defectId),
                parent_attempt_id=parent_id,
            ).model_copy(update={"baselineShas": bases}),
            already_locked=inputs.locked,
            revision=revision,
            keep_parent_on_failure=parent_id is not None,
            preserve_filled_form=inputs.preserve_filled_form,
        )
    batch = inputs.batch
    try:
        bases = batch.check_ready() if batch else None
    except RuntimeError as err:
        raise BatchStateError(str(err)) from err
    result: dict[str, Any] | None = None
    try:
        with workspace_snapshot(Path(inputs.work_dir), freeze=inputs.want_fix) as snapshot:
            result = _run_matched_ticket(ticket, inputs, revision, snapshot, bases)
        return result
    finally:
        delivered = result and result.get("repairShas") and result.get("outcome") == "patch_ready"
        if batch and bases and inputs.want_fix and not delivered:
            try:
                batch.reset(bases)
            except Exception as err:
                raise BatchStateError(f"Could not roll back {ticket.defectId}: {err}") from err


def _run_matched_ticket(
    ticket: BatchTicket,
    inputs: TicketAttemptInputs,
    revision: InputRevision | None,
    snapshot: WorkspaceSnapshot,
    bases: dict[str, str] | None = None,
) -> dict[str, Any]:
    sess_map, parent_map = inputs.sessions, inputs.parents
    out_dir, locked, work_dir = inputs.out_dir, inputs.locked, inputs.work_dir
    match_by_id, code_knowledge = inputs.matches, inputs.knowledge
    runner, injected, cg_status = inputs.runner, inputs.injected, inputs.codegraph
    want_fix, fixer, fix_fn, fix_skills = inputs.want_fix, inputs.fixer, inputs.fix_fn, inputs.fix_skills
    spec_atlas = code_knowledge.specAtlas.model_dump()
    routed = route_ticket(ticket, match_by_id.get(ticket.defectId))
    match = match_by_id.get(ticket.defectId)
    investigation = match.model_dump() if match else {}
    packet = select_investigation(work_dir, investigation, routed, defect_id=ticket.defectId)
    upstream = {ref["evidenceId"]: ref for ref in packet.get("verifiedReferences", [])}
    upstream_searches = tuple(code_knowledge.investigationSearches)
    entry: dict[str, Any] = {
        "defectId": ticket.defectId,
        "ticket": slice_ticket(ticket),
        **routed,
    }
    analyze_session: Optional[str] = None
    usage = None
    turn_budget = TicketTurnBudget(configured_limit=inputs.agent3_max_turns)
    tool_history = None
    resume_session = sess_map.get(ticket.defectId)
    previous_payload = None
    parent_attempt = parent_map.get(ticket.defectId)
    parent_explicit = parent_attempt is not None
    analysis_checks: list[VerificationRun] = []
    analysis_attempt_id = uuid4().hex[:12] if not want_fix else None
    analysis_commands = frozenset(repair_skill_commands(inputs.repair_skill)) if not want_fix else frozenset()
    command_dir = Path(inputs.source_dir or work_dir).resolve()

    def execute_analysis_command(argv: tuple[str, ...]) -> VerificationRun:
        run = _run_skill_check(argv, analysis_commands, command_dir, out_dir, ticket.defectId, analysis_attempt_id)
        analysis_checks.append(run)
        return run
    if out_dir and parent_attempt is None:
        latest_prev = load_latest_attempt(Path(out_dir), ticket.defectId)
        if latest_prev is not None:
            parent_attempt = latest_prev.attemptId
    if out_dir and parent_attempt:
        from bugfix_platform.agents.analyst.continuation import build_previous_attempt
        from bugfix_platform.agents.analyst.feedback import load_latest_feedback
        try:
            previous_ctx = build_previous_attempt(
                out_dir,
                ticket.defectId,
                parent_attempt,
                current_snapshot=snapshot,
                feedback=load_latest_feedback(
                    Path(out_dir), ticket.defectId,
                    revision_id=revision.revisionId if revision is not None else None,
                ),
                worktree=work_dir,
            )
            if revision is not None:
                previous_ctx = previous_ctx.model_copy(
                    update={"questionAnswers": list(revision.questionAnswers or previous_ctx.questionAnswers)}
                )
            previous_payload = previous_ctx.model_dump()
        except (OSError, ValueError) as err:
            if parent_explicit:
                raise RuntimeError(
                    f"parent snapshot missing or corrupt for {ticket.defectId}/{parent_attempt}: {err}"
                ) from err
            previous_payload = None
        from bugfix_platform.agents.analyst.attempt_store import load_attempt

        try:
            parent = load_attempt(Path(out_dir) / "defects" / ticket.defectId / "attempts" / parent_attempt / "attempt.json")
            tool_history = parent.analysisToolHistory
        except (OSError, ValueError):
            pass  # Older or unavailable history leaves exploration available.
    if inputs.remaining is None or inputs.remaining > 0:
        analyze_max_turns = inputs.agent3_max_turns or resolve_analyze_max_turns()
        result = runner(
            AnalyzeRequest(
                work_dir=work_dir,
                max_turns=min(8, analyze_max_turns) if ticket.pool == "needs_info" else analyze_max_turns,
                turn_budget=turn_budget,
                ticket=ticket,
                routed=routed,
                injected_skills=tuple(injected),
                cartography_profile=code_knowledge.cartographyProfile,
                architecture=code_knowledge.architecture.model_dump(),
                reading_playbook=profile_reading_playbook(
                    code_knowledge.cartographyProfile
                ),
                apply_fix=want_fix,
                spec_atlas=spec_atlas,
                codegraph=cg_status,
                project_mcp=inputs.project_mcp,
                repair_skill=inputs.repair_skill,
                investigation=investigation,
                investigation_packet=packet,
                upstream_searches=upstream_searches,
                resume_session_id=resume_session,
                source_digest=snapshot.contentDigest,
                tool_history=tool_history,
                previous_attempt=previous_payload,
                artifact_dir=out_dir,
                execute_skill_command=execute_analysis_command if analysis_commands else None,
                skill_command_dir=str(command_dir) if analysis_commands else None,
            )
        )
        inputs.skill_reads.update(result.skill_reads)
        entry.update(result.payload)
        usage = result.usage
        entry["analysisStatus"] = ("incomplete" if result.source == "sdk_fallback" else "completed" if result.source == "sdk" else "not_executed")
        read_refs={str(Path(p).resolve()) for p in result.read_paths}
        entry["attachments"]=[{"ref":ref, "availability":"available" if (Path(work_dir)/ref).is_file() else "unknown",
            "read":str((Path(work_dir)/ref).resolve()) in read_refs} for ref in ticket.attachmentRefs or []]
        inputs.analyze_sources.append(result.source)
        analyze_session = result.session_id
        tool_history = result.tool_history
        _note = " ".join(str(result.detail or "").split())
        if _note:
            print(
                f"[agent3] analyze={result.source}; {_note[:200]}", file=sys.stderr
            )
        loc = dict(entry.get("localization") or {})
        note_bits = [x for x in [loc.get("notes"), f"analyze={result.source}"] if x]
        if result.detail:
            note_bits.append(result.detail)
        loc["notes"] = "; ".join(note_bits)
        entry["localization"] = loc
        if inputs.remaining is not None:
            inputs.remaining -= 1
    entry = _persist_candidate_snippets(Path(work_dir), entry)

    if not want_fix and entry.get("outcome") == "patch_ready":
        entry["outcome"] = "plan_only"
        entry["patch"] = None
        if not (entry.get("proposedFix") or {}).get("summary"):
            entry["proposedFix"] = {
                "summary": "See rootCause; patch gated off by applyFix=false",
                "steps": [],
                "targetFiles": [],
            }
        entry["blockers"] = None

    def _bind_current(entry_obj: dict[str, Any], *, drifted_flag: bool):
        from bugfix_platform.agents.analyst.claims import bind_claims, evidence_aliases
        bind_upstream_locations(entry_obj, upstream)
        context = build_task_context(
            ticket,
            code_knowledge,
            revision=revision,
            snapshot=snapshot,
            generate_patch=want_fix,
            read_attachments=[a["ref"] for a in entry_obj.get("attachments", []) if a.get("read")],
        )
        cited = upstream_reference_ids(entry_obj)
        context.evidence.extend(
            Evidence(
                evidenceId=evidence_id, category="code_observation", source="agent2",
                summary=ref["claim"], path=ref["path"], repoId=ref["repoPath"],
                revision=ref["revision"], persistentRef=f"code-knowledge.json#{evidence_id}",
                validity="historical" if drifted_flag else "valid",
            )
            for evidence_id, ref in upstream.items() if evidence_id in cited
        )
        ctx_obj = _verify_current_code(
            _context_with_analysis(context, entry_obj),
            Path(work_dir),
            entry_obj,
        )
        cands = (entry_obj.get("localization") or {}).get("candidates") or []
        entry_obj["rootCause"] = bind_claims(
            entry_obj.get("rootCause") or {},
            ctx_obj.evidence,
            cands,
            ticket.defectId,
            drifted=drifted_flag,
        )
        ctx_obj = ctx_obj.model_copy(update={"claims": entry_obj["rootCause"].get("claims", [])})
        aliases, _ = evidence_aliases(ctx_obj.evidence, cands, ticket.defectId)
        return ctx_obj, aliases

    drifted = bool(
        snapshot.contentDigest
        and workspace_digest(Path(work_dir)) != snapshot.contentDigest
    )
    if drifted:
        loc = dict(entry.get("localization") or {})
        loc["notes"] = "; ".join(
            x
            for x in [loc.get("notes"), "source changed after analyze; refuse edit"]
            if x
        )
        entry["localization"] = loc
    ctx, aliases = _bind_current(entry, drifted_flag=drifted)
    resolutions = []
    round_ledger: list[Any] = []
    conv = None
    from bugfix_contracts.repair import AnalysisSnapshotRef, PreviousAttemptContext, Question
    from bugfix_platform.agents.analyst.continuation import consume_question_answers
    proposed = [Question.model_validate(q) for q in (entry.get("rootCause") or {}).get("questions") or []]
    if previous_payload:
        prev = PreviousAttemptContext.model_validate(previous_payload)
    else:
        prev = PreviousAttemptContext(
            attemptId="fresh",
            digest="0" * 64,
            analysisRef=AnalysisSnapshotRef(path="fresh", digest="0" * 64, attemptId="fresh"),
            openQuestions=[],
            questionLedger=[],
            confirmedTarget=str((entry.get("ticket") or {}).get("expected") or ticket.expected or ""),
        )
    if previous_payload or proposed:
        conv = consume_question_answers(
            prev,
            revision,
            proposed,
            list(ctx.evidence),
            revision_id=revision.revisionId if revision is not None else "round",
            evidence_aliases=aliases,
        )
        resolutions = conv.resolutions
        round_ledger = [q.model_dump() for q in (conv.questionLedger or [])]
        root = dict(entry.get("rootCause") or {})
        root["questions"] = [q.model_dump() for q in conv.openQuestions]
        entry["rootCause"] = root
        if conv.needsClosingPass and previous_payload and turn_budget.can_start:
            close = runner(
                AnalyzeRequest(
                    work_dir=work_dir,
                    max_turns=2,
                    turn_budget=turn_budget,
                    ticket=ticket,
                    routed=routed,
                    injected_skills=tuple(injected),
                    cartography_profile=code_knowledge.cartographyProfile,
                    architecture=code_knowledge.architecture.model_dump(),
                    reading_playbook=profile_reading_playbook(
                        code_knowledge.cartographyProfile
                    ),
                    apply_fix=want_fix,
                    spec_atlas=spec_atlas,
                    codegraph=cg_status,
                    project_mcp=inputs.project_mcp,
                    repair_skill=inputs.repair_skill,
                    investigation=investigation,
                    investigation_packet=None if drifted else packet,
                    upstream_searches=upstream_searches,
                    resume_session_id=analyze_session or resume_session,
                    source_digest=None if drifted else snapshot.contentDigest,
                    tool_history=None if drifted else tool_history,
                    previous_attempt={
                        **previous_payload,
                        "closingPass": True,
                        "violations": conv.violations,
                        "openQuestions": [q.model_dump() for q in conv.openQuestions],
                    },
                    artifact_dir=out_dir,
                )
            )
            if close.usage is not None:
                usage = close.usage if usage is None else usage.plus(close.usage)
            if close.session_id:
                analyze_session, tool_history = close.session_id, close.tool_history
            close_root = close.payload.get("rootCause") if isinstance(close.payload.get("rootCause"), dict) else {}
            for key in ("proposedFix", "localization", "outcome"):
                if key in close.payload:
                    entry[key] = close.payload[key]
            if close_root:
                merged_root = dict(entry.get("rootCause") or {})
                for key in ("summary", "ruledOut", "claims", "questions"):
                    if close_root.get(key) is not None:
                        merged_root[key] = close_root[key]
                entry["rootCause"] = merged_root
            drifted = bool(
                snapshot.contentDigest
                and workspace_digest(Path(work_dir)) != snapshot.contentDigest
            )
            if drifted:
                loc = dict(entry.get("localization") or {})
                loc["notes"] = "; ".join(
                    x
                    for x in [loc.get("notes"), "source changed after analyze; refuse edit"]
                    if x
                )
                entry["localization"] = loc
            ctx, aliases = _bind_current(entry, drifted_flag=drifted)
            proposed_close = [
                Question.model_validate(q) for q in (close_root.get("questions") or [])
            ]
            conv = consume_question_answers(
                prev,
                revision,
                proposed_close or proposed,
                list(ctx.evidence),
                revision_id=revision.revisionId if revision is not None else "round",
                evidence_aliases=aliases,
            )
            resolutions = conv.resolutions
            round_ledger = [q.model_dump() for q in (conv.questionLedger or [])]
            root = dict(entry.get("rootCause") or {})
            root["questions"] = [q.model_dump() for q in conv.openQuestions]
            entry["rootCause"] = root
        if conv.needsClosingPass or conv.analysisIncomplete:
            entry["analysisStatus"] = "incomplete"
            loc = dict(entry.get("localization") or {})
            loc["notes"] = "; ".join(
                x
                for x in [
                    loc.get("notes"),
                    "closing pass incomplete" if conv.needsClosingPass else "analysis incomplete",
                    *conv.violations[:3],
                ]
                if x
            )
            entry["localization"] = loc
        ctx = ctx.model_copy(
            update={
                "questionResolutions": resolutions,
                "analysisIncomplete": bool(conv.analysisIncomplete or conv.needsClosingPass),
            }
        )
    decision = _decision_from_entry(entry, ctx)
    gate_errors = validate_edit_decision(ctx, decision)
    if drifted:
        gate_errors = list(gate_errors) + ["source changed after analyze"]
    if gate_errors:
        decision = EditDecision.model_validate(
            {
                **decision.model_dump(),
                "allowed": False,
                "reason": "; ".join(gate_errors),
            }
        )
    else:
        decision = EditDecision.model_validate(
            {**decision.model_dump(), "allowed": True}
        )
    if want_fix and decision.allowed and not turn_budget.can_start:
        decision = decision.model_copy(update={"allowed": False, "reason": "ticket SDK turn budget exhausted"})
        if turn_budget.configured_limit is not None:
            entry["deliveryError"] = "Ticket SDK turn budget exhausted before editing"
    session_id = analyze_session or resume_session
    if want_fix and fixer is not None and decision.allowed and turn_budget.can_start and entry.get("outcome") in (
        "plan_only",
        "patch_ready",
    ):
        if previous_payload:
            entry = {**entry, "previousAttempt": previous_payload}
        attempt, entry = _run_fix_loop(
            work_dir=work_dir,
            ticket=ticket,
            entry=entry,
            context=ctx.model_copy(update={"generatePatch": True}),
            decision=decision,
            fixer=fixer,
            fix_fn=fix_fn,
            fix_skills=fix_skills,
            project_mcp=inputs.project_mcp,
            repair_skill=inputs.repair_skill,
            out_dir=out_dir,
            snapshot=snapshot,
            revision=revision,
            session_id=session_id,
            turn_budget=turn_budget,
            parent_attempt_id=parent_attempt,
            previous_attempt=previous_payload,
            upstream=upstream,
            batch=inputs.batch,
        )
    else:
        if want_fix and entry.get("outcome") == "patch_ready" and not decision.allowed:
            entry["outcome"] = "plan_only"
            entry["patch"] = None
            if not (entry.get("proposedFix") or {}).get("summary"):
                entry["proposedFix"] = {
                    "summary": "See rootCause; edit gate rejected this turn",
                    "steps": [],
                    "targetFiles": [],
                }
            entry["blockers"] = None
            loc = dict(entry.get("localization") or {})
            loc["notes"] = "; ".join(
                x for x in [loc.get("notes"), f"edit-gate: {decision.reason}"] if x
            )
            entry["localization"] = loc
        attempt = _attempt_from_entry(
            entry,
            revision=revision,
            session_id=session_id,
            decision=decision,
            evidence=list(ctx.evidence),
            parent_attempt_id=parent_attempt,
            attempt_id=analysis_attempt_id,
            checks=analysis_checks,
        )
    entry = _attach_checks_to_entry(entry, attempt)
    if inputs.batch and bases:
        attempt, entry = _deliver_batch_ticket(inputs.batch, bases, ticket, attempt, entry)
    if turn_budget.used:
        entry["sdkTurnBudgetUsed"] = turn_budget.used
    if usage is not None:
        usage.reusedReferences = len(upstream)
        usage.upstreamReferencesUsed = len({
            ev.evidenceId for ev in ctx.evidence if ev.source == "agent2" and ev.validity == "valid"
        })
        entry["analysisUsage"] = usage.model_dump()
    if tool_history and not drifted and tool_history.sessionId == attempt.sessionId:
        attempt = attempt.model_copy(update={"analysisToolHistory": tool_history})
    return _persist_ticket_entry(
        out_dir,
        entry,
        attempt,
        already_locked=locked,
        revision=revision,
        workspace=snapshot.model_copy(update={"freezeRoot": None}),
        resolutions=resolutions,
        previous_ledger=(previous_payload or {}).get("questionLedger") or (previous_payload or {}).get("openQuestions"),
        round_ledger=round_ledger,
        keep_parent_on_failure=parent_explicit,
        preserve_filled_form=inputs.preserve_filled_form,
    )

_SIDELINE_OUTCOME = {
    "duplicate": ("other_blocked", "duplicate"),
    "excluded": ("other_blocked", "excluded"),
    "security": ("not_code", "security"),
    "hard_reject": ("not_code", "hard_reject"),
}

_OUTCOME_RESOLUTION = {
    "plan_only": "analysis_only",
    "patch_ready": "patch_produced",
    "needs_ticket_info": "needs_information",
    "needs_test_env": "needs_environment",
    "needs_design_input": "needs_business_decision",
    "not_code": "external_component",
    "config_or_dependency": "external_component",
    "unlocalized": "unlocalized",
    "other_blocked": "incomplete",
}

def _ticket_with_revision(ticket: BatchTicket, revision: Optional[InputRevision]) -> BatchTicket:
    if revision is None:
        return ticket
    updates: dict[str, Any] = {"revisionId": revision.revisionId}
    for field in ("observed", "expected", "steps"):
        if field in revision.model_fields_set:
            updates[field] = getattr(revision, field)
    if revision.feedbackText:
        updates["observed"] = "\n".join(x for x in [updates.get("observed", ticket.observed), "User feedback: " + revision.feedbackText] if x)
    if "attachments" in revision.model_fields_set:
        updates["attachmentRefs"] = list(revision.attachments)
    return ticket.model_copy(update=updates) if updates else ticket


def _promote_after_revision(
    ticket: BatchTicket, revision: Optional[InputRevision]
) -> BatchTicket:
    """用户补充后重新评估 needs_info，不再用原 pool 永久阻断分析。"""
    if revision is None or ticket.pool != "needs_info":
        return ticket
    filled = bool(
        (ticket.observed or "").strip()
        or (ticket.expected or "").strip()
        or (ticket.steps or "").strip()
        or (revision.observed or "").strip()
    )
    if not filled:
        return ticket
    return ticket.model_copy(update={"pool": "strict"})


def _context_with_analysis(context: TaskContext, entry: dict[str, Any]) -> TaskContext:
    extra = list(context.evidence)
    seen = {e.evidenceId for e in extra}
    loc = entry.get("localization") or {}
    for i, cand in enumerate(loc.get("candidates") or [], start=1):
        if not isinstance(cand, dict) or not cand.get("path"):
            continue
        eid = f"a3-loc-{entry.get('defectId')}-{i}"
        if eid in seen:
            continue
        extra.append(
            Evidence(
                evidenceId=eid,
                category="code_observation",
                source=str(cand.get("source") or "analyze"),
                summary=str(cand.get("why") or cand["path"]),
                path=str(cand["path"]),
                repoId=str(cand.get("repoPath") or "."),
                validity="pending_review",
            )
        )
        seen.add(eid)
    return context.model_copy(update={"evidence": extra, "claims": (entry.get("rootCause") or {}).get("claims", [])})


def _verify_current_code(
    context: TaskContext, work_dir: Path, entry: dict[str, Any]
) -> TaskContext:
    """按 repoPath 读候选文件；仅当机制/符号出现在正文中才记 valid。"""
    extra = list(context.evidence)
    seen = {e.evidenceId for e in extra}
    loc = entry.get("localization") or {}
    root = entry.get("rootCause") or {}
    proposed = entry.get("proposedFix") or {}
    for i, cand in enumerate(loc.get("candidates") or [], start=1):
        if not isinstance(cand, dict) or not cand.get("path"):
            continue
        if cand.get("snippetSource") == "verified_agent2" and cand.get("evidenceId") in seen:
            continue
        path = _resolve_candidate_file(work_dir, cand)
        eid = f"read-{entry.get('defectId')}-{i}"
        if eid in seen:
            continue
        if not path.is_file():
            extra.append(
                Evidence(
                    evidenceId=eid,
                    category="code_observation",
                    source="read",
                    summary=f"missing {cand.get('repoPath') or '.'}/{cand['path']}",
                    path=str(cand["path"]),
                    repoId=str(cand.get("repoPath") or "."),
                    validity="invalid",
                )
            )
            seen.add(eid)
            continue
        body = path.read_text(encoding="utf-8", errors="replace")
        symbol = str(cand.get("symbol") or "").strip()
        tokens = _mechanism_tokens(
            " ".join(
                part
                for part in [symbol, str(root.get("summary") or ""), str(proposed.get("summary") or "")]
                if part
            )
        )
        mechanical = bool(symbol and symbol in body) or any(tok in body for tok in tokens)
        cited = str(cand.get("snippet") or cand.get("excerpt") or "")
        extracted = str(cand.get("snippetSource") or "").strip().lower() == "extracted"
        why = str(cand.get("why") or "").strip()
        matched = None if extracted else _matched_quote(cited, body)
        confirmed = matched is not None
        if confirmed:
            cand["snippet"] = matched
        causal = confirmed or bool(why and len(why) >= 16 and why in body)
        extra.append(
            Evidence(
                evidenceId=eid,
                category="code_observation",
                source="codegraph" if cand.get("snippetSource") == "verified_codegraph" and confirmed else "read",
                summary=(
                    f"mechanism fragment in {path.as_posix()}: {(matched or why)[:80]}"
                    if causal
                    else (
                        f"locator {symbol or ' '.join(tokens[:3])} in {cand['path']}"
                        if mechanical
                        else f"file exists but mechanism not in {cand['path']}"
                    )
                ),
                path=str(cand["path"]),
                repoId=str(cand.get("repoPath") or "."),
                validity="valid" if causal else "pending_review",
            )
        )
        seen.add(eid)
    return context.model_copy(update={"evidence": extra, "claims": (entry.get("rootCause") or {}).get("claims", [])})


_GREP_LINE_PREFIX = re.compile(r"^[ \t]*\d+:")


def _matched_quote(cited: str, body: str) -> str | None:
    """Return the live source fragment while preserving relative indentation."""
    lines = cited.replace("\r\n", "\n").strip("\n").split("\n")
    if not any(line.strip() for line in lines):
        return None
    source_lines = body.splitlines()
    variants = [lines]
    if all(not line.strip() or _GREP_LINE_PREFIX.match(line) for line in lines):
        variants.append([_GREP_LINE_PREFIX.sub("", line, count=1) for line in lines])
    for variant in variants:
        quote = dedent("\n".join(variant)).strip("\n")
        if not quote.strip():
            continue
        if len(variant) == 1:
            for line in source_lines:
                if quote in line:
                    return line if line.lstrip(" \t") == quote else quote
            continue
        first = variant[0].lstrip(" \t")
        for index in range(len(source_lines) - len(variant) + 1):
            if source_lines[index].lstrip(" \t") != first:
                continue
            fragment = "\n".join(source_lines[index:index + len(variant)])
            if dedent(fragment).strip("\n") == quote:
                return fragment
    # 模型抄 Read/grep 输出时常常只清掉首行的行号和缩进，后续行保留绝对缩进
    # （实测 BGJY2026103000059：引文 0/12，源码 10/12，上面的逐字比对必然失败）。
    # 逐行去空白再比一次：仍要求「连续 N 行且每行内容一字不差」，只不管缩进——
    # 引文要证明的是这段代码在文件里，缩进是排版不是语义。
    return _matched_quote_by_lines(variants, source_lines)


def _matched_quote_by_lines(variants: list[list[str]], source_lines: list[str]) -> str | None:
    """忽略每行前导空白的兜底比对，命中时返回源码原始片段。"""
    stripped_source = [line.strip() for line in source_lines]
    for variant in variants:
        wanted = [line.strip() for line in variant]
        if not any(wanted):
            continue
        width = len(wanted)
        for index in range(len(source_lines) - width + 1):
            if stripped_source[index:index + width] == wanted:
                return "\n".join(source_lines[index:index + width])
    return None


def _resolve_candidate_file(work_dir: Path, cand: dict[str, Any]) -> Path:
    rel = str(cand.get("path") or "").replace("\\", "/").lstrip("/")
    repo = str(cand.get("repoPath") or ".").replace("\\", "/").strip() or "."
    if repo in {".", ""}:
        return Path(work_dir) / rel
    return Path(work_dir) / repo / rel


def _mechanism_tokens(text: str) -> list[str]:
    return [tok for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]{4,}", text or "")]


def _decision_from_entry(entry: dict[str, Any], context: TaskContext) -> EditDecision:
    root = entry.get("rootCause") or {}
    proposed = entry.get("proposedFix") or {}
    loc = entry.get("localization") or {}
    ticket = entry.get("ticket") or {}
    summary = str(root.get("summary") or "").strip()
    rationale = str(proposed.get("summary") or "").strip()
    paths: list[str] = []
    for cand in loc.get("candidates") or []:
        if isinstance(cand, dict) and cand.get("path"):
            paths.append(str(cand["path"]))
    for item in proposed.get("targetFiles") or []:
        paths.append(str(item))
    association = "; ".join(dict.fromkeys(paths)) or "unspecified"
    behavior = (
        str(ticket.get("expected") or "").strip()
        or str(ticket.get("observed") or "").strip()
        or summary
        or "defect behavior"
    )
    return EditDecision(
        allowed=False,
        behaviorTarget=behavior,
        codeAssociation=association,
        mechanism=summary or "unspecified",
        editRationale=rationale,
        evidenceRefs=[e.evidenceId for e in context.evidence if e.validity == "valid"],
        openQuestions=list(root.get("openQuestions") or []),
        questions=root.get("questions"),
    )


def _run_fix_loop(
    *,
    work_dir: str,
    ticket: BatchTicket,
    entry: dict[str, Any],
    context: TaskContext,
    decision: EditDecision,
    fixer: FixRunner,
    fix_fn: Optional[FixRunner],
    fix_skills: tuple,
    project_mcp: ProjectMcp,
    repair_skill: InjectedSkill | None,
    out_dir: Optional[str],
    snapshot: Any,
    revision: Optional[InputRevision],
    session_id: Optional[str],
    turn_budget: TicketTurnBudget,
    parent_attempt_id: Optional[str] = None,
    previous_attempt: Optional[dict[str, Any]] = None,
    upstream: Mapping[str, dict[str, Any]] | None = None,
    batch: BatchWorktree | None = None,
) -> tuple[AttemptRecord, dict[str, Any]]:
    last_payload: dict[str, Any] = {}
    repair_usage: SdkUsage | None = None
    attempt_id = uuid4().hex[:12]
    state: dict[str, Any] = {"wt": None, "n": 0}
    previous = load_latest_attempt(Path(out_dir), ticket.defectId) if out_dir else None
    commands = frozenset(repair_skill_commands(repair_skill))
    observed_checks: list[tuple[str | None, VerificationRun]] = []
    last_collected: PatchSet | None = None
    last_edit_has_patch = False

    def execute_skill_command(argv: tuple[str, ...]) -> VerificationRun:
        workspace = Path(state["wt"])
        before = _check_workspace_digest(workspace)
        run = _run_skill_check(argv, commands, workspace, out_dir, ticket.defectId, attempt_id)
        after = _check_workspace_digest(workspace)
        observed_checks.append((before if before == after else None, run))
        return run

    def edit(ctx: TaskContext, _decision: EditDecision) -> dict[str, Any]:
        nonlocal last_collected, last_edit_has_patch, repair_usage
        if state["wt"] is None:
            if batch:
                state["wt"] = batch.root
            else:
                dest = Path(out_dir or work_dir) / ".bugfix" / "worktrees" / ticket.defectId
                state["wt"] = prepare_workspace(snapshot, dest)
        wt = Path(state["wt"])
        state["n"] += 1
        analysis = dict(entry)
        analysis["currentTarget"] = context.currentTarget
        analysis["inputRevision"] = context.revision.model_dump() if context.revision else None
        if upstream:
            locations = {item.get("evidenceId") for item in (entry.get("localization") or {}).get("candidates", [])}
            extra = [
                upstream[ev.evidenceId] for ev in ctx.evidence
                if ev.validity == "valid" and ev.evidenceId in upstream and ev.evidenceId not in locations
            ]
            if extra:
                analysis["verifiedReferences"] = extra
        if previous_attempt:
            analysis["previousAttempt"] = previous_attempt
        if ctx.hypotheses:
            analysis["retryFeedback"] = [h.claim for h in ctx.hypotheses]
        request = FixRequest(
            work_dir=work_dir,
            ticket=ticket,
            max_turns=turn_budget.configured_limit,
            turn_budget=turn_budget,
            analysis=analysis,
            worktree_path=str(wt),
            artifact_dir=out_dir,
            injected_skills=fix_skills,
            project_mcp=project_mcp,
            repair_skill=repair_skill,
            execute_skill_command=execute_skill_command if commands else None,
        )
        try:
            result = fixer(request)
        except Exception as err:
            if batch is None:
                raise
            result = FixResult(ok=False, source="sdk_fallback", detail=str(err), payload={})
        last_payload.clear()
        last_payload.update(result.payload or {})
        last_payload["_source"] = result.source
        last_payload["_detail"] = result.detail
        last_payload["_ok"] = result.ok
        if result.usage is not None:
            repair_usage = result.usage if repair_usage is None else repair_usage.plus(result.usage)
        archive_root = Path(out_dir) if out_dir else wt / ".bugfix"
        collected = collect_patch(
            snapshot,
            wt,
            archive_dir=archive_root,
            namespace=f"{ticket.defectId}/{attempt_id}/{state['n']}",
            baseline=Path(snapshot.freezeRoot) if batch else None,
            paths=set(batch.changes()) if batch else None,
        )
        collected = _bind_previous_patch(
            collected,
            previous,
            snapshot,
            Path(work_dir),
            revision,
            out_dir=out_dir,
        )
        last_edit_has_patch = bool(collected.patches)
        if last_edit_has_patch:
            last_collected = collected
        diffs: list[str] = []
        for item in collected.patches:
            path = Path(item.archivePath)
            if path.is_file():
                diffs.append(path.read_text(encoding="utf-8", errors="replace"))
        return {"diff": "\n".join(diffs), "patchSet": collected}

    def review(_diff: str, _ctx: TaskContext, _decision: EditDecision) -> dict[str, str]:
        if batch and not last_payload.get("_ok"):
            return {"status": "failed", "text": str(last_payload.get("_detail") or "SDK fix failed")}
        text = str(
            last_payload.get("semanticReview")
            or last_payload.get("reviewConclusion")
            or ""
        ).strip()
        raw_status = last_payload.get("semanticReviewStatus")
        status = str(raw_status or "").strip().lower()
        executed = last_payload.get("semanticReviewExecuted")
        if executed is False:
            status = "not_executed"
            if "semanticReviewExecuted=false" not in text:
                text = (
                    f"semanticReviewExecuted=false: {text}" if text else "semanticReviewExecuted=false"
                )
        elif status not in {"passed", "failed", "not_executed"}:
            reason = (
                "semantic review not executed (missing semanticReviewStatus)"
                if not status
                else f"semantic review not executed (unknown semanticReviewStatus={status})"
            )
            status = "not_executed"
            if reason not in text:
                text = f"{reason}: {text}" if text else reason
        return {"status": status, "text": text}

    attempt = run_ticket(
        context,
        {
            "analyze": lambda _ctx: decision,
            "edit": edit,
            "can_edit": lambda: turn_budget.configured_limit is None or turn_budget.can_start,
            "review": review,
        },
        attempt_id=attempt_id,
    )
    if batch and attempt.patchSet is None and last_collected and last_collected.patches:
        attempt = attempt.model_copy(update={
            "patchSet": last_collected.model_copy(update={"delivery": "diagnostic"}),
            "patchDelivery": "diagnostic",
        })
    if turn_budget.configured_limit is not None and not turn_budget.can_start and attempt.patchDelivery != "candidate":
        entry["deliveryError"] = "Ticket SDK turn budget exhausted before delivering a candidate"
    checks = [run for _, run in observed_checks]
    if checks and last_edit_has_patch and (patch_digest := _patchset_digest(attempt.patchSet)):
        final = _check_workspace_digest(Path(state["wt"]))
        checks = [
            run.model_copy(update={"candidateDigest": patch_digest})
            if final is not None and observed == final else run
            for observed, run in observed_checks
        ]
    attempt = attempt.model_copy(
        update={
            "revisionId": revision.revisionId if revision else attempt.revisionId,
            "sessionId": session_id,
            "parentAttemptId": parent_attempt_id or attempt.parentAttemptId,
            "evidence": list(context.evidence),
            "editDecision": attempt.editDecision or decision,
            "checks": checks,
        }
    )
    loc = dict(entry.get("localization") or {})
    loc["notes"] = "; ".join(
        x
        for x in [
            loc.get("notes"),
            f"fix={last_payload.get('_source')}",
            last_payload.get("_detail"),
            None if attempt.editDecision is None else attempt.editDecision.reason,
            None if attempt.editDecision is None else attempt.editDecision.executionPremise,
            assertion_removal_warning("\n".join(
                Path(item.archivePath).read_text(encoding="utf-8", errors="replace")
                for item in (attempt.patchSet.patches if attempt.patchSet else [])
                if item.archivePath and Path(item.archivePath).is_file()
            )),
        ]
        if x
    )
    entry["localization"] = loc
    if repair_usage is not None:
        entry["repairUsage"] = repair_usage.model_dump()
    if attempt.resolution == "patch_produced" and attempt.patchSet and attempt.patchSet.patches:
        entry["outcome"] = "patch_ready"
        files = [p.path for p in attempt.patchSet.patches]
        bundle = attempt.patchSet.bundlePath or attempt.patchSet.patches[0].archivePath
        entry["patch"] = {
            "path": bundle,
            "bundleDigest": attempt.patchSet.bundleDigest,
            "summary": "; ".join(
                x
                for x in [
                    attempt.patchSet.summary,
                    "apply order: " + ", ".join(files),
                ]
                if x
            ),
        }
        message = last_payload.get("commitMessage")
        if isinstance(message, str) and message.strip():
            entry["patch"]["commitMessage"] = message.strip()
        entry["blockers"] = None
        proposed = dict(entry.get("proposedFix") or {})
        if not proposed.get("summary"):
            proposed["summary"] = entry["patch"].get("summary") or "candidate patch"
        proposed["targetFiles"] = files
        proposed.setdefault("steps", [])
        entry["proposedFix"] = proposed
    else:
        if entry.get("outcome") == "patch_ready":
            entry["outcome"] = "plan_only"
            entry["patch"] = None
            entry["blockers"] = None
            if not (entry.get("proposedFix") or {}).get("summary"):
                entry["proposedFix"] = {
                    "summary": "See rootCause; no candidate patch this turn",
                    "steps": [],
                    "targetFiles": [],
                }
    return attempt, entry


def _deliver_batch_ticket(
    batch: BatchWorktree, bases: dict[str, str], ticket: BatchTicket,
    attempt: AttemptRecord, entry: dict[str, Any],
) -> tuple[AttemptRecord, dict[str, Any]]:
    entry["baselineShas"] = bases
    attempt = attempt.model_copy(update={"baselineShas": bases})
    patch = attempt.patchSet
    if patch is None or not patch.patches:
        return attempt, entry

    if attempt.patchDelivery == "candidate" and entry.get("outcome") == "patch_ready":
        if entry["verifyStatus"] != "failed":
            # 模型只提供技术描述；标题格式与末尾票号由程序统一写入，
            # 不接受模型自己拼的票号（实测出现过写错的）。
            message = normalize_commit_message(
                entry["patch"].get("commitMessage"), ticket.defectId
            )
            try:
                repairs = batch.commit(bases, patch, message)
            except (OSError, RuntimeError) as err:
                entry["deliveryError"] = str(err)
            else:
                entry["repairShas"] = repairs
                entry["patch"]["commitMessage"] = message
                return attempt.model_copy(update={"repairShas": repairs}), entry
        else:
            entry["deliveryError"] = "Verification of the final candidate failed or was blocked"
    entry.setdefault("deliveryError", "Candidate did not pass the delivery gates")
    entry["diagnosticPatch"] = {
        "path": patch.bundlePath or patch.patches[0].archivePath,
        "bundleDigest": patch.bundleDigest,
        "summary": entry["deliveryError"],
    }
    if entry.get("outcome") == "patch_ready":
        entry.update(outcome="plan_only", patch=None)
    return attempt.model_copy(update={
        "resolution": "analysis_only", "patchDelivery": "diagnostic",
        "patchSet": patch.model_copy(update={"delivery": "diagnostic"}),
    }), entry


def _check_workspace_digest(workspace: Path) -> str | None:
    try:
        return workspace_digest(workspace)
    except OSError:
        # A changing or unreadable workspace cannot establish patch verification.
        return None


def _run_skill_check(
    argv: tuple[str, ...], commands: frozenset[tuple[str, ...]], workspace: Path,
    out_dir: str | None, defect_id: str, attempt_id: str | None,
) -> VerificationRun:
    if argv not in commands:
        raise PermissionError("Command is not declared in the user repair_skill")
    log_dir = Path(out_dir) / "defects" / defect_id / "attempts" / attempt_id / "checks" if out_dir and attempt_id else None
    return run_check({"command": argv}, workspace, log_dir=log_dir)


def _bind_previous_patch(
    collected: PatchSet,
    previous: Optional[AttemptRecord],
    snapshot: Any,
    work_dir: Path,
    revision: Optional[InputRevision],
    out_dir: Optional[str] = None,
) -> PatchSet:
    """未应用且内容确认无关时才标替代；部分应用/未知只记录当前快照基线。"""
    digest = collected.baselineDigest or getattr(snapshot, "contentDigest", None)
    if digest and not collected.baselineDigest:
        collected = collected.model_copy(update={"baselineDigest": digest})
    if previous is None or previous.patchSet is None:
        return collected
    old_id = previous.patchSet.patchSetId
    state = classify_patch_state(previous.patchSet, snapshot, work_dir)
    application = str(state.get("application") or "unknown")
    feedback_app = _feedback_application(out_dir, previous.defectId, revision)
    if application == "applied":
        note = "; ".join(
            x
            for x in [
                collected.summary,
                f"incremental on applied {old_id}",
                f"snapshot {digest}" if digest else "",
            ]
            if x
        )
        return collected.model_copy(update={"summary": note, "replaces": None})
    if feedback_app == "not_applied" and application == "unknown":
        note = "; ".join(x for x in [collected.summary, f"replacement of unused {old_id}"] if x)
        return collected.model_copy(update={"replaces": old_id, "summary": note})
    note = "; ".join(
        x
        for x in [
            collected.summary,
            f"relative to current snapshot {digest}" if digest else "relative to current tree",
            f"prior {old_id} is {application}; not a full replacement",
        ]
        if x
    )
    return collected.model_copy(update={"replaces": None, "summary": note})


def _feedback_application(
    out_dir: Optional[str],
    defect_id: str,
    revision: Optional[InputRevision],
) -> str | None:
    if not out_dir:
        return None
    folder = Path(out_dir) / "defects" / defect_id / "feedback"
    if not folder.is_dir():
        return None
    wanted = revision.revisionId if revision is not None else None
    chosen: dict[str, Any] | None = None
    for path in sorted(folder.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rid = str((payload.get("revision") or {}).get("revisionId") or "")
        if wanted and rid == wanted:
            chosen = payload
            break
        chosen = payload
    if not chosen:
        return None
    raw = (chosen.get("feedback") or {}).get("application")
    return str(raw) if raw else None


def _attach_checks_to_entry(entry: dict[str, Any], attempt: AttemptRecord) -> dict[str, Any]:
    verify = dict(entry.get("suggestedVerify") or {})
    commands = []
    for run in attempt.checks:
        commands.append(
            {
                "command": list(run.command),
                "result": run.result,
                "coverage": run.coverage,
                "logRef": run.logRef,
                "cwd": run.cwd,
                "exitCode": run.exitCode,
                "candidateDigest": run.candidateDigest,
            }
        )
    verify["commands"] = commands
    verify["executed"] = any(run.exitCode is not None or run.coverage == "timeout" for run in attempt.checks)
    verify.setdefault("steps", [])
    entry["suggestedVerify"] = verify
    final_digest = _patchset_digest(attempt.patchSet)
    current = [
        c
        for c in commands
        if final_digest and c.get("candidateDigest") == final_digest
    ]
    applicable = [
        c for c in current if c.get("result") in {"passed", "failed", "blocked"}
    ]
    if not applicable:
        entry["verifyStatus"] = "skipped"
    elif any(c.get("result") in {"failed", "blocked"} for c in applicable):
        entry["verifyStatus"] = "failed"
    elif all(c.get("result") == "passed" for c in applicable):
        entry["verifyStatus"] = "passed"
    else:
        entry["verifyStatus"] = "skipped"
    return entry


def _patchset_digest(patch: Any) -> str | None:
    items = list(getattr(patch, "patches", None) or [])
    if not items:
        return None
    h = hashlib.sha256()
    for item in sorted(items, key=lambda p: getattr(p, "path", "") or ""):
        h.update(str(getattr(item, "path", "")).encode("utf-8"))
        h.update(str(getattr(item, "digest", "")).encode("utf-8"))
        h.update(str(getattr(item, "kind", "")).encode("utf-8"))
    return h.hexdigest()[:16]


def _persist_candidate_snippets(work_dir: Path, entry: dict[str, Any]) -> dict[str, Any]:
    loc = dict(entry.get("localization") or {})
    filled: list[dict[str, Any]] = []
    for cand in loc.get("candidates") or []:
        if not isinstance(cand, dict):
            continue
        item = dict(cand)
        cited = str(item.get("snippet") or item.get("excerpt") or "").strip()
        path = _resolve_candidate_file(work_dir, item)
        if not cited and path.is_file():
            body = path.read_text(encoding="utf-8", errors="replace")
            symbol = str(item.get("symbol") or "").strip()
            frag = extract_source_fragment(body, symbol)
            if frag:
                item["snippet"] = frag
                item["snippetSource"] = "extracted"
        elif cited:
            item["snippet"] = cited
        filled.append(item)
    loc["candidates"] = filled
    entry["localization"] = loc
    return entry


def _exception_entry(ticket: BatchTicket, err: BaseException) -> dict[str, Any]:
    detail = f"{type(err).__name__}: {err}"
    return {
        "defectId": ticket.defectId,
        "ticket": slice_ticket(ticket),
        "outcome": "other_blocked",
        "proposedFix": None,
        "patch": None,
        "blockers": {"kind": "other_blocked", "detail": detail},
        "rootCause": {
            "summary": "Agent-3 ticket failed in isolation",
            "ruledOut": [],
            "openQuestions": [detail],
        },
        "localization": {"candidates": [], "notes": detail},
        "suggestedVerify": {"steps": [], "executed": False},
        "confidence": "low",
        "verifyStatus": "skipped",
    }


def _sideline_entry(ticket: Any) -> dict[str, Any]:
    """匹配池外的票仍进报告，不假装已调查。"""
    outcome, kind = _SIDELINE_OUTCOME.get(ticket.pool, ("other_blocked", ticket.pool))
    detail = ticket.reasonDetail or f"pool={ticket.pool}"
    return {
        "defectId": ticket.defectId,
        "ticket": slice_ticket(ticket),
        "outcome": outcome,
        "proposedFix": None,
        "patch": None,
        "blockers": {"kind": kind, "detail": detail},
        "rootCause": {
            "summary": f"Ticket not in match pool ({ticket.pool})",
            "ruledOut": [],
            "openQuestions": [],
        },
        "localization": {"candidates": [], "notes": f"pool={ticket.pool}"},
        "suggestedVerify": {"steps": [], "executed": False},
        "confidence": "low",
        "verifyStatus": "skipped",
    }


def _attempt_from_entry(
    entry: dict[str, Any],
    *,
    revision: Optional[InputRevision] = None,
    session_id: Optional[str] = None,
    decision: Optional[EditDecision] = None,
    evidence: Optional[list[Evidence]] = None,
    patch_set: Optional[PatchSet] = None,
    checks: Optional[list[VerificationRun]] = None,
    parent_attempt_id: Optional[str] = None,
    attempt_id: str | None = None,
) -> AttemptRecord:
    outcome = str(entry.get("outcome") or "other_blocked")
    kind = str((entry.get("blockers") or {}).get("kind") or "")
    resolution = "excluded" if kind in {"excluded", "duplicate"} else _OUTCOME_RESOLUTION.get(
        outcome, "incomplete"
    )
    return AttemptRecord(
        schemaVersion=REPAIR_SCHEMA_VERSION,
        attemptId=attempt_id or uuid4().hex[:12],
        defectId=str(entry.get("defectId") or "unknown"),
        parentAttemptId=parent_attempt_id,
        revisionId=revision.revisionId if revision else None,
        sessionId=session_id,
        execution="completed",
        resolution=resolution,  # type: ignore[arg-type]
        patchDelivery="candidate" if outcome == "patch_ready" else "none",
        editDecision=decision,
        patchSet=patch_set,
        checks=list(checks or []),
        evidence=list(evidence or []),
    )


def _persist_ticket_entry(
    out_dir: Optional[str],
    entry: dict[str, Any],
    attempt: AttemptRecord,
    *,
    already_locked: bool = False,
    revision: Optional[InputRevision] = None,
    workspace=None,
    resolutions: Optional[list] = None,
    previous_ledger: Optional[list] = None,
    round_ledger: Optional[list] = None,
    keep_parent_on_failure: bool = False,
    preserve_filled_form: bool = False,
) -> dict[str, Any]:
    decision=attempt.editDecision
    entry = {**entry, "attemptId": attempt.attemptId,
        "actionability":{"allowed":bool(decision and decision.allowed), "reason":decision.reason if decision else "analysis not executed"}}
    if entry.get("outcome") == "other_blocked":
        entry["analysisStatus"]="incomplete"
    coerced = _coerce_ticket_entry(entry)
    if not out_dir:
        return coerced
    from bugfix_platform.agents.analyst.analysis_store import (
        SnapshotConflict,
        build_snapshot_from_entry,
        save_analysis_snapshot,
    )
    try:
        snapshot = build_snapshot_from_entry(
            coerced,
            revision=revision,
            workspace=workspace,
            parent_attempt_id=attempt.parentAttemptId,
            resolutions=resolutions,
            previous_ledger=previous_ledger,
            round_ledger=round_ledger,
        )
        failure = resume_failure_reason(
            coerced["outcome"], coerced.get("deliveryError"), (coerced.get("blockers") or {}).get("detail"),
        )
        save_analysis_snapshot(
            Path(out_dir),
            attempt,
            snapshot,
            already_locked=already_locked,
            promote=not (keep_parent_on_failure and failure is not None),
            preserve_filled_form=preserve_filled_form,
        )
        return coerced
    except (AttemptStoreBusy, OSError, SnapshotConflict) as err:
        failed = dict(entry)
        failed["outcome"] = "other_blocked"
        failed["proposedFix"] = None
        failed["patch"] = None
        failed["blockers"] = {
            "kind": "other_blocked",
            "detail": f"persist failed: {err}",
        }
        return _coerce_ticket_entry(failed)


def _write_markdown_report(out_dir: str, report: dict[str, Any]) -> None:
    path = Path(out_dir) / "analysis-report.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        render_report({"batchId": report["productLine"], **report}),
        encoding="utf-8",
    )


def _coerce_ticket_entry(entry: dict[str, Any]) -> dict[str, Any]:
    try:
        return TicketReport.model_validate(entry).model_dump()
    except Exception as err:  # noqa: BLE001
        return {
            "defectId": entry.get("defectId") or "unknown",
            "ticket": entry.get("ticket") or {},
            "localization": entry.get("localization")
            or {"candidates": [], "notes": "ticket validation failed"},
            "rootCause": {
                "summary": "Agent-3 ticket payload failed schema validation",
                "ruledOut": [],
                "openQuestions": [str(err)],
            },
            "outcome": "other_blocked",
            "proposedFix": None,
            "patch": None,
            "blockers": {
                "kind": "other_blocked",
                "detail": f"invalid ticket report: {err}",
            },
            "suggestedVerify": {"steps": [], "executed": False},
            "confidence": "low",
            "verifyStatus": "skipped",
        }
