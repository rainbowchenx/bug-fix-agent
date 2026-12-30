from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from textwrap import dedent
from typing import Any, Mapping, Optional, Sequence
from uuid import uuid4

from bugfix_platform.workspace import checked_relative, repo_file_matches
from bugfix_platform.agents.analyst.attempt_store import AttemptStoreBusy
from bugfix_platform.agents.analyst.batch_worktree import BatchJoinError, BatchStateError, BatchWorktree
from bugfix_platform.agents.analyst.commit_message import normalize_commit_message
from bugfix_platform.agents.analyst.context import build_task_context
from bugfix_platform.agents.analyst.disposition import NO_EDIT, disposition_gap
from bugfix_platform.component_libraries import LibraryEvidence, enforce_library_boundary
from bugfix_platform.agents.analyst.evidence import placeholder_warning, validate_edit_decision
from bugfix_platform.agents.analyst.feedback import classify_patch_state
from bugfix_platform.agents.analyst.loop import assertion_removal_warning, retry_diagnostics, run_ticket, semantic_review
from bugfix_platform.agents.analyst.report import resume_failure_reason
from bugfix_platform.agents.analyst.route import route_ticket, slice_ticket
from bugfix_platform.agents.analyst.sessions import load_latest_attempt
from bugfix_platform.agents.analyst.behavior import probe_paths, run_behavior_check, select_check
from bugfix_platform.agents.analyst.verify import platform_checks, preview_checks
from bugfix_platform.project_guidance import guidance_usage
from bugfix_platform.workspace_fingerprint import io_path
from bugfix_platform.agents.analyst.workspace import (
    collect_patch,
    prepare_workspace,
    workspace_digest,
    workspace_snapshot,
)
from bugfix_contracts import CodeKnowledge, is_match_pool
from bugfix_contracts.code_knowledge import DefectCodeMatch
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.analysis_report import SdkUsage, TicketReport, TicketSlice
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
    AnalyzeRequest, AnalyzeRunner, extract_source_fragment, recover_analysis_fields,
    analysis_budget,
)
from bugfix_platform.sdk.analyze_evidence import (
    bind_upstream_locations, select_investigation, upstream_reference_ids,
)
from bugfix_platform.sdk.cartography import profile_reading_playbook
from bugfix_platform.sdk.codegraph import CodeGraphStatus, ensure_codegraph
from bugfix_platform.sdk.acceptance import required_targets, target_verdict
from bugfix_platform.sdk.fix import FixRequest, FixResult, FixRunner, target_review_gap
from bugfix_platform.sdk.project_mcp import ProjectMcp
from bugfix_platform.sdk.skill_inject import InjectedSkill, RepairSkill
from bugfix_platform.sdk.skill_session import SkillShellChecks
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
    codegraphs: dict[tuple[Path, tuple[Path, ...]], CodeGraphStatus]
    project_mcp: ProjectMcp
    repair_skill: RepairSkill | None
    want_fix: bool
    fixer: FixRunner | None
    fix_skills: Sequence[InjectedSkill]
    remaining: int | None
    analyze_sources: list[str]
    skill_reads: set[str]
    batch: BatchWorktree | None = None
    source_dir: str | None = None
    preserve_filled_form: bool = False
    agent3_max_turns: int | None = None
    branch_name: str | None = None
    probe_cache: dict = field(default_factory=dict)
    persistence_seconds: float = 0.0
    batch_error: BatchStateError | None = None


def _ticket_gaps(ticket: BatchTicket, match: DefectCodeMatch | None, revision: InputRevision | None) -> list[str]:
    """Only bypass investigation for empty input or an explicit, saved Agent-2 gap."""
    if revision and (revision.questionAnswers or revision.feedbackText.strip() or revision.observed
                     or revision.expected or revision.steps or revision.attachments):
        return []
    fields = (ticket.title, ticket.observed, ticket.expected, ticket.steps, ticket.preAnalysisSupplement,
              ticket.sourceDocument.description if ticket.sourceDocument else None)
    placeholders = {"", "-", "--", "无", "暂无", "待补充", "问题待补充", "n/a", "null"}
    if not ticket.attachmentRefs and all((value or "").strip().casefold() in placeholders for value in fields):
        return ["缺少可识别的故障现象和预期行为，无法确定修复目标。"]
    if (match and match.investigationDisposition == "waiting_feedback"
            and match.investigationStatus == "complete" and match.storageStatus == "saved"):
        return [question for question in match.openQuestions if question.strip()]
    return []


def _missing_inputs(source: Path, root: Path, match: DefectCodeMatch | None) -> tuple[Path, ...]:
    """Request only missing files from this ticket's Agent-2 handoff."""
    if not match:
        return ()
    paths = [Path(item.repoPath) / item.path for item in match.candidates]
    paths.extend(
        Path(fact.reference.repoId) / fact.reference.path for fact in match.facts
        if fact.validity == "reference_verified" and fact.reference
    )
    source = source.resolve()
    return tuple(
        path for path in dict.fromkeys(paths)
        if not path.anchor and ".." not in path.parts
        and not (root / path).is_file()
        and (source / path).resolve().is_relative_to(source) and (source / path).is_file()
    )


def _withdrawn(revision: InputRevision | None, out_dir: str | None) -> bool:
    """Only an explicit standalone instruction in the current feedback can close a ticket."""
    if not revision or not out_dir or revision.source != "feedback":
        return False
    from bugfix_platform.agents.analyst.feedback import load_latest_feedback

    feedback = load_latest_feedback(Path(out_dir), revision.defectId, revision_id=revision.revisionId)
    if not feedback or feedback.questionAnswers or feedback.attachments or any(
        (feedback.observed, feedback.expected, feedback.steps, feedback.clearFields)
    ):
        return False
    return bool(re.fullmatch(
        r"(?:请)?(?:该|此|这张|这个|本)?(?:缺陷单|缺陷|问题|工单|票)?"
        r"(?:(?:无需|不需要|不用|不必)(?:再)?(?:处理|修复|关注|跟进)|忽略|跳过|撤销|取消处理)"
        r"(?:该|此|这张|这个|本)?(?:缺陷单|缺陷|问题|工单|票)?[。！!]*",
        feedback.text.strip(),
    ))


def run_ticket_attempt(raw: BatchTicket, inputs: TicketAttemptInputs) -> dict[str, Any]:
    revision = inputs.revisions.get(raw.defectId)
    ticket = _promote_after_revision(_ticket_with_revision(raw, revision), revision)
    withdrawn = _withdrawn(revision, inputs.out_dir)
    if withdrawn or not is_match_pool(ticket.pool):
        entry = _sideline_entry(ticket)
        if withdrawn:
            reason = "用户明确要求停止处理本票，未执行新的分析或改码，已有提交保持不变。"
            entry.update(outcome="no_change_needed", blockers={"kind": "excluded", "detail": reason},
                         rootCause={"summary": reason, "ruledOut": [], "openQuestions": []},
                         localization={"candidates": [], "notes": reason})
        bases = inputs.batch.heads() if inputs.batch else None
        parent_id = inputs.parents.get(ticket.defectId)
        entry["baselineShas"] = bases
        started = time.monotonic()
        saved = _persist_ticket_entry(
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
        inputs.persistence_seconds += time.monotonic() - started
        return saved
    started = time.monotonic()
    source = Path(inputs.source_dir or inputs.work_dir)
    match = inputs.matches.get(ticket.defectId)
    batch = inputs.batch
    checkout = TicketCheckout()
    work_dir = batch.root if batch else source
    gaps = _ticket_gaps(ticket, match, revision)
    if batch and batch.fix_branch is None and not gaps:
        # Extend the existing branch before snapshotting, indexing or verifying evidence.
        # The first checkout is still created only after the edit gate.
        missing = _missing_inputs(source, batch.root, match)
        if not inputs.want_fix and (inputs.repair_skill or missing):
            work_dir = source
        elif missing:
            try:
                joined = BatchWorktree.open(
                    source, Path(inputs.out_dir) if inputs.out_dir else None, inputs.knowledge.repoRoots,
                    create=True, resume=False, targets=missing, existing=batch,
                )
                if joined is None:
                    raise BatchStateError("Cannot locate the existing batch repositories")
                inputs.batch = joined
                work_dir = joined.root
            except BatchStateError:
                raise
            except (OSError, ValueError, RuntimeError) as err:
                # Preserve source-only analysis but never apply it to another baseline.
                checkout.join_error = f"Cannot prepare batch for analysis: {err}"
                work_dir = source
    result: dict[str, Any] | None = None
    try:
        source_files: dict[str, bytes] = {}
        with workspace_snapshot(work_dir, freeze=False, files=source_files) as snapshot:
            result = _run_matched_ticket(ticket, inputs, revision, snapshot, checkout, started, gaps, source_files)
        return result
    finally:
        delivered = result and result.get("repairShas") and result.get("outcome") == "patch_ready"
        if checkout.batch and checkout.bases and not delivered:
            try:
                checkout.batch.reset(checkout.bases)
            except Exception as err:
                raise BatchStateError(f"Could not roll back {ticket.defectId}: {err}") from err


@dataclass
class TicketCheckout:
    join_error: str | None = None
    batch: BatchWorktree | None = None
    bases: dict[str, str] | None = None


def _with_local_attachments(ticket: BatchTicket, source: Path, work_dir: Path) -> BatchTicket:
    """截图在源仓的 ``.bugfix-runs/`` 下，批次 worktree 里没有，换成源仓里的绝对路径。"""
    if not ticket.attachmentRefs or source.resolve() == work_dir.resolve():
        return ticket
    refs = [str(source / ref) if "://" not in ref and (source / ref).is_file() else ref
            for ref in ticket.attachmentRefs]
    return ticket.model_copy(update={"attachmentRefs": refs})


def _repair_targets(
    entry: dict[str, Any], analyzed_root: Path, source: Path, repos: tuple[Path, ...],
    evidence_paths: tuple[Path, ...] = (),
    libraries: LibraryEvidence | None = None,
) -> tuple[Path, ...]:
    """Resolve workspace targets before mounting repos. Never break ties by candidate order."""
    candidates: dict[Path, set[Path]] = {}
    for candidate in (entry.get("localization") or {}).get("candidates") or []:
        if candidate.get("path"):
            path = checked_relative(candidate["path"])
            name = candidate.get("repoPath") or "."
            repo = Path(".") if name == "." else checked_relative(str(name))
            candidates.setdefault(path, set()).add(repo / path)

    roots = (analyzed_root.resolve(), source.resolve())
    proposed = (entry.get("proposedFix") or {}).get("targetFiles") or ()
    paths = [checked_relative(item) for item in proposed] or list(candidates)
    targets = {}
    for path in paths:
        if not any(repo.parts and path.is_relative_to(repo) for repo in repos):
            matches = {repo / path for repo in repos if repo / path in evidence_paths}
            if not matches:
                matches = {p for p in candidates.get(path, ()) if any(p.is_relative_to(repo) for repo in repos)}
            if not matches and Path(".") not in repos:
                for root in set(roots):
                    matches.update(repo_file_matches(root, repos, path))
            if len(matches) > 1:
                raise ValueError(f"Ambiguous repair target {path}: {', '.join(sorted(p.as_posix() for p in matches))}")
            if matches:
                path = next(iter(matches))
        owner = next((repo for repo in repos if path.is_relative_to(repo)), None)
        if owner is None:
            raise ValueError(f"No selected repository owns {path}; specify a workspace-relative target")
        for root in roots:
            base = (root / owner).resolve()
            if not base.is_relative_to(root) or not (root / path).resolve().is_relative_to(base):
                raise ValueError(f"Repair target is outside the selected repository: {path}")
        if libraries and libraries.protected(path):
            if proposed:
                raise ValueError("组件库产物只读，禁止修改")
            continue  # A cited implementation is not an implied edit target.
        targets[path] = None
    if paths and not targets:
        raise ValueError("仅定位到只读组件库产物，缺少可修改的业务文件")
    return tuple(targets)


def _changed_checkout_input(analyzed: Path, checkout: Path, targets: tuple[Path, ...]) -> Path | None:
    if analyzed == checkout:
        return None
    analyzed, checkout = io_path(analyzed), io_path(checkout)
    for path in targets:
        before, after = analyzed / path, checkout / path
        if before.is_file() != after.is_file():
            return path
        if before.is_file() and _without_crlf(before.read_bytes()) != _without_crlf(after.read_bytes()):
            return path
    return None


def _without_crlf(data: bytes) -> bytes:
    # core.autocrlf 让 worktree 检出成 CRLF 而源仓工作副本仍是 LF，git 视为同一内容。
    return data.replace(b"\r\n", b"\n")


def _skill_checks(
    cwd: str | Path, out_dir: str | None, defect_id: str, attempt_id: str,
) -> SkillShellChecks:
    logs = Path(out_dir) / "defects" / defect_id / "attempts" / attempt_id / "checks" if out_dir else None
    return SkillShellChecks(cwd, logs)


def _drift_reason(before: dict[str, bytes], after: dict[str, bytes]) -> str:
    changes = []
    for name in sorted(before.keys() | after.keys()):
        if before.get(name) != after.get(name):
            kind = "新增" if name not in before else "删除" if name not in after else "修改"
            changes.append(f"{kind} {name}")
    detail = "、".join(changes[:10])
    if len(changes) > 10:
        detail += f"（共 {len(changes)} 个文件）"
    return "source changed after analyze" + (f"：{detail}" if detail else "")


def _run_matched_ticket(
    ticket: BatchTicket,
    inputs: TicketAttemptInputs,
    revision: InputRevision | None,
    snapshot: WorkspaceSnapshot,
    checkout: TicketCheckout,
    started: float,
    gaps: list[str],
    source_files: dict[str, bytes],
) -> dict[str, Any]:
    sess_map, parent_map = inputs.sessions, inputs.parents
    out_dir, locked, work_dir = inputs.out_dir, inputs.locked, snapshot.repoId
    source_root = Path(inputs.source_dir or inputs.work_dir)
    match_by_id, code_knowledge = inputs.matches, inputs.knowledge
    repo_paths = tuple(Path(repo.path) for repo in code_knowledge.repoRoots) or (Path("."),)
    libraries = LibraryEvidence(source_root, Path(work_dir), repo_paths)
    runner, injected = inputs.runner, inputs.injected
    want_fix, fixer, fix_skills = inputs.want_fix, inputs.fixer, inputs.fix_skills
    mounted = inputs.batch.repos if inputs.batch and inputs.batch.root == Path(work_dir) else ()
    graph_key = (Path(work_dir), mounted)
    if graph_key not in inputs.codegraphs:
        inputs.codegraphs[graph_key] = ensure_codegraph(work_dir, code_knowledge.repoRoots)
    cg_status = inputs.codegraphs[graph_key]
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
    turn_budget = analysis_budget(inputs.agent3_max_turns)
    tool_history = None
    resume_session = sess_map.get(ticket.defectId)
    previous_payload = None
    parent_attempt = parent_map.get(ticket.defectId)
    parent_explicit = parent_attempt is not None
    analysis_attempt_id = uuid4().hex[:12] if not want_fix else None
    shell_checks = (
        _skill_checks(work_dir, out_dir, ticket.defectId, analysis_attempt_id)
        if inputs.repair_skill and analysis_attempt_id else None
    )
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
            if inputs.batch and previous_payload and previous_payload.get("sourceDrift"):
                # Keep the feedback and revalidated source references, not stale SDK reads.
                from bugfix_platform.agents.analyst.sessions import SessionDecision, write_session_decision

                resume_session = None
                upstream_searches = ()
                write_session_decision(Path(out_dir), ticket.defectId,
                                       SessionDecision("new", reason="batch workspace changed"))
            else:
                tool_history = parent.analysisToolHistory
        except (OSError, ValueError):
            pass  # Older or unavailable history leaves exploration available.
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
                revision=ref["revision"],
                persistentRef=None if ref.get("relocated") else f"code-knowledge.json#{evidence_id}",
                validity="historical" if drifted_flag else (
                    "pending_review" if entry_obj.get("outcome") in NO_EDIT
                    and not _substantive_quote(ref["snippet"]) else "valid"
                ),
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

    turn_budget.phase_seconds["preparation"] = round(time.monotonic() - started, 3)
    budget_stopped = False
    if gaps:
        questions = gaps
        entry.update({
            "outcome": "needs_ticket_info", "proposedFix": None, "patch": None,
            "rootCause": {
                "summary": "Investigation requires additional ticket information",
                "ruledOut": packet.get("ruledOut", []), "openQuestions": questions,
                "questions": [{"id": f"agent2-fact-{i}", "kind": "blocking", "reason": question,
                               "requestedEvidence": question} for i, question in enumerate(questions, 1)],
            },
            "blockers": {"kind": "needs_ticket_info", "detail": " ".join(questions), "missingInfo": questions},
        })
    elif inputs.remaining is None or inputs.remaining > 0:
        analyze_max_turns = turn_budget.remaining
        request = AnalyzeRequest(
            work_dir=work_dir,
            library_evidence=libraries,
            max_turns=min(8, analyze_max_turns) if ticket.pool == "needs_info" else analyze_max_turns,
            turn_budget=turn_budget,
            ticket=_with_local_attachments(ticket, source_root, Path(work_dir)),
            routed=routed,
            injected_skills=tuple(injected),
            cartography_profile=code_knowledge.cartographyProfile,
            architecture=code_knowledge.architecture.model_dump(), repo_paths=repo_paths,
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
            shell_checks=shell_checks,
        )
        read_refs = set()
        for probe in range(2):
            try:
                result = runner(request)
            except Exception as err:
                if not probe or isinstance(err, BatchStateError):
                    raise
                entry["analysisStatus"] = "incomplete"
                entry["blockers"] = {"kind": "other_blocked", "detail": f"补查失败，保留先前调查。{err}"}
                break
            inputs.skill_reads.update(result.skill_reads)
            budget_stopped = result.budget_stopped
            if result.usage is not None:
                usage = result.usage if usage is None else usage.plus(result.usage)
            analyze_session = result.session_id or analyze_session
            tool_history = result.tool_history or tool_history
            read_refs.update(str(Path(p).resolve()) for p in result.read_paths)
            prior_format = entry.get("formatRepairUsage") or {}
            if probe and (not result.ok or result.source != "sdk"):
                # Preserve the first pass's locations and claims as diagnostic evidence.
                entry["analysisStatus"] = "incomplete"
                entry["blockers"] = {"kind": "other_blocked", "detail": result.detail or "补查未完成"}
                break
            entry = {"defectId": ticket.defectId, "ticket": slice_ticket(ticket), **routed, **result.payload}
            enforce_library_boundary(entry)
            if prior_format:
                latest = result.format_repair_usage or {}
                entry["formatRepairUsage"] = {
                    **prior_format, **latest,
                    **{k: prior_format.get(k, 0) + latest.get(k, 0) for k in ("attempts", "turns")},
                }
            entry["analysisStatus"] = (
                "incomplete" if not result.ok or result.source == "sdk_fallback"
                else "completed" if result.source == "sdk" else "not_executed"
            )
            if result.detail:
                print(f"[agent3] analyze={result.source}; {' '.join(result.detail.split())[:200]}", file=sys.stderr)
            loc = dict(entry.get("localization") or {})
            loc["notes"] = "; ".join(filter(None, [loc.get("notes"), f"analyze={result.source}", result.detail]))
            entry["localization"] = loc
            if (probe or entry.get("outcome") not in NO_EDIT or entry["analysisStatus"] != "completed"
                    or budget_stopped or turn_budget.extended or not turn_budget.can_start):
                break
            if snapshot.contentDigest and workspace_digest(Path(work_dir)) != snapshot.contentDigest:
                break
            # Bind a copy so candidate aliases are resolved only once in the final record.
            candidate = deepcopy(entry)
            checked, _ = _bind_current(candidate, drifted_flag=False)
            gap = disposition_gap(candidate, checked, ticket, Path(work_dir), libraries)
            if not gap:
                break
            request = replace(
                request, max_turns=turn_budget.offer(4), resume_session_id=analyze_session,
                tool_history=tool_history, disposition_recheck=gap,
            )
        entry["attachments"] = [
            {"ref": ref, "availability": "available" if (source_root / ref).is_file() else "unknown",
             "read": str((source_root / ref).resolve()) in read_refs}
            for ref in ticket.attachmentRefs or []
        ]
        inputs.analyze_sources.append(result.source)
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

    def check_drift() -> str:
        current: dict[str, bytes] = {}
        if not snapshot.contentDigest or workspace_digest(Path(work_dir), files=current) == snapshot.contentDigest:
            return ""
        reason = _drift_reason(source_files, current)
        loc = dict(entry.get("localization") or {})
        loc["notes"] = "; ".join(filter(None, [loc.get("notes"), f"{reason}; refuse edit"]))
        entry["localization"] = loc
        return reason

    drift_reason = check_drift()
    drifted = bool(drift_reason)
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
        if (conv.needsClosingPass and previous_payload and not gaps
                and entry.get("outcome") not in {"needs_ticket_info", "needs_design_input"}
                and not drifted and turn_budget.can_start and entry.get("analysisStatus") != "incomplete"):
            close = runner(
                AnalyzeRequest(
                    work_dir=work_dir,
                    library_evidence=libraries,
                    max_turns=2,
                    turn_budget=turn_budget,
                    ticket=ticket,
                    routed=routed,
                    injected_skills=tuple(injected),
                    cartography_profile=code_knowledge.cartographyProfile,
                    architecture=code_knowledge.architecture.model_dump(), repo_paths=repo_paths,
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
            if close.format_repair_usage:
                first = entry.get("formatRepairUsage") or {}
                entry["formatRepairUsage"] = {
                    **close.format_repair_usage,
                    **{key: first.get(key, 0) + close.format_repair_usage[key] for key in ("attempts", "turns")},
                }
            if close.session_id:
                analyze_session, tool_history = close.session_id, close.tool_history
            close_root = close.payload.get("rootCause") if isinstance(close.payload.get("rootCause"), dict) else {}
            budget_stopped = close.budget_stopped
            if close.source == "sdk_fallback":
                entry["analysisStatus"] = "incomplete"
            for key in ("proposedFix", "localization", "outcome", "blockers"):
                if key in close.payload:
                    entry[key] = close.payload[key]
            if isinstance(close.payload.get("suggestedVerify"), dict):
                prior = entry.get("suggestedVerify") or {}
                updated = {**prior, **close.payload["suggestedVerify"]}
                # A shorter closing response must not silently drop a deciding gap.
                earlier = prior.get("behavior") or {}
                if earlier.get("triggerStatus") and not (updated.get("behavior") or {}).get("triggerStatus"):
                    updated["behavior"] = {
                        **(updated.get("behavior") or {}),
                        **{k: earlier[k] for k in ("triggerStatus", "triggerEvidence") if k in earlier},
                    }
                entry["suggestedVerify"] = updated
            if close_root:
                merged_root = dict(entry.get("rootCause") or {})
                for key in ("summary", "ruledOut", "claims", "questions"):
                    if close_root.get(key) is not None:
                        merged_root[key] = close_root[key]
                entry["rootCause"] = merged_root
            drift_reason = check_drift()
            drifted = bool(drift_reason)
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
    enforce_library_boundary(entry)
    if entry.get("outcome") in NO_EDIT:
        entry.update(patch=None, proposedFix=None)
        if (checkout.join_error or drifted or budget_stopped or turn_budget.cost_exhausted
                or entry.get("analysisStatus") != "completed"):
            blocker = entry.get("blockers") or {}
            detail = blocker.get("detail") if blocker.get("kind") == "other_blocked" else None
            gap = checkout.join_error or detail or "分析未完整结束或源码已变化，无法确认无需改码"
            entry["analysisStatus"] = "incomplete"
            fallback = "other_blocked"
        else:
            gap = disposition_gap(entry, ctx, ticket, Path(work_dir), libraries)
            fallback = "unlocalized"
        if gap:
            entry.update(outcome=fallback, blockers={"kind": fallback, "detail": gap}, confidence="low")
            root = entry["rootCause"]
            root["summary"] = "尚未证实的判断，仅供排查。" + (root.get("summary") or "")
            for claim in root.get("claims") or []:
                if claim["role"] == "conclusion":
                    claim["status"] = "unverified"
    entry = _attach_guidance_usage(entry, code_knowledge, tool_history)
    plan = (entry.get("suggestedVerify") or {}).get("behavior") or {}
    if plan.get("triggerStatus") == "missing_info" and entry.get("outcome") in ("plan_only", "patch_ready"):
        gap = str(plan.get("triggerEvidence") or "").strip() or "请补充实际触发入口及失败时的可观察结果，当前无法区分修复路径。"
        entry.update(outcome="needs_ticket_info", patch=None, proposedFix=None,
                     blockers={"kind": "needs_ticket_info", "detail": gap, "missingInfo": [gap]})
    decision = _decision_from_entry(entry, ctx)
    gate_errors = validate_edit_decision(ctx, decision)
    if any(libraries.protected(Path(p)) for p in (entry.get("proposedFix") or {}).get("targetFiles") or []):
        gate_errors = [*gate_errors, "组件库产物只读，禁止修改"]
    if drifted:
        gate_errors = list(gate_errors) + [drift_reason]
        entry["deliveryError"] = drift_reason
        if inputs.batch and Path(work_dir).resolve() == inputs.batch.root.resolve():
            try:
                inputs.batch.check_ready()
            except (RuntimeError, OSError) as err:
                inputs.batch_error = BatchStateError(f"{ticket.defectId}: {drift_reason}; {err}")
    if warning := placeholder_warning(decision):
        loc = entry.setdefault("localization", {})
        loc["notes"] = "; ".join(filter(None, [loc.get("notes"), warning]))
    if entry.get("outcome") in {"needs_ticket_info", "needs_design_input"}:
        gate_errors = [*gate_errors, "missing required business information"]
    if entry.get("outcome") not in {"plan_only", "patch_ready"}:
        gate_errors = [*gate_errors, "no actionable local edit"]
    if turn_budget.cost_exhausted:
        gate_errors = [*gate_errors, "max_budget_usd"]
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
    session_id = analyze_session or resume_session
    edit_ready = (
        want_fix and fixer is not None and decision.allowed
        and entry.get("outcome") in ("plan_only", "patch_ready")
    )
    comparison_paths: tuple[Path, ...] = ()
    edit_started = time.monotonic() if edit_ready else None
    if edit_ready:
        analyzed = Path(work_dir)
        source = Path(inputs.source_dir or work_dir).resolve()
        evidence_paths = tuple(
            Path(ev.repoId or ".") / ev.path for ev in ctx.evidence
            if ev.validity == "valid" and ev.path and ev.category == "code_observation"
        )
        try:
            target_root = analyzed if inputs.batch and inputs.batch.fix_branch else source
            targets = _repair_targets(entry, analyzed, target_root, repo_paths, evidence_paths, libraries)
            if targets and (entry.get("proposedFix") or {}).get("targetFiles"):
                entry["proposedFix"] = {**entry["proposedFix"], "targetFiles": [p.as_posix() for p in targets]}
            # A failed optional lead must not block an independent repair. Retry only
            # the actual targets and verified evidence, then compare every input.
            required = (*targets, *evidence_paths) if checkout.join_error else targets
            if checkout.join_error and (not targets or any(
                path.anchor or ".." in path.parts or not (source / path).resolve().is_relative_to(source)
                for path in evidence_paths
            )):
                # This path skips prepare_for_edit, so still detect an unsafe existing checkout.
                if inputs.batch:
                    try:
                        inputs.batch.check_ready()
                    except RuntimeError as err:
                        raise BatchStateError(str(err)) from err
                raise ValueError(checkout.join_error)
            checkout.batch, checkout.bases = BatchWorktree.prepare_for_edit(
                source, Path(out_dir) if out_dir else None, code_knowledge.repoRoots,
                branch_name=inputs.branch_name,
                targets=required or None, existing=inputs.batch,
            )
            if checkout.join_error and not checkout.batch:
                raise ValueError(checkout.join_error)
            if checkout.batch:
                inputs.batch = checkout.batch
                comparable = tuple(path for path in evidence_paths if (checkout.batch.root / path).is_file())
                comparison_paths = required if checkout.join_error else (*targets, *comparable)
                changed = _changed_checkout_input(analyzed, checkout.batch.root, comparison_paths)
                if changed is not None:
                    edit_ready = False
                    reason = (
                        f"Repair baseline differs from the analyzed source: {changed.as_posix()}. "
                        f"Analysis applies to {analyzed}; automatic editing in {checkout.batch.root} is blocked."
                    )
                    entry["deliveryError"] = reason
                    decision = decision.model_copy(update={"allowed": False, "reason": reason})
        except BatchJoinError as err:
            edit_ready = False
            entry["deliveryError"] = str(err)
            decision = decision.model_copy(update={"allowed": False, "reason": str(err)})
        except BatchStateError:
            raise
        except (OSError, ValueError, RuntimeError) as err:
            edit_ready = False
            entry["deliveryError"] = str(err)
            decision = decision.model_copy(update={"allowed": False, "reason": str(err)})
    if edit_ready:
        if previous_payload:
            entry = {**entry, "previousAttempt": previous_payload}
        edit_root = checkout.batch.root if checkout.batch else Path(work_dir)
        with ExitStack() as snapshots:
            try:
                same_tree = Path(work_dir).resolve() == edit_root.resolve()
                edit_files: dict[str, bytes] = {}
                edit_snapshot = snapshots.enter_context(
                    workspace_snapshot(edit_root, freeze=True, files=edit_files if same_tree else None)
                )
                if same_tree and edit_snapshot.contentDigest != snapshot.contentDigest:
                    raise ValueError(_drift_reason(source_files, edit_files) + "; automatic editing blocked")
                if not same_tree and comparison_paths:
                    changed = _changed_checkout_input(Path(work_dir), Path(edit_snapshot.freezeRoot), comparison_paths)
                    if changed is not None:
                        raise ValueError(
                            f"Repair baseline differs from the analyzed source: {changed.as_posix()}. "
                            f"Analysis applies to {work_dir}; automatic editing in {edit_root} is blocked."
                        )
            except (OSError, ValueError, RuntimeError) as err:
                edit_ready = False
                entry["deliveryError"] = f"改码环境准备失败：{err}"
                decision = decision.model_copy(update={"allowed": False, "reason": entry["deliveryError"]})
            else:
                turn_budget.phase_seconds["edit setup"] = round(time.monotonic() - edit_started, 3)
                attempt, entry = _run_fix_loop(
                    work_dir=str(edit_root), ticket=ticket, entry=entry,
                    context=ctx.model_copy(update={"generatePatch": True}),
                    decision=decision, fixer=fixer, fix_skills=fix_skills,
                    project_mcp=inputs.project_mcp, repair_skill=inputs.repair_skill, out_dir=out_dir,
                    snapshot=edit_snapshot, revision=revision, session_id=session_id,
                    analysis_session_id=analyze_session if same_tree and checkout.batch else None,
                    turn_budget=turn_budget, parent_attempt_id=parent_attempt,
                    previous_attempt=previous_payload, upstream=upstream, batch=checkout.batch,
                    targets=targets, source_dir=str(source), knowledge=code_knowledge, probe_cache=inputs.probe_cache,
                    libraries=libraries,
                )
                snapshot = edit_snapshot
    if not edit_ready:
        if edit_started is not None:
            turn_budget.phase_seconds["edit setup"] = round(time.monotonic() - edit_started, 3)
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
            checks=shell_checks.runs() if shell_checks else [],
        )
    entry = _attach_checks_to_entry(entry, attempt)
    if checkout.batch and checkout.bases:
        with turn_budget.measure("delivery"):
            attempt, entry = _deliver_batch_ticket(checkout.batch, checkout.bases, ticket, attempt, entry)
    elif inputs.batch and Path(work_dir) == inputs.batch.root:
        baselines = inputs.batch.heads()
        entry["baselineShas"] = baselines
        attempt = attempt.model_copy(update={"baselineShas": baselines})
    if turn_budget.used:
        entry["sdkTurnBudgetUsed"] = turn_budget.used
    if turn_budget.phase_seconds:
        entry["phaseSeconds"] = turn_budget.phase_seconds
    if usage is not None:
        usage.reusedReferences = len(upstream)
        usage.upstreamReferencesUsed = len({
            ev.evidenceId for ev in ctx.evidence if ev.source == "agent2" and ev.validity == "valid"
        })
        entry["analysisUsage"] = usage.model_dump()
    repair_usage = SdkUsage.model_validate(entry["repairUsage"]) if entry.get("repairUsage") else None
    if cost := _ticket_cost_payload(usage, repair_usage):
        attempt = attempt.model_copy(update={"cost": cost})
    if tool_history and not drifted and tool_history.sessionId == attempt.sessionId:
        attempt = attempt.model_copy(update={"analysisToolHistory": tool_history})
    saving = time.monotonic()
    saved = _persist_ticket_entry(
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
    inputs.persistence_seconds += time.monotonic() - saving
    return saved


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
    "outside_workspace": "external_component",
    "no_change_needed": "analysis_only",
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
    if revision.expected and revision.expected != ticket.expected:
        updates["expectQuality"] = "explicit"
        updates["inputQuality"] = ticket.inputQuality.model_copy(
            update={"expectedOrigin": "explicit", "expectedRelevance": "consistent"}
        )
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
        or revision.attachments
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
        confirmed = matched is not None and (entry.get("outcome") not in NO_EDIT or _substantive_quote(matched))
        if confirmed:
            cand["snippet"] = matched
        causal = confirmed or bool(
            entry.get("outcome") not in NO_EDIT and why and len(why) >= 16 and why in body
        )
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


def _substantive_quote(text: str) -> bool:
    # A delimiter or a lone identifier proves location, not behavior.
    token = text.strip()
    return any(ch.isalnum() for ch in token) and not (token.isascii() and token.isidentifier())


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
        context.currentTarget.strip()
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


def _script_digest(script: Path) -> bytes | None:
    try:
        if script.is_file() and script.resolve() == script:
            return hashlib.sha256(script.read_bytes()).digest()
    except (OSError, RuntimeError):
        pass
    return None


def _run_fix_loop(
    *,
    work_dir: str,
    ticket: BatchTicket,
    entry: dict[str, Any],
    context: TaskContext,
    decision: EditDecision,
    fixer: FixRunner,
    fix_skills: tuple,
    project_mcp: ProjectMcp,
    repair_skill: RepairSkill | None,
    out_dir: Optional[str],
    snapshot: Any,
    revision: Optional[InputRevision],
    session_id: Optional[str],
    turn_budget: TicketTurnBudget,
    analysis_session_id: Optional[str] = None,
    parent_attempt_id: Optional[str] = None,
    previous_attempt: Optional[dict[str, Any]] = None,
    upstream: Mapping[str, dict[str, Any]] | None = None,
    batch: BatchWorktree | None = None,
    targets: tuple[Path, ...] = (),
    source_dir: str | None = None,
    knowledge: CodeKnowledge | None = None,
    probe_cache: dict | None = None,
    libraries: LibraryEvidence | None = None,
) -> tuple[AttemptRecord, dict[str, Any]]:
    last_payload: dict[str, Any] = {}
    repair_usage: SdkUsage | None = None
    attempt_id = uuid4().hex[:12]
    state: dict[str, Any] = {"wt": None, "n": 0}
    previous = load_latest_attempt(Path(out_dir), ticket.defectId) if out_dir else None
    shell_checks: SkillShellChecks | None = None
    last_collected: PatchSet | None = None
    last_edit_has_patch = False
    platform_runs: dict[str, list[VerificationRun]] = {}
    observations: dict[str, dict[str, str]] = {}
    behavior = (entry.get("suggestedVerify") or {}).get("behavior") or {}
    frozen_targets = required_targets(behavior)
    needs_probe = behavior.get("triggerStatus") == "needs_probe"
    partial_digests: set[str] = set()
    temporary_paths = probe_paths(attempt_id) if batch else {}
    scripts: dict[str, bytes] = {}
    failed_check: tuple[Path, bytes | None] | None = None
    preview = None
    if batch and source_dir and knowledge and targets and knowledge.cartographyProfile == "micro_frontend":
        with turn_budget.measure("verification"):
            preview = preview_checks(knowledge, batch.root, Path(source_dir), targets, batch.repos, cache=probe_cache)

    def platform_runs_for(patch: PatchSet | None) -> list[VerificationRun]:
        """平台检查按候选摘要只跑一次：复核时跑过的结果交付时直接复用。"""
        nonlocal failed_check
        digest = _patchset_digest(patch)
        if batch is None or patch is None or not digest:
            return []
        if digest not in platform_runs:
            with turn_budget.measure("verification"):
                runs = _platform_checks(
                    knowledge, batch, source_dir, patch,
                    baseline=Path(snapshot.freezeRoot) if snapshot.freezeRoot else None,
                )
                if behavior:
                    scratch = batch.root.parent / "platform-checks" / (patch.patchSetId or digest) / "behavior"
                    observations[digest] = {}
                    runs.append(run_behavior_check(
                        behavior, checkout=batch.root, scratch=scratch, probe=next(iter(scripts.values()), None),
                        baseline=Path(snapshot.freezeRoot) if snapshot.freezeRoot else None,
                        source=Path(source_dir) if source_dir else None, repos=batch.repos,
                        observations=observations[digest],
                    ))
                    check = runs[-1]
                    if check.result == "failed" and failed_check is None:
                        script = Path(check.command[1])
                        # Temporary probes already have an immutable in-memory copy.
                        failed_check = (script, None if scripts else _script_digest(script))
                platform_runs[digest] = runs
        if digest in observations:
            entry["suggestedVerify"]["behavior"] = {**behavior, **observations[digest]}
        return platform_runs[digest]

    def edit(ctx: TaskContext, _decision: EditDecision) -> dict[str, Any]:
        nonlocal last_collected, last_edit_has_patch, repair_usage, shell_checks, behavior
        if state["wt"] is None:
            if batch:
                state["wt"] = batch.root
            else:
                dest = Path(out_dir or work_dir) / ".bugfix" / "worktrees" / ticket.defectId
                state["wt"] = prepare_workspace(snapshot, dest)
        wt = Path(state["wt"])
        state["n"] += 1
        analysis = dict(entry)
        retry = state.pop("engineeringRetry", None)
        if retry:
            analysis["engineeringRetry"] = retry
        analysis["currentTarget"] = context.currentTarget
        if frozen_targets:
            analysis["acceptanceTargets"] = dict(frozen_targets)
        if partial_digests:
            analysis["coverageRetry"] = (
                "Keep every original outcome. If the patch is unchanged, explain how a new "
                "baseline-failing, candidate-passing behavior check resolves each prior gap."
            )
        command = behavior.get("command") or []
        # Engineering retries may supply a missing probe, never replace a test already run.
        probe_requested = len(command) >= 2 and command[1] in temporary_paths
        can_select_check = bool(
            temporary_paths and not scripts and not failed_check
            and (not platform_runs or (retry and (not command or probe_requested)))
        )
        if can_select_check:
            if probe_requested:
                analysis["temporaryProbePath"] = temporary_paths[command[1]]
            elif not command:
                analysis["localCheckOptions"] = list(temporary_paths.values())
        if knowledge is not None:
            analysis["techStack"] = knowledge.techStack.model_dump()
            analysis["projectChecks"] = preview if preview is not None else [
                {k: getattr(command, k) for k in ("repoPath", "cwd", "command", "kind", "trial")}
                for command in knowledge.verifyCommands
                if not targets or any(path.is_relative_to(Path(command.repoPath) / command.cwd) for path in targets)
            ]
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
        if repair_skill and shell_checks is None:
            shell_checks = _skill_checks(wt, out_dir, ticket.defectId, attempt_id)
        # The SDK may request the final diff for one tools-disabled report correction.
        # Review and delivery must use that same archived patch.
        @cache
        def collect_edit() -> dict[str, Any]:
            nonlocal last_edit_has_patch, last_collected
            for name, filename in temporary_paths.items():
                temporary = wt / filename
                if temporary.is_symlink():
                    temporary.unlink()
                elif temporary.is_file():
                    if can_select_check and not scripts:
                        scripts[name] = temporary.read_bytes()
                    temporary.unlink()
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
                path = io_path(Path(item.archivePath))
                if path.is_file():
                    diffs.append(path.read_text(encoding="utf-8", errors="replace"))
            return {"diff": "\n".join(diffs), "patchSet": collected}

        request = FixRequest(
            read_only_libraries=libraries.libraries if libraries else [],
            allow_independent_review=not getattr(repair_usage, "independentReviews", 0),
            review_diff=lambda: collect_edit()["diff"],
            work_dir=work_dir,
            ticket=ticket,
            # 改码不设轮次上限，也不消耗逐票分析预算：待改文件数由方案决定
            # （实测 35 个 i18n 文件用了 79 轮），用分析预算截断会让补丁在最后一次
            # collect 前被判无效。补丁是否可交付只由 collect 与验证门禁判定。
            max_turns=None,
            turn_budget=turn_budget,
            analysis=analysis,
            worktree_path=str(wt),
            artifact_dir=out_dir,
            injected_skills=fix_skills,
            project_mcp=project_mcp,
            repair_skill=repair_skill,
            shell_checks=shell_checks,
            source_dir=source_dir,
            analysis_session_id=analysis_session_id if state["n"] == 1 else None,
        )
        try:
            with turn_budget.measure("repair"):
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
        collected = collect_edit()
        if can_select_check:
            behavior = select_check(behavior, last_payload, scripts)
            if behavior:
                entry.setdefault("suggestedVerify", {})["behavior"] = behavior
        return collected

    def review(_diff: str, _ctx: TaskContext, _decision: EditDecision) -> dict[str, str]:
        if libraries and last_collected and any(
            libraries.protected(Path(item.repoId) / path)
            for item in last_collected.patches for path in (item.path, item.fromPath) if path
        ):
            return {"status": "not_executed", "text": "补丁涉及只读组件库产物，禁止交付"}
        if not last_payload.get("_ok"):
            return {"status": "not_executed", "text": str(last_payload.get("_detail") or "SDK fix failed")}
        if batch and targets:
            owners = {
                max((repo for repo in batch.repos if path.is_relative_to(repo)),
                    key=lambda repo: len(repo.parts), default=None)
                for path in targets
            }
            # Mounting a parent for Git bookkeeping does not authorize edits to a sibling repo.
            changed = batch.changes()
            if any(owner not in owners for owner, _ in changed.values()):
                return {"status": "failed", "text": "Patch modifies a repository outside the ticket repair targets"}
            associated = set(targets) | {
                Path(ev.repoId or ".") / ev.path for ev in context.evidence
                if ev.validity == "valid" and ev.path and ev.category == "code_observation"
            }
            if changed and not associated.intersection(Path(path) for path in changed):
                return {"status": "failed", "text": "Patch does not touch a proposed or evidenced file"}
        text = str(
            last_payload.get("semanticReview")
            or last_payload.get("reviewConclusion")
            or ""
        ).strip()
        raw_status = last_payload.get("semanticReviewStatus")
        status = str(raw_status or "").strip().lower()
        executed = last_payload.get("semanticReviewExecuted")
        if status == "passed" and not text:
            return {"status": "not_executed", "text": "missing semantic review rationale"}
        if executed is not None and executed is not True:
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
        coverage, reason = target_verdict(frozen_targets, last_payload)
        if coverage:
            last_payload["targetCoverage"] = coverage
        if reason:
            text = f"{reason}。{text}"
            last_payload["semanticReview"] = text
        digest = _patchset_digest(last_collected)
        if coverage == "missing_info":
            return {"status": "not_executed", "text": text}
        if coverage == "partial" and digest:
            partial_digests.add(digest)
        if coverage == "partial" and status == "passed":
            return {"status": "failed", "text": "Core acceptance target not covered. " + text}
        if status == "passed" and last_edit_has_patch:
            if failed_check and not scripts:
                script, original = failed_check
                if original is None or _script_digest(script) != original:
                    last_payload["_target_gap"] = "此前失败的行为测试已更改或缺失，无法确认修复"
                    return {"status": "not_executed", "text": last_payload["_target_gap"]}
            if gap := target_review_gap(ticket, last_payload, _diff):
                last_payload["_target_gap"] = gap
                # 门禁拦的是报告格式，不是补丁本身：照样跑一次平台检查，
                # 诊断补丁也带上检查结论，人工复核时看得到。
                platform_runs_for(last_collected)
                return {"status": "not_executed", "text": gap}
            # 只有新增问题（failed）才让模型重修；检查跑不起来（blocked）不是补丁的错。
            already_checked = digest in platform_runs
            platform = platform_runs_for(last_collected)
            if failed_check and any(run.coverage == "behavior" and run.result in {"blocked", "not_applicable"}
                                    for run in platform):
                last_payload["_target_gap"] = "此前失败的行为测试未能重新执行，无法确认修复"
                return {"status": "not_executed", "text": last_payload["_target_gap"]}
            failed = [run for run in platform if run.blocking and run.result == "failed"]
            observed = observations.get(digest, {})
            reproduced = observed.get("result") == "passed" and observed.get("baselineResult") == "failed"
            if failed:
                kinds = {run.coverage for run in failed}
                if kinds <= {"syntax", "lint", "compile"}:
                    state["engineeringRetry"] = {
                        "failedChecks": sorted(kinds),
                        "changedFiles": [item.path for item in last_collected.patches],
                        "behaviorResult": observed.get("result", "not_run"),
                    }
                    # Only shorten context for a complete, behavior-tested patch. Never
                    # hand off a truncated diff or reuse the earlier verification verdict.
                    if (kinds <= {"syntax", "lint"} and reproduced and not partial_digests
                            and 0 < len(_diff) <= 16_000):
                        state["engineeringRetry"]["reviewedDiff"] = _diff
                return {"status": "failed", "text": "verification failed:\n" + retry_diagnostics(failed)}
            if digest in partial_digests and (coverage != "covered" or already_checked or not reproduced):
                last_payload["_target_gap"] = "同一补丁此前仅部分覆盖验收目标，缺少新增的改前失败、改后通过证据"
            elif needs_probe and not reproduced:
                last_payload["_target_gap"] = "仍需区分可能的根因，局部验证未证明改前失败、改后通过"
            if last_payload.get("_target_gap"):
                return {"status": "not_executed", "text": last_payload["_target_gap"]}
        return {"status": status, "text": text}

    attempt = run_ticket(
        context,
        {
            "analyze": lambda _ctx: decision,
            "edit": edit,
            "review": review,
        },
        attempt_id=attempt_id,
    )
    if batch and attempt.patchSet is None and last_collected and last_collected.patches:
        attempt = attempt.model_copy(update={
            "patchSet": last_collected.model_copy(update={"delivery": "diagnostic"}),
            "patchDelivery": "diagnostic",
        })
    patch_digest = _patchset_digest(attempt.patchSet)
    platform_results = []
    if batch and patch_digest and (attempt.patchDelivery == "candidate" or patch_digest in platform_runs):
        platform_results = platform_runs_for(attempt.patchSet)
    elif behavior:
        # A later diagnostic diff must not inherit observations from an earlier candidate.
        entry["suggestedVerify"]["behavior"] = behavior
    checks = shell_checks.runs() if shell_checks else []
    checks.extend(run.model_copy(update={"candidateDigest": patch_digest}) for run in platform_results)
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
    final_diff = "\n".join(
        io_path(Path(item.archivePath)).read_text(encoding="utf-8", errors="replace")
        for item in (attempt.patchSet.patches if attempt.patchSet else [])
        if item.archivePath and io_path(Path(item.archivePath)).is_file()
    )
    review_warnings = semantic_review(final_diff, context, decision)
    loc = dict(entry.get("localization") or {})
    loc["notes"] = "; ".join(
        x
        for x in [
            loc.get("notes"),
            f"fix={last_payload.get('_source')}",
            last_payload.get("_detail"),
            None if attempt.editDecision is None else attempt.editDecision.reason,
            None if attempt.editDecision is None else attempt.editDecision.executionPremise,
            f"Review diff heuristics: {', '.join(review_warnings)}" if review_warnings else None,
            assertion_removal_warning(final_diff),
        ]
        if x
    )
    entry["localization"] = loc
    if last_payload.get("guidanceReview"):
        verify = entry.setdefault("suggestedVerify", {})
        verify.setdefault("guidance", {})["review"] = str(last_payload["guidanceReview"])
    if repair_usage is not None:
        entry["repairUsage"] = repair_usage.model_dump()
    if not last_payload.get("_ok") and last_payload:
        entry["deliveryError"] = last_payload.get("_detail") or "Repair did not complete"
    elif last_payload.get("_target_gap"):
        entry["deliveryError"] = last_payload["_target_gap"]
    elif attempt.patchSet and attempt.patchDelivery == "diagnostic" and (
        last_payload.get("semanticReviewExecuted") not in (True, None)
        or last_payload.get("semanticReviewStatus") not in ("passed", "failed")
        or not str(last_payload.get("semanticReview") or last_payload.get("reviewConclusion") or "").strip()
    ):
        entry["deliveryError"] = "Missing semantic review of the final diff"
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
    coverage = last_payload.get("targetCoverage")
    if frozen_targets and isinstance(last_payload.get("targetResults"), list):
        entry.setdefault("suggestedVerify", {})["targetResults"] = [
            {"id": item["id"], "target": frozen_targets[item["id"]],
             "status": item["status"], "evidence": item["evidence"]}
            for item in last_payload["targetResults"]
            if isinstance(item, dict) and all(isinstance(item.get(key), str) for key in ("id", "status", "evidence"))
            and item["id"] in frozen_targets
        ]
    if coverage in ("partial", "missing_info") and not entry.get("repairShas"):
        reason = str(last_payload.get("semanticReview") or "").strip()
        if coverage == "missing_info":
            detail = reason or "缺少决定修复方向的业务信息"
            entry.update(outcome="needs_ticket_info", blockers={"kind": "needs_ticket_info", "detail": detail},
                         patch=None, proposedFix=None)
            if attempt.patchSet:
                entry["deliveryError"] = detail
        else:
            entry["deliveryError"] = "补丁尚未覆盖核心验收目标。" + reason
    return attempt, entry


def _deliver_batch_ticket(
    batch: BatchWorktree, bases: dict[str, str], ticket: BatchTicket,
    attempt: AttemptRecord, entry: dict[str, Any],
) -> tuple[AttemptRecord, dict[str, Any]]:
    entry["baselineShas"] = bases
    attempt = attempt.model_copy(update={"baselineShas": bases})
    owners = sorted({owner.as_posix() for owner, _ in batch.changes().values()})
    if len(owners) > 1:
        # 各仓检查独立执行，跨仓契约（接口字段、IPC、版本依赖）平台验证不了。
        verify = dict(entry.get("suggestedVerify") or {})
        verify["steps"] = [
            *(verify.get("steps") or []),
            f"本票改动跨 {len(owners)} 个仓（{', '.join(owners)}）：各仓检查独立执行，跨仓契约需人工核对",
        ]
        entry["suggestedVerify"] = verify
    patch = attempt.patchSet
    if patch is None or not patch.patches:
        return attempt, entry

    if attempt.patchDelivery == "candidate" and entry.get("outcome") == "patch_ready":
        # 仅 verifyStatus=passed 可自动提交；skipped/blocked/failed 一律保留诊断补丁。
        if entry["verifyStatus"] == "passed":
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
            status = entry["verifyStatus"]
            entry["deliveryError"] = (
                "Verification of the final candidate was blocked by the environment"
                if status == "blocked"
                else "No applicable verification ran for the final candidate"
                if status == "skipped"
                else "Verification of the final candidate failed"
            )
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
        # Older saved Skill receipts may still carry a candidate digest.
        if run.backend == "claude_bash":
            run = run.model_copy(update={"blocking": False, "candidateDigest": None})
        commands.append(
            {
                "backend": run.backend,
                "command": list(run.command),
                "result": run.result,
                "blocking": run.blocking,
                "reason": run.reason,
                "coverage": run.coverage,
                "logRef": run.logRef,
                "cwd": run.cwd,
                "exitCode": run.exitCode,
                "candidateDigest": run.candidateDigest,
                "note": _check_note(run),
            }
        )
    final_digest = _patchset_digest(attempt.patchSet)
    for command in commands:
        command["finalCandidate"] = bool(final_digest and command.get("candidateDigest") == final_digest)
    verify["commands"] = commands
    verify["executed"] = any(
        run.backend != "claude_bash" and (run.exitCode is not None or (
            run.coverage != "behavior" and run.result in {"failed", "blocked"}
        ))
        for run in attempt.checks
    )
    verify.setdefault("steps", [])
    entry["suggestedVerify"] = verify
    current = [c for c in commands if c["finalCandidate"]]
    applicable = [
        c for c in current
        if c["blocking"] and c.get("result") in {"passed", "failed", "blocked"}
        and c.get("coverage") != "behavior"
    ]
    # 不可用的基准项目命令仍在 commands 中展示，不计入有效检查数。
    blocked = [c for c in applicable if c.get("result") == "blocked"]
    if blocked:
        verify["steps"] = [
            *verify["steps"],
            *(
                f"check not executed ({c['coverage']}): {c.get('note') or 'environment missing'}"
                for c in blocked
            ),
        ]
        entry["suggestedVerify"] = verify
    not_applicable = [
        c for c in current if c.get("result") == "not_applicable" and c.get("coverage") != "behavior"
    ]
    if not_applicable:
        verify["steps"] = [
            *verify["steps"],
            *(
                f"项目检查不覆盖改动文件（{c['coverage']}）：{c.get('note') or 'not applicable'}"
                for c in not_applicable
            ),
        ]
        entry["suggestedVerify"] = verify
    if not applicable:
        entry["verifyStatus"] = "skipped"
    elif any(c.get("result") == "failed" for c in applicable):
        entry["verifyStatus"] = "failed"
        if attempt.patchDelivery == "diagnostic":
            entry.setdefault("deliveryError", "Verification of the final candidate failed")
    elif blocked:
        entry["verifyStatus"] = "blocked"
    else:
        entry["verifyStatus"] = "passed"
    behavior_failed = any(
        c.get("coverage") == "behavior" and c.get("finalCandidate") and c.get("result") == "failed"
        for c in commands
    )
    if behavior_failed:
        entry["verifyStatus"] = "failed"
        if attempt.patchDelivery == "diagnostic":
            entry.setdefault("deliveryError", "Verification of the final candidate failed")
    return entry


def _attach_guidance_usage(
    entry: dict[str, Any], knowledge: CodeKnowledge, tool_history: Any,
) -> dict[str, Any]:
    reads = [item.path for item in getattr(tool_history, "reads", []) or []]
    notes = str((entry.get("localization") or {}).get("notes") or "")
    proposed = entry.get("proposedFix") or {}
    used_text = " ".join(
        str(part) for part in (notes, proposed.get("summary"), " ".join(proposed.get("steps") or []))
    )
    verify = dict(entry.get("suggestedVerify") or {})
    usage = guidance_usage(knowledge.specAtlas.entries, reads, used_text)
    if not usage["used"] and not usage["read"]:
        return entry
    verify["guidance"] = usage
    entry["suggestedVerify"] = verify
    return entry


# 平台自己的检查用这些 coverage 标记（语法 / 编译 / lint / 单测）。
PLATFORM_COVERAGES = frozenset({"syntax", "compile", "lint", "test"})


def _platform_checks(
    knowledge: CodeKnowledge | None, batch: BatchWorktree, source_dir: str | None, patch: PatchSet,
    *, baseline: Path | None = None,
) -> list[VerificationRun]:
    """对一个候选补丁跑平台检查（语法 / 编译 / lint / 单测）；检查自身出错按 blocked 记。"""
    if knowledge is None or not source_dir:
        return []
    changed = [(owner.as_posix(), path) for owner, path in batch.changes().values()]
    if not changed:
        return []
    # 日志写到 worktree 的上一级（与批次产物同级），不往源仓里写。
    scratch = batch.root.parent / "platform-checks" / patch.patchSetId
    try:
        return platform_checks(knowledge, batch.root, Path(source_dir), changed, scratch, baseline=baseline)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        log = scratch / "environment.log"
        try:
            scratch.mkdir(parents=True, exist_ok=True)
            log.write_text(str(err), encoding="utf-8")
            log_ref = str(log)
        except OSError:
            log_ref = None
        return [VerificationRun(
            command=["platform checks"], result="blocked", coverage="syntax",
            logRef=log_ref, exitCode=None, cwd=str(batch.root),
        )]


def _check_note(run: VerificationRun) -> str:
    log = run.logRef or ""
    path = Path(log)
    if run.coverage in PLATFORM_COVERAGES | {"behavior"} and path.is_file():
        return path.read_text(encoding="utf-8", errors="replace").strip()[:400]
    return ""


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


def _ticket_cost_payload(
    analysis_usage: SdkUsage | None,
    repair_usage: SdkUsage | None = None,
) -> dict[str, Any] | None:
    from bugfix_platform.sdk.billing import usage_cost_payload

    # Only merge the shared counters. AnalysisUsage adds analysis-only fields.
    combined = SdkUsage.model_validate(analysis_usage.model_dump()) if analysis_usage is not None else None
    if repair_usage is not None:
        combined = repair_usage if combined is None else combined.plus(repair_usage)
    return usage_cost_payload(combined)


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


def _actionability(entry: Mapping[str, Any], decision: Optional[EditDecision]) -> dict[str, Any]:
    """报告里的 actionability：真实阻塞原因优先于证据门槛的通用抱怨。

    SDK 崩溃 / 契约拒收这类「分析根本没跑完」的情况，证据门槛必然报
    ``open questions unresolved`` / ``missing evidenceRefs`` —— 那是症状不是原因，
    会把基础设施故障伪装成证据不足。``blockers.detail`` 才是真因。
    """
    reason = decision.reason if decision else "analysis not executed"
    blockers = entry.get("blockers")
    detail = blockers.get("detail") if isinstance(blockers, Mapping) else None
    if isinstance(detail, str) and detail.strip():
        reason = detail if reason in ("", "analysis not executed") else f"{detail}; {reason}"
    allowed = bool(decision and decision.allowed) and entry.get("outcome") in {"plan_only", "patch_ready"}
    return {"allowed": allowed, "reason": reason}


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
    entry = {**entry, "attemptId": attempt.attemptId, "actionability": _actionability(entry, decision)}
    if entry.get("outcome") == "other_blocked" and attempt.resolution != "excluded":
        entry["analysisStatus"] = "incomplete"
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
        prior = failed.get("blockers")
        prior_detail = prior.get("detail") if isinstance(prior, Mapping) else None
        if isinstance(prior_detail, str) and prior_detail.strip():
            blocker_detail = f"{prior_detail.strip()}; persist failed: {err}"
        else:
            blocker_detail = f"persist failed: {err}"
        failed["outcome"] = "other_blocked"
        failed["proposedFix"] = None
        failed["patch"] = None
        failed["repairShas"] = None
        failed["diagnosticPatch"] = None
        failed["deliveryError"] = None
        failed["blockers"] = {
            "kind": "other_blocked",
            "detail": blocker_detail,
        }
        failed["analysisStatus"] = "incomplete"
        failed["actionability"] = _actionability(failed, decision)
        return _coerce_ticket_entry(failed)


def _coerce_ticket_entry(entry: dict[str, Any]) -> dict[str, Any]:
    try:
        return TicketReport.model_validate(entry).model_dump()
    except ValueError as err:
        recovered = recover_analysis_fields(entry)
        detail = f"invalid ticket report: {str(err).splitlines()[0]}"
        try:
            ticket = TicketSlice.model_validate(entry.get("ticket") or {})
        except ValueError:
            ticket = TicketSlice()
        return TicketReport.model_validate({
            "defectId": str(entry.get("defectId") or "unknown"),
            "attemptId": entry.get("attemptId") if isinstance(entry.get("attemptId"), str) else None,
            "ticket": ticket,
            "localization": {"candidates": [], "notes": "ticket validation failed"},
            "rootCause": {
                "summary": "Agent-3 ticket payload failed schema validation",
                "ruledOut": [],
                "openQuestions": [detail],
            },
            "analysisStatus": "incomplete",
            "actionability": {"allowed": False, "reason": detail},
            "outcome": "other_blocked",
            "patch": None,
            "blockers": {
                "kind": "other_blocked",
                "detail": detail,
            },
            "suggestedVerify": {"steps": [], "executed": False},
            "confidence": "low",
            "verifyStatus": "skipped",
            **recovered,
        }).model_dump()
