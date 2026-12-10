"""Agent-3 只读 analyze：Claude Agent SDK 会话 → 单票报告字段。"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Collection, Literal, Optional
from uuid import uuid4

from pydantic import ValidationError

from bugfix_contracts.analysis_report import AnalysisUsage, LocCandidate, ProposedFix, SuggestedVerify
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.repair import AnalysisSearchRecord, AnalysisToolHistory, Claim, Question
from bugfix_platform.sdk.analyze_evidence import (
    bind_upstream_locations, evidence_server, prompt_investigation, select_investigation,
)
from bugfix_platform.sdk.analyze_tools import AnalysisTools
from bugfix_platform.sdk.match_payload import fill_compatible
from bugfix_platform.sdk.parse import budget_exhausted, message_text
from bugfix_platform.sdk.credentials import has_credentials
from bugfix_platform.sdk.codegraph import CODEGRAPH_MCP_TOOLS, CodeGraphStatus
from bugfix_platform.sdk.model_env import model_from_env, sdk_options_env
from bugfix_platform.sdk.project_mcp import ProjectMcp, optional_startup_failure
from bugfix_platform.sdk.skill_session import SkillShellChecks, skill_options
from bugfix_platform.sdk.skill_inject import InjectedSkill, RepairSkill, analyze_skills_addon, repair_skill_addon
from bugfix_platform.sdk.skills import skills_system_addon
from bugfix_platform.sdk.trace import open_recorder
from bugfix_platform.sdk.turn_budget import MAX_TICKET_TURNS, TicketTurnBudget

AnalyzeMode = Literal["heuristic", "sdk"]

ANALYZE_TOOLS = ["Read", "Glob", "Grep"]
DISALLOWED_TOOLS = ["Edit", "Write", "Bash", "NotebookEdit", "MultiEdit"]
_CATALOG_ROLES = frozenset({"shell", "host", "route_table"})
_SALVAGE_PROMPT = (
    "Stop exploring. Return the JSON analysis object now. Incomplete is OK. "
    "Return plain JSON when no structured output tool is available. Do not edit files."
)
DEFAULT_ANALYZE_MAX_TURNS = MAX_TICKET_TURNS
_DEFERRED_QUESTIONS = "_deferredQuestions"
_DEGRADED_DIAGNOSTIC_FIELDS = ("proposedFix", "suggestedVerify")


@dataclass
class AnalyzeRequest:
    work_dir: str
    ticket: BatchTicket
    routed: dict[str, Any]
    max_turns: int = DEFAULT_ANALYZE_MAX_TURNS
    model: Optional[str] = None
    injected_skills: tuple[InjectedSkill, ...] = ()
    cartography_profile: str = "unknown"
    architecture: Optional[dict[str, Any]] = None
    reading_playbook: str = ""
    apply_fix: bool = False
    spec_atlas: Optional[dict[str, Any]] = None
    codegraph: Optional[CodeGraphStatus] = None
    investigation: Optional[dict[str, Any]] = None
    investigation_packet: Optional[dict[str, Any]] = None
    upstream_searches: tuple[AnalysisSearchRecord, ...] = ()
    resume_session_id: Optional[str] = None
    previous_attempt: Optional[dict[str, Any]] = None
    project_mcp: ProjectMcp = field(default_factory=ProjectMcp)
    repair_skill: RepairSkill | None = None
    source_digest: str | None = None
    tool_history: AnalysisToolHistory | None = None
    artifact_dir: Optional[str] = None
    turn_budget: TicketTurnBudget | None = None
    """产物根；给了就往 ``<artifact_dir>/logs/`` 写 SDK 轨迹（见 :mod:`trace`）。"""
    shell_checks: SkillShellChecks | None = None
    structured_output: bool = True
    """走 CLI ``--json-schema`` 强制结构。关掉可用 ``BUGFIX_ANALYZE_SCHEMA=0`` 回退。"""


@dataclass
class AnalyzeResult:
    ok: bool
    payload: dict[str, Any]
    """Fields to merge onto the ticket report (outcome/rootCause/…)."""
    source: Literal["heuristic", "sdk", "sdk_fallback"]
    detail: Optional[str] = None
    session_id: Optional[str] = None
    skill_reads: list[str] = field(default_factory=list)
    read_paths: list[str] = field(default_factory=list)
    usage: AnalysisUsage | None = None
    tool_history: AnalysisToolHistory | None = None
    # 真实 SDK 会话请求了文件型必要 Skill 时置 True；替身/heuristic 不置。
    skill_load_required: bool = False


AnalyzeRunner = Callable[[AnalyzeRequest], AnalyzeResult]


def analyze_mode_from_env(explicit: Optional[str] = None) -> AnalyzeMode:
    raw = (explicit or os.environ.get("BUGFIX_ANALYZE_MODE") or "").strip().lower()
    if raw in ("sdk", "heuristic"):
        return raw  # type: ignore[return-value]
    if has_credentials():
        return "sdk"
    return "heuristic"


def resolve_analyze_max_turns(explicit: Optional[int] = None) -> int:
    """Return SDK ``max_turns`` (default 24)."""
    if explicit is not None:
        return max(1, int(explicit))
    raw = (os.environ.get("BUGFIX_ANALYZE_MAX_TURNS") or "").strip()
    if raw.isdigit():
        return max(1, int(raw))
    return DEFAULT_ANALYZE_MAX_TURNS


def create_analyze_runner(mode: Optional[AnalyzeMode] = None) -> AnalyzeRunner:
    resolved = mode or analyze_mode_from_env()
    if resolved == "sdk":
        return run_claude_analyze
    return heuristic_analyze


def heuristic_analyze(req: AnalyzeRequest) -> AnalyzeResult:
    """No LLM: keep router payload; annotate that analyze session was skipped."""
    routed = dict(req.routed)
    root = dict(routed.get("rootCause") or {})
    notes = list(root.get("openQuestions") or [])
    if "analyze session skipped (heuristic mode)" not in notes:
        notes.append("analyze session skipped (heuristic mode)")
    root["openQuestions"] = notes
    routed["rootCause"] = root
    return AnalyzeResult(ok=True, payload=routed, source="heuristic")


def _blocked_analyze(req: AnalyzeRequest, detail: str) -> AnalyzeResult:
    """Honest failure: do not copy a router plan_only as if analysis ran."""
    routed = dict(req.routed)
    loc = dict(routed.get("localization") or {})
    return AnalyzeResult(
        ok=True,
        source="sdk_fallback",
        detail=detail,
        payload={
            **routed,
            "outcome": "other_blocked",
            "proposedFix": None,
            "patch": None,
            "blockers": {"kind": "other_blocked", "detail": detail},
            "rootCause": {
                "summary": "Analyze session did not complete",
                "ruledOut": [],
                "openQuestions": [detail],
            },
            "localization": loc,
            "confidence": "low",
            "verifyStatus": "skipped",
            "suggestedVerify": routed.get("suggestedVerify")
            or {"steps": [], "executed": False},
        },
    )


def recover_analysis_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep independently valid diagnostic fields; never recover an edit decision."""
    recovered: dict[str, Any] = {}

    def strings(items: Any) -> list[str]:
        return [item for item in items if isinstance(item, str)] if isinstance(items, list) else []

    def validated_list(items: Any, model: Any) -> list[Any]:
        valid = []
        for item in items if isinstance(items, list) else ():
            try:
                valid.append(model.model_validate(item))
            except ValidationError:
                continue
        return valid

    if isinstance(data := payload.get("rootCause"), dict):
        claims: dict[str, Claim] = {}
        for claim in validated_list(data.get("claims"), Claim):
            # 不在这里无条件降级：supported 的真伪由 bind_claims 对着本次实际证据判，
            # 悬空引用由隔离路径判。这里只丢掉指向候选的临时别名。
            claim.evidenceRefs = [ref for ref in claim.evidenceRefs if not ref.startswith("candidate:")]
            claims.setdefault(claim.claimId, claim)
        questions: dict[str, Question] = {}
        for question in validated_list(data.get("questions"), Question):
            if set(question.relatedClaimIds).issubset(claims):
                question.newEvidenceRefs = [ref for ref in question.newEvidenceRefs if not ref.startswith("candidate:")]
                questions.setdefault(question.id, question)
        root = {
            "claims": [claim.model_dump() for claim in claims.values()],
            "questions": [question.model_dump() for question in questions.values()],
            "openQuestions": strings(data.get("openQuestions")),
            "ruledOut": strings(data.get("ruledOut")),
        }
        if isinstance(summary := data.get("summary"), str) and summary.strip():
            root["summary"] = summary
        if any(root.values()):
            recovered["rootCause"] = root
    if isinstance(data := payload.get("localization"), dict):
        candidates = [item.model_dump(exclude_none=True) for item in validated_list(data.get("candidates"), LocCandidate)]
        notes = data.get("notes")
        if candidates or isinstance(notes, str) and notes.strip():
            recovered["localization"] = {"candidates": candidates, "notes": notes if isinstance(notes, str) else None}
    if isinstance(data := payload.get("proposedFix"), dict):
        if isinstance(summary := data.get("summary"), str) and summary.strip():
            recovered["proposedFix"] = ProposedFix(
                summary=summary, steps=strings(data.get("steps")), targetFiles=strings(data.get("targetFiles")),
            ).model_dump()
    if isinstance(data := payload.get("suggestedVerify"), dict):
        steps = strings(data.get("steps"))
        if steps:
            recovered["suggestedVerify"] = SuggestedVerify(steps=steps).model_dump()
    # 不恢复 outcome / confidence / blockers：它们是交付决策，降级构造必须能强制覆盖。
    return recovered


def merge_analysis_fragments(
    fragments: list[dict[str, Any]],
    *,
    notes: Optional[list[str]] = None,
) -> dict[str, Any]:
    """合并多段分析：逐项校验后按 ID 合并，标量先到先得，空值不覆盖。

    - ``candidate:N`` 是片段内下标，合并时改写成合并后列表的下标，不丢引用。
    - 问题的 ``relatedClaimIds`` 在全部片段合并后再校验，允许跨段引用。
    - 同 ID 问题后段 answered/resolved/reopened 视为显式关闭或重开；同 ID 结论
      陈述一致时并证据，陈述冲突时保留前段、降为 unverified 并写入待定问题。
    """
    claims: dict[str, dict[str, Any]] = {}
    questions: dict[str, dict[str, Any]] = {}
    ruled_out: list[str] = []
    open_questions: list[str] = []
    summary = ""
    candidates: list[dict[str, Any]] = []
    candidate_index: dict[tuple[str, str, str], list[int]] = {}
    loc_notes: Optional[str] = None
    fix: dict[str, Any] = {}
    verify_steps: list[str] = []
    scalars: dict[str, Any] = {}
    seen_root = seen_loc = seen_questions = False

    def note(text: str) -> None:
        if notes is not None:
            notes.append(text)

    for fragment in fragments:
        if not isinstance(fragment, dict) or not fragment:
            continue
        index_map: dict[int, int] = {}
        if isinstance(loc := fragment.get("localization"), dict):
            seen_loc = True
            raw_candidates = loc.get("candidates") if isinstance(loc.get("candidates"), list) else []
            valid_position = 0
            for raw in raw_candidates:
                if not isinstance(raw, dict) or not isinstance(raw.get("path"), str) or not raw["path"].strip():
                    continue
                valid_position += 1
                try:
                    LocCandidate.model_validate(raw)
                except ValidationError:
                    continue
                candidate = dict(raw)
                key = (
                    _norm_path(str(candidate.get("repoPath") or ".")),
                    _norm_path(candidate["path"]),
                    str(candidate.get("symbol") or ""),
                )
                slot = None
                for existing in candidate_index.get(key, []):
                    combined = fill_compatible(candidates[existing - 1], candidate)
                    if combined is not None:
                        candidates[existing - 1] = combined
                        slot = existing
                        break
                if slot is None:
                    # 同文件不同范围：两条都留，引用各自指向自己的片段。
                    candidates.append(candidate)
                    slot = len(candidates)
                    candidate_index.setdefault(key, []).append(slot)
                index_map[valid_position] = slot
            if isinstance(loc.get("notes"), str) and loc["notes"].strip() and not loc_notes:
                loc_notes = loc["notes"]

        def remap(refs: list[str]) -> list[str]:
            out: list[str] = []
            for ref in refs:
                if ref.startswith("candidate:"):
                    try:
                        mapped = index_map.get(int(ref.split(":", 1)[1]))
                    except ValueError:
                        mapped = None
                    if mapped is None:
                        continue
                    ref = f"candidate:{mapped}"
                if ref not in out:
                    out.append(ref)
            return out

        if isinstance(data := fragment.get("rootCause"), dict):
            seen_root = True
            for raw in data.get("claims") or [] if isinstance(data.get("claims"), list) else []:
                try:
                    claim = Claim.model_validate(raw).model_dump()
                except ValidationError:
                    continue
                claim["evidenceRefs"] = remap(claim["evidenceRefs"])
                current = claims.get(claim["claimId"])
                if current is None:
                    claims[claim["claimId"]] = claim
                elif current["statement"].strip() == claim["statement"].strip():
                    current["evidenceRefs"] = _unique_strings(current["evidenceRefs"] + claim["evidenceRefs"])
                    current["assumptions"] = _unique_strings(current["assumptions"] + claim["assumptions"])
                    if claim["status"] != "unverified":
                        current["status"] = claim["status"]
                else:
                    current["status"] = "unverified"
                    conflict = (
                        f"Conflicting claim {claim['claimId']} across analysis segments: "
                        f"{current['statement']!r} vs {claim['statement']!r}"
                    )
                    open_questions.append(conflict)
                    note(f"claim {claim['claimId']} conflict kept pending")
            seen_questions = seen_questions or isinstance(data.get("questions"), list)
            raw_questions = data.get("questions") if isinstance(data.get("questions"), list) else []
            deferred = data.get(_DEFERRED_QUESTIONS) if isinstance(data.get(_DEFERRED_QUESTIONS), list) else []
            for raw in [*raw_questions, *deferred]:
                try:
                    question = Question.model_validate(raw).model_dump()
                except ValidationError:
                    continue
                question["newEvidenceRefs"] = remap(question["newEvidenceRefs"])
                current = questions.get(question["id"])
                if current is None or question["status"] in ("answered", "resolved", "reopened"):
                    if current is not None:
                        question["newEvidenceRefs"] = _unique_strings(
                            current["newEvidenceRefs"] + question["newEvidenceRefs"]
                        )
                    questions[question["id"]] = question
                else:
                    current["newEvidenceRefs"] = _unique_strings(
                        current["newEvidenceRefs"] + question["newEvidenceRefs"]
                    )
            if isinstance(data.get("ruledOut"), list):
                ruled_out.extend(data["ruledOut"])
            if isinstance(data.get("openQuestions"), list):
                open_questions.extend(data["openQuestions"])
            if isinstance(text := data.get("summary"), str) and text.strip():
                if not summary:
                    summary = text
                elif text != summary:
                    note("rootCause.summary conflict retained first")
        if isinstance(data := fragment.get("proposedFix"), dict):
            if isinstance(data.get("summary"), str) and data["summary"].strip() and not fix.get("summary"):
                fix["summary"] = data["summary"]
            for key in ("steps", "targetFiles"):
                if isinstance(data.get(key), list):
                    fix[key] = _unique_strings(list(fix.get(key) or []) + data[key])
        if isinstance(data := fragment.get("suggestedVerify"), dict) and isinstance(data.get("steps"), list):
            verify_steps = _unique_strings(verify_steps + data["steps"])
        for key in ("outcome", "confidence", "blockers", "patch"):
            value = fragment.get(key)
            if value in (None, "", [], {}):
                continue
            if key == "confidence" and value not in ("high", "medium", "low"):
                continue
            if key not in scalars:
                scalars[key] = value
            elif scalars[key] != value and key in {"outcome", "confidence"}:
                note(f"{key} conflict retained first")

    merged: dict[str, Any] = dict(scalars)
    if seen_root:
        kept_questions = []
        for question in questions.values():
            if set(question["relatedClaimIds"]).issubset(claims):
                kept_questions.append(question)
            else:
                note(f"isolated question {question['id']}: unknown relatedClaimIds")
        closed = {q["reason"] for q in kept_questions if q["status"] in ("answered", "resolved")}
        root: dict[str, Any] = {
            "claims": list(claims.values()),
            "questions": kept_questions if seen_questions else None,
            "ruledOut": _unique_strings(ruled_out),
            "openQuestions": [q for q in _unique_strings(open_questions) if q not in closed],
        }
        if summary:
            root["summary"] = summary
        merged["rootCause"] = root
    if seen_loc:
        merged["localization"] = {"candidates": candidates, "notes": loc_notes}
    if fix.get("summary"):
        merged["proposedFix"] = {"steps": [], "targetFiles": [], **fix}
    if verify_steps:
        merged["suggestedVerify"] = {"steps": verify_steps, "executed": False}
    return merged


def _unique_strings(items: list[Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def missing_analysis_quality_fields(payload: dict[str, Any]) -> list[str]:
    """本地可判定的格式缺口；能补齐时不必再发模型。"""
    missing: list[str] = []
    root = payload.get("rootCause")
    if not isinstance(root, dict):
        missing.append("rootCause")
        return missing
    if not isinstance(root.get("claims"), list):
        missing.append("rootCause.claims")
    if root.get("questions") is not None and not isinstance(root.get("questions"), list):
        missing.append("rootCause.questions")
    return missing


def _unsupported_schema(error: Exception) -> bool:
    message = str(error).lower()
    return any(label in message for label in ("output_format", "json-schema", "json schema")) and any(
        word in message for word in ("unsupported", "not supported", "unknown", "unexpected keyword", "invalid")
    )


def run_claude_analyze(req: AnalyzeRequest) -> AnalyzeResult:
    """Read-only Claude Agent SDK session → structured ticket analysis fields."""
    if not has_credentials():
        return _blocked_analyze(
            req,
            "no credentials in env (ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN, "
            "or platform-injected OPENAI_API_KEY)",
        )
    if req.structured_output and not analyze_schema_enabled():
        req = replace(req, structured_output=False)

    try:
        import anyio
        from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
    except ImportError as err:
        return _blocked_analyze(req, f"claude-agent-sdk not installed ({err})")

    investigation = _select_investigation(req)
    upstream = {ref["evidenceId"]: ref for ref in investigation.get("verifiedReferences", [])}
    prompt_packet, deferred = prompt_investigation(investigation)
    prompt = _build_prompt(req, investigation=prompt_packet)
    evidence_name = "bugfix-evidence"
    while evidence_name in req.project_mcp.servers:
        evidence_name += "-internal"
    evidence_tool = f"mcp__{evidence_name}__get"
    if deferred:
        prompt += f"Use {evidence_tool} by evidence ID to retrieve only a needed deferred quotation.\n"
    tools = AnalysisTools(
        req.work_dir,
        source_digest=req.source_digest,
        graph_root=req.codegraph.mcp_default_root() if req.codegraph else None,
        full_read_paths=[*(str(skill.skill_md) for skill in req.injected_skills), *(req.ticket.attachmentRefs or [])],
        upstream_references=list(upstream.values()),
        upstream_searches=req.upstream_searches,
        prefer_codegraph=bool(req.codegraph and req.codegraph.ready),
    )
    tools.usage.reusedReferences = len(investigation.get("verifiedReferences", []))
    model = model_from_env(req.model)
    if req.injected_skills:
        system_prompt = _SYSTEM_PROMPT + analyze_skills_addon(req.injected_skills)
    else:
        system_prompt = _SYSTEM_PROMPT + skills_system_addon(
            (
                "hierarchical-localization",
                "systematic-debugging",
                "test-triage",
                "typescript-null-safety",
                "vue-debug",
                "electron-process-boundary",
                "monorepo-workspace",
            )
        )
    system_prompt += repair_skill_addon(req.repair_skill, shell=not req.apply_fix)
    if req.project_mcp.full_access:
        system_prompt += "\nUse available project MCP tools and Claude Code plugins when relevant. Use these integrations for read-only investigation."
    budget = req.turn_budget or TicketTurnBudget()
    max_turns = min(resolve_analyze_max_turns(req.max_turns), _analysis_turns(req))
    # 请求帽与整票 ticketLimit 分列：压低 BUGFIX_ANALYZE_MAX_TURNS 时报告别误读成"没压住"。
    if req.max_turns is not None:
        cap_source = "request"
    elif (os.environ.get("BUGFIX_ANALYZE_MAX_TURNS") or "").strip().isdigit():
        cap_source = "env:BUGFIX_ANALYZE_MAX_TURNS"
    else:
        cap_source = "default"
    budget.stamp_request_cap(max_turns, source=cap_source)
    if not budget.can_start:
        return _blocked_analyze(req, "ticket SDK turn budget exhausted")

    option_notes: list[str] = []
    tool_history = req.tool_history
    project = req.project_mcp
    native_schema = req.structured_output
    schema_exhausted = False
    if req.shell_checks is not None:
        req.shell_checks.invalidate = tools.invalidate_search_scopes
    if req.repair_skill:
        tools.skill_dir = req.repair_skill.skill_md.parent if req.repair_skill.skill_md else None
        tools.native_skill = True

    def _make_options(
        *,
        resume: str | None = None,
        turns: Optional[int] = None,
        allow_resume: bool = True,
        output_only: bool = False,
    ) -> tuple[Any, str | None, int]:
        requested = turns if turns is not None else max_turns
        # 主调用按设计表预留收尾；只输出收尾用 plan_closing。改码在预算外。
        if output_only:
            grant = budget.plan_closing(requested)
            stage = "closing"
        else:
            grant = budget.plan_main(requested, reserve_closing=True)
            stage = "analysis" if grant.action == "main" else "closing"
        offered = budget.offer_grant(grant, stage=stage)
        shell = req.repair_skill is not None and not req.apply_fix and not output_only
        integrations, extra_tools = skill_options(
            project, req.work_dir, req.repair_skill, shell=shell,
            codegraph=req.codegraph, checks=req.shell_checks,
        )
        kwargs: dict[str, Any] = {
            "cwd": req.work_dir,
            "system_prompt": system_prompt,
            "allowed_tools": [*analyze_allowed_tools(req.codegraph), *project.allowed_tools(), *extra_tools],
            "disallowed_tools": [tool for tool in DISALLOWED_TOOLS if tool != "Bash" or not shell],
            "permission_mode": "dontAsk",
            "max_turns": offered,
            "model": model,
        }
        kwargs.update(integrations)
        if deferred and not output_only:
            kwargs["mcp_servers"] = {**kwargs["mcp_servers"], evidence_name: evidence_server(evidence_name, upstream)}
            kwargs["allowed_tools"].append(evidence_tool)
        # CLI 原生 --json-schema：在生成阶段就把结构约束住，比事后校验省一轮。
        # output_only 轮是收尾/补救指令，同样要求返回同一份结构。
        if native_schema:
            kwargs["output_format"] = {
                "type": "json_schema",
                "schema": analysis_output_schema(req.ticket.defectId),
            }
        if hooks := tools.hooks(output_only=output_only):
            kwargs.setdefault("hooks", {}).setdefault("PreToolUse", []).extend(hooks)
        if req.codegraph and req.codegraph.ready and not output_only and (hooks := tools.graph_hooks()):
            kwargs.setdefault("hooks", {}).setdefault("PostToolUse", []).extend(hooks)
        kwargs.update(recorder.sdk_options(ClaudeAgentOptions))
        resume_id = resume if resume is not None else req.resume_session_id
        if resume_id and allow_resume:
            kwargs["resume"] = resume_id
        # 平台注入 OPENAI_*、SDK 只认 ANTHROPIC_*，在 spawn 时按次覆盖。
        # 同时补 cli_path（包里不带 356 MB 的 claude.exe）。
        kwargs = sdk_options_env(kwargs)
        try:
            return ClaudeAgentOptions(**kwargs), kwargs.get("resume"), offered
        except TypeError:
            if "resume" not in kwargs:
                raise
            option_notes.append("resume unsupported, starting new session")
            kwargs.pop("resume", None)
            try:
                return ClaudeAgentOptions(**kwargs), kwargs.get("resume"), offered
            except TypeError:
                # 老版本 SDK 不认 cli_path；去掉后走它自己的 CLI 查找。
                kwargs.pop("cli_path", None)
                return ClaudeAgentOptions(**kwargs), kwargs.get("resume"), offered

    texts: list[str] = []
    result_text = ""
    structured: Any = None
    session_id: str | None = None
    budget_stop = False
    ticket_ids = [req.ticket.defectId]
    recorder = open_recorder(
        req.artifact_dir,
        f"agent3-{req.ticket.defectId}",
        tag="[agent3]",
    )
    responses: list[dict[str, Any]] = []
    saved_responses = 0
    raw_archive_error: str | None = None
    raw_path = (
        Path(req.artifact_dir) / ".bugfix" / "analysis-responses" / f"{uuid4().hex}.json"
        if req.artifact_dir else None
    )

    def save_responses() -> None:
        nonlocal saved_responses, raw_archive_error
        if raw_path is None or len(responses) == saved_responses:
            return
        try:
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = raw_path.with_suffix(".tmp")
            temporary.write_text(json.dumps({
                "defectId": req.ticket.defectId, "responses": responses,
            }, ensure_ascii=False, default=str), encoding="utf-8")
            temporary.replace(raw_path)
            saved_responses = len(responses)
            raw_archive_error = None
        except OSError as err:
            recorder.error(err)
            raw_archive_error = f"raw analysis archive failed: {err}"

    def finish(result: AnalyzeResult) -> AnalyzeResult:
        save_responses()
        if result.source == "sdk_fallback":
            result.session_id = session_id
            fragments: list[dict[str, Any]] = []
            for response in responses:
                for raw in (response.get("structured_output"), response.get("text")):
                    fragments.extend(raw_analysis_fragments(raw, req.ticket.defectId))
            recovered = merge_analysis_fragments(fragments)
            if loc := recovered.pop("localization", None):
                loc["candidates"] = [candidate for _, candidate in _sanitize_candidates(
                    req.work_dir, loc.get("candidates") or [], req.architecture
                )]
                if loc["candidates"] or loc.get("notes"):
                    result.payload["localization"] = loc
            if root := recovered.pop("rootCause", None):
                if root.get("summary"):
                    root["summary"] = "[Incomplete] " + root["summary"].removeprefix("[Incomplete] ")
                else:
                    root["summary"] = result.payload["rootCause"]["summary"]
                questions = list(root.get("openQuestions") or [])
                questions.append(
                    "Analysis output was incomplete or invalid; review the retained evidence before editing."
                )
                root["openQuestions"] = _unique_strings(questions)
                if not root.get("questions"):
                    root["questions"] = None
                result.payload["rootCause"] = root
            # 降级只保留诊断建议；outcome / confidence / blockers / patch 由阻断构造锁定。
            for key in _DEGRADED_DIAGNOSTIC_FIELDS:
                if recovered.get(key) not in (None, "", [], {}):
                    result.payload[key] = recovered[key]
            if saved_responses and raw_path is not None:
                result.detail = f"{result.detail}; original analysis: {raw_path}"
            loc = dict(result.payload.get("localization") or {})
            candidates = list(loc.get("candidates") or [])
            for path, ranges in tools.graph_ranges.items():
                if not path.is_relative_to(tools.work_dir) or not ranges:
                    continue
                candidate = {
                    "path": path.relative_to(tools.work_dir).as_posix(),
                    "snippet": "\n".join(ranges[0][1]),
                    "source": "codegraph",
                }
                if tools.is_graph_quote(candidate):
                    candidate["snippetSource"] = "verified_codegraph"
                    candidates.append(candidate)
            loc["candidates"] = candidates
            result.payload["localization"] = loc
        if raw_archive_error:
            result.detail = "; ".join(filter(None, (result.detail, raw_archive_error)))
        result.read_paths = sorted(tools.read_paths)
        skill_paths = [
            str(path) for skill in req.injected_skills
            if str(path := skill.skill_md.resolve()) in tools.read_paths
        ]
        if req.repair_skill and req.repair_skill.skill_md is not None:
            repair_path = str(req.repair_skill.skill_md.resolve())
            if repair_path in tools.read_paths:
                skill_paths.append(repair_path)
            # 默认：Skill 经 add_dirs 挂载即算可达（既有测试 readCalls=0）。
            # 严格模式 BUGFIX_STRICT_SKILL_READ=1 才要求轨迹里出现 Read（S11）。
            strict = (os.environ.get("BUGFIX_STRICT_SKILL_READ") or "").strip().lower() in {
                "1", "true", "yes", "on",
            }
            result.skill_load_required = strict
        result.skill_reads = sorted(dict.fromkeys(skill_paths))
        result.usage = tools.usage
        if tool_history and tool_history.sessionId == result.session_id:
            result.tool_history = tool_history
        recorder.close()
        return result

    async def _messages(prompt_text: str, query_options: tuple[Any, str | None, int]):
        nonlocal tool_history
        opts, resumed_session, offered = query_options
        reported = None
        startup = True
        tools.begin_query(resumed_session, tool_history)
        tools.usage.sdkCalls += 1
        try:
            async for message in query(prompt=prompt_text, options=opts):
                startup = False
                if isinstance(message, ResultMessage) or type(message).__name__ == "AssistantMessage":
                    text = message_text(message)
                    structured_output = getattr(message, "structured_output", None)
                    if text.strip() or structured_output is not None:
                        responses.append({"text": text, "structured_output": structured_output})
                recorder.message(message)
                tools.observe(message)
                if isinstance(message, ResultMessage):
                    reported = getattr(message, "num_turns", None)
                    tools.observe_result(message)
                    if result_session := getattr(message, "session_id", None):
                        tool_history = tools.history(result_session)
                yield message
        except Exception as err:
            if startup and (_unsupported_schema(err) or project.full_access and optional_startup_failure(err)):
                reported = 0
            raise
        finally:
            tools.finish_query()
            budget.charge(offered, reported)

    async def _drive(prompt_text: str, opts: tuple[Any, str | None, int], phase: str = "analysis") -> None:
        nonlocal result_text, structured, session_id, budget_stop, schema_exhausted
        recorder.begin(phase, prompt_text, tickets=ticket_ids)
        terminal_error: str | None = None
        async for message in _messages(prompt_text, opts):
            text = message_text(message)
            if text.strip():
                texts.append(text)
            if not isinstance(message, ResultMessage):
                continue
            session_id = getattr(message, "session_id", None) or session_id
            structured = message.structured_output
            result_text = message.result or ""
            if budget_exhausted(message):
                budget_stop = True
                continue
            if getattr(message, "subtype", None) == "error_max_structured_output_retries":
                schema_exhausted = True
                continue
            if message.is_error and terminal_error is None:
                terminal_error = "; ".join(message.errors or []) or message.result or "analyze SDK error"
        # Let the SDK close its transport on the same event loop before surfacing a result error.
        if terminal_error is not None:
            raise RuntimeError(terminal_error)

    try:
        anyio.run(_drive, prompt, _make_options())
    except Exception as err:  # noqa: BLE001
        recorder.error(err)
        from bugfix_platform.sdk.runtime_profile import modality_error
        if modality_error(str(err)):
            return finish(_blocked_analyze(req, "model modality configuration mismatch; image not analyzed; " + str(err)))
        schema_unsupported = native_schema and _unsupported_schema(err)
        optional_failed = project.full_access and session_id is None and optional_startup_failure(err)
        if (schema_unsupported or optional_failed or req.resume_session_id) and not budget_stop and budget.can_start:
            if schema_unsupported:
                native_schema = False
                option_notes.append("native JSON schema unavailable; using text JSON")
            if optional_failed:
                project = ProjectMcp()
                option_notes.append(f"optional Claude Code integrations unavailable: {err}")
            if not schema_unsupported and not optional_failed:
                option_notes.append(f"session inaccessible: {err}; starting new session")
            try:
                anyio.run(_drive, prompt, _make_options(allow_resume=schema_unsupported), "analysis retry")
            except Exception as err2:  # noqa: BLE001
                recorder.error(err2)
                if not budget_stop:
                    return finish(_blocked_analyze(req, f"sdk analyze failed: {err2}"))
        elif not budget_stop:
            return finish(_blocked_analyze(req, f"sdk analyze failed: {err}"))

    if schema_exhausted:
        native_schema = False
        option_notes.append("native JSON schema retries exhausted; using text JSON")
    save_responses()
    reject_notes: list[str] = []
    parsed = _parse_session_json(
        structured, texts + [result_text], reject_notes,
        upstream_ids=upstream.keys(), expected_id=req.ticket.defectId,
    )
    # 本地先补齐格式缺口；仍缺且有余额时，salvage / quality repair 合并为最多一次只输出收尾。
    closing_done = False
    gaps = missing_analysis_quality_fields(parsed or {})
    need_closing = parsed is None or bool(gaps)
    if need_closing and parsed is not None and not gaps:
        need_closing = False
    if parsed is not None and gaps:
        # 能从已合并片段本地补 claims/questions 空壳时不发模型。
        root = dict(parsed.get("rootCause") or {})
        if "rootCause.claims" in gaps:
            root.setdefault("claims", [])
        if "rootCause.questions" in gaps:
            root["questions"] = [] if root.get("questions") is not None else None
        parsed = {**parsed, "rootCause": root}
        gaps = missing_analysis_quality_fields(parsed)
        if not gaps:
            option_notes.append("quality fields filled locally; skipped model repair")
            need_closing = False
    if need_closing and session_id and budget.can_start and not closing_done:
        salvage_texts: list[str] = []
        prompt = _SALVAGE_PROMPT
        if parsed is not None and gaps:
            prompt = (
                "Return the same analysis with only the missing fields filled. "
                f"Missing: {', '.join(gaps)}. Do not invent certainty. "
                "Preserve ruledOut, openQuestions, claims, and candidates already known. "
                + json.dumps(parsed, ensure_ascii=False)
            )
            option_notes.append("single closing repair for missing quality fields")
        else:
            option_notes.append("single closing salvage after unusable first response")

        async def _closing() -> None:
            nonlocal structured, result_text, session_id
            recorder.begin("analysis closing", prompt, tickets=ticket_ids)
            terminal_error: str | None = None
            async for message in _messages(
                prompt, _make_options(resume=session_id, turns=2, output_only=True),
            ):
                text = message_text(message)
                if text.strip():
                    salvage_texts.append(text)
                if not isinstance(message, ResultMessage):
                    continue
                session_id = getattr(message, "session_id", None) or session_id
                structured = message.structured_output
                result_text = message.result or ""
                if message.is_error and terminal_error is None and not budget_exhausted(message):
                    terminal_error = "; ".join(message.errors or []) or message.result or "analyze closing error"
            if terminal_error is not None:
                raise RuntimeError(terminal_error)

        try:
            anyio.run(_closing)
            closing_done = True
        except Exception as err:  # noqa: BLE001
            recorder.error(err)
        retry_notes: list[str] = []
        closed = _parse_session_json(
            structured, texts + salvage_texts + [result_text], retry_notes,
            upstream_ids=upstream.keys(), expected_id=req.ticket.defectId,
        )
        reject_notes = retry_notes or reject_notes
        if closed is not None and parsed is not None:
            parsed = merge_analysis_fragments([parsed, closed], notes=reject_notes)
        elif closed is not None:
            parsed = closed

    if parsed is None:
        detail = "sdk returned no parseable JSON analysis"
        if schema_exhausted:
            detail += " after native schema retries and format recovery"
        if reject_notes:
            unique = list(dict.fromkeys(reject_notes))
            detail = "sdk analysis unusable: " + "; ".join(unique[:2])
        if not budget.can_start:
            detail += "; ticket SDK turn budget exhausted"
        return finish(_blocked_analyze(req, detail))

    gaps = missing_analysis_quality_fields(parsed)
    if gaps:
        return finish(_blocked_analyze(
            req, "analysis incomplete: missing " + ", ".join(gaps) + (
                " after closing repair" if closing_done else ""
            ),
        ))

    try:
        merged = _merge_with_routed(
            req.routed,
            parsed,
            work_dir=req.work_dir,
            architecture=req.architecture,
            apply_fix=req.apply_fix,
            upstream=upstream,
        )
    except (ValueError, TypeError, AttributeError) as err:
        return finish(_blocked_analyze(req, f"invalid analysis fields during merge: {err}"))
    # 结构由 CLI --json-schema 在生成阶段保证；这里只做程序侧填充后的最终核对，
    # 留痕便于发现「schema 放行但契约仍拒绝」的偏差，不再回灌模型。
    if remaining := _contract_violations(req, merged):
        return finish(_blocked_analyze(req, "contract violations: " + "; ".join(remaining[:2])))
    for candidate in (merged.get("localization") or {}).get("candidates") or []:
        if tools.is_graph_quote(candidate):
            candidate.update(source="codegraph", snippetSource="verified_codegraph")
    detail_bits = []
    if budget_stop:
        detail_bits.append("partial=true; reason=max_turns")
    detail_bits.extend(option_notes)
    detail = "; ".join(detail_bits) or None
    return finish(AnalyzeResult(
        ok=True, payload=merged, source="sdk", detail=detail, session_id=session_id,
    ))


def analyze_schema_enabled() -> bool:
    """``BUGFIX_ANALYZE_SCHEMA=0`` 可关掉 CLI 结构化输出回退到纯文本解析。"""
    return (os.environ.get("BUGFIX_ANALYZE_SCHEMA") or "1").strip().lower() not in (
        "0", "false", "no", "off", "disable", "disabled",
    )


def _contract_violations(req: AnalyzeRequest, payload: dict[str, Any]) -> list[str]:
    """用下游同一张契约预检分析产出，返回人类可读的违规项。

    直接复用 ``TicketReport`` 而不是另写一套规则：下游 ``_coerce_ticket_entry``
    用的就是它，两边一旦分叉就会出现「这里放行、那里拒绝」。补齐必填的
    ``defectId`` 后其余字段走默认值，所以只在产出真的不合法时才报。
    """
    from pydantic import ValidationError

    from bugfix_contracts.analysis_report import TicketReport

    probe = {**payload, "defectId": req.ticket.defectId}
    try:
        TicketReport.model_validate(probe)
    except ValidationError as err:
        out: list[str] = []
        for item in err.errors()[:6]:
            loc = ".".join(str(x) for x in item.get("loc") or ()) or "<root>"
            out.append(f"{loc}: {item.get('msg')}")
        return out
    return []


# 模型只负责这几个字段；其余（attemptId / baselineShas / patch / analysisUsage…）
# 由程序填充，放进 schema 只会让模型去编造。
_ANALYSIS_OUTPUT_FIELDS = (
    "outcome", "rootCause", "proposedFix", "localization",
    "blockers", "confidence", "suggestedVerify",
)


def analysis_output_schema(defect_id: str | None = None) -> dict[str, Any]:
    """给 CLI ``--json-schema`` 用的精简 schema。

    相比 ``TicketReport.model_json_schema()``（21 个属性、12 KB），这里只留模型
    该产出的 7 个字段，并按引用关系剪掉用不到的 ``$defs``（ticket 切片、patch、
    usage 等都由程序填充）。

    这是**结构性**约束，不是穷举：模型在生成阶段就被 schema 限制住，
    不会再出现 ``ruledOut`` 写成对象这类「合法 JSON、不合契约」的情况。
    """
    from bugfix_contracts.analysis_report import TicketReport

    full = TicketReport.model_json_schema()
    all_defs = dict(full.get("$defs") or {})
    properties = {k: full["properties"][k] for k in _ANALYSIS_OUTPUT_FIELDS if k in full["properties"]}
    required = ["outcome"]
    if "rootCause" in properties:
        required.append("rootCause")
    if defect_id is not None:
        properties = {"defectId": {"type": "string", "const": defect_id}, **properties}
        required.insert(0, "defectId")

    used: set[str] = set()

    def collect(node: Any) -> None:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str):
                used.add(ref.rsplit("/", 1)[-1])
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(properties)
    # $defs 之间还会互相引用（RootCause → Claim / Question），递归收集到不动点。
    while True:
        before = len(used)
        for name in list(used):
            if name in all_defs:
                collect(all_defs[name])
        if len(used) == before:
            break
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "$defs": {name: all_defs[name] for name in sorted(used) if name in all_defs},
    }


def parse_analyze_payload(
    raw: Any,
    notes: Optional[list[str]] = None,
    *,
    upstream_ids: Collection[str] = (),
    expected_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """解析一份模型输出；失败返回 ``None``，并把原因追加到 ``notes``。

    失败分两类，**必须区分开**，否则日志会误导：

    - ``不是 JSON``：模型根本没按格式输出
    - ``JSON 合法但不合契约``：``normalize_root()`` 抛的
      ``duplicate claimId`` / ``question references unknown claim`` /
      ``Claim`` 的 ValidationError

    第二类以前和第一类一样报 ``no parseable JSON``，实际是结构违规 ——
    查日志时会往"模型没输出 JSON"这个错误方向走。领域校验改为逐字段隔离：
    重复 claimId、悬空引用只丢掉坏项，不整票作废。
    """
    fragments = parse_analyze_fragments(raw, notes, upstream_ids=upstream_ids, expected_id=expected_id)
    return _combine_fragments(fragments, notes)


def _combine_fragments(fragments: list[dict[str, Any]], notes: Optional[list[str]]) -> Optional[dict[str, Any]]:
    if not fragments:
        return None
    if len(fragments) > 1:
        return merge_analysis_fragments(fragments, notes=notes) or None
    fragment = fragments[0]
    root = fragment.get("rootCause")
    if isinstance(root, dict) and _DEFERRED_QUESTIONS in root:
        root = dict(root)
        for question in root.pop(_DEFERRED_QUESTIONS):
            if notes is not None:
                notes.append(f"isolated question {question.get('id')}: unknown relatedClaimIds")
        fragment = {**fragment, "rootCause": root}
    return fragment


def parse_analyze_fragments(
    raw: Any,
    notes: Optional[list[str]] = None,
    *,
    upstream_ids: Collection[str] = (),
    expected_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """按出现顺序返回一份输出里全部可用的分析片段（完整对象 + 尾部局部）。"""
    from bugfix_platform.sdk.parse import extract_json_objects

    fragments: list[dict[str, Any]] = []
    last_err: str | None = None
    for item in extract_json_objects(raw):
        if _foreign_defect(item.value, expected_id):
            if notes is not None:
                notes.append(f"isolated analysis object for defectId {item.value.get('defectId')!r}")
            continue
        try:
            normalized = _normalize_payload(item.value, upstream_ids, notes=notes)
        except (ValueError, TypeError, AttributeError) as err:
            last_err = f"{type(err).__name__}: {err}"
            continue
        if not normalized:
            continue
        if item.partial and notes is not None:
            notes.append("partial JSON: kept complete top-level fields")
            if item.trailing_clue:
                notes.append(f"trailing clue retained ({item.trailing_clue[:80]})")
        fragments.append(normalized)
    if not fragments and notes is not None and last_err:
        notes.append(f"parsed JSON rejected by contract ({last_err.splitlines()[0][:160]})")
    return fragments


def raw_analysis_fragments(raw: Any, expected_id: Optional[str] = None) -> list[dict[str, Any]]:
    """降级路径用：不过契约，只枚举并排除他票对象，字段由合并逐项校验。"""
    from bugfix_platform.sdk.parse import extract_json_objects

    return [
        isolate_bad_candidates(item.value) for item in extract_json_objects(raw)
        if not _foreign_defect(item.value, expected_id)
    ]


def isolate_bad_candidates(data: dict[str, Any], notes: Optional[list[str]] = None) -> dict[str, Any]:
    """先隔离无路径/非对象候选，再把 ``candidate:N`` 从原下标改写到隔离后的下标。

    指向被隔离候选的引用直接去掉；因此丢了引用的 supported 结论降为 unverified。
    """
    loc = data.get("localization")
    raw_candidates = loc.get("candidates") if isinstance(loc, dict) else None
    if not isinstance(raw_candidates, list):
        return data
    index_map: dict[int, int] = {}
    kept: list[dict[str, Any]] = []
    for position, item in enumerate(raw_candidates, 1):
        if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
            kept.append(item)
            index_map[position] = len(kept)
        elif notes is not None:
            label = "non-object" if not isinstance(item, dict) else "pathless"
            notes.append(f"isolated {label} localization candidate[{position - 1}]")
    if len(kept) == len(raw_candidates):
        return data

    def remap(refs: Any) -> tuple[Any, bool]:
        if not isinstance(refs, list):
            return refs, False
        out: list[Any] = []
        for ref in refs:
            if isinstance(ref, str) and ref.startswith("candidate:"):
                try:
                    mapped = index_map.get(int(ref.split(":", 1)[1]))
                except ValueError:
                    mapped = None
                if mapped is None:
                    continue
                ref = f"candidate:{mapped}"
            out.append(ref)
        return out, len(out) < len(refs)

    result = {**data, "localization": {**loc, "candidates": kept}}
    root = data.get("rootCause")
    if isinstance(root, dict):
        root = dict(root)
        if isinstance(root.get("claims"), list):
            claims = []
            for claim in root["claims"]:
                if isinstance(claim, dict):
                    claim = dict(claim)
                    claim["evidenceRefs"], dropped = remap(claim.get("evidenceRefs"))
                    if claim.get("evidenceRefs") is None:
                        claim.pop("evidenceRefs")
                    if dropped and claim.get("status") == "supported":
                        claim["status"] = "unverified"
                claims.append(claim)
            root["claims"] = claims
        if isinstance(root.get("questions"), list):
            questions = []
            for question in root["questions"]:
                if isinstance(question, dict):
                    question = dict(question)
                    question["newEvidenceRefs"], _ = remap(question.get("newEvidenceRefs"))
                    if question.get("newEvidenceRefs") is None:
                        question.pop("newEvidenceRefs")
                questions.append(question)
            root["questions"] = questions
        result["rootCause"] = root
    return result


def _foreign_defect(value: Any, expected_id: Optional[str]) -> bool:
    if not expected_id or not isinstance(value, dict):
        return False
    declared = value.get("defectId")
    return declared is not None and str(declared).strip() != expected_id


def _parse_session_json(
    structured: Any,
    texts: list[str],
    notes: Optional[list[str]] = None,
    *,
    upstream_ids: Collection[str] = (),
    expected_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    fragments: list[dict[str, Any]] = []
    for raw in (structured, *texts):
        fragments.extend(parse_analyze_fragments(raw, notes, upstream_ids=upstream_ids, expected_id=expected_id))
    return _combine_fragments(fragments, notes)


def _normalize_payload(
    data: dict[str, Any],
    upstream_ids: Collection[str] = (),
    *,
    notes: Optional[list[str]] = None,
) -> dict[str, Any]:
    data = isolate_bad_candidates(data, notes)
    out: dict[str, Any] = {}
    if "outcome" in data and isinstance(data["outcome"], str):
        out["outcome"] = data["outcome"]
    if isinstance(data.get("rootCause"), dict):
        from bugfix_contracts.analysis_report import normalize_root

        root = dict(data["rootCause"])
        candidates = (data.get("localization") or {}).get("candidates") or []
        allowed_refs = {f"candidate:{i}" for i in range(1, len(candidates) + 1)}
        allowed_refs.update(upstream_ids)
        allowed_refs.update(str(c["path"]) for c in candidates)
        claims = []
        seen_ids: set[str] = set()
        for original in root.get("claims") or []:
            if not isinstance(original, dict):
                if notes is not None:
                    notes.append("isolated non-object claim")
                continue
            claim = dict(original)
            claim_id = claim.get("claimId")
            if not isinstance(claim_id, str) or not claim_id:
                if notes is not None:
                    notes.append("isolated claim without claimId")
                continue
            if claim_id in seen_ids:
                if notes is not None:
                    notes.append(f"isolated duplicate claimId:{claim_id}")
                continue
            refs = claim.get("evidenceRefs") or []
            if claim.get("status") == "supported" and not all(
                str(ref).split(":", 1)[0] in allowed_refs or str(ref) in allowed_refs for ref in refs
            ):
                claim["status"] = "unverified"
                if notes is not None and refs:
                    notes.append(f"claim {claim_id}: dangling evidenceRefs coerced to unverified")
            try:
                Claim.model_validate(claim)
            except Exception as err:  # noqa: BLE001
                if notes is not None:
                    notes.append(f"isolated invalid claim {claim_id}: {type(err).__name__}")
                continue
            seen_ids.add(claim_id)
            claims.append(claim)
        if "claims" in root or claims:
            root["claims"] = claims
        preserved_open = [
            item for item in (root.get("openQuestions") or []) if isinstance(item, str) and item.strip()
        ]
        deferred_questions: list[dict[str, Any]] = []
        if root.get("questions") is not None:
            kept_questions = []
            for raw_q in root.get("questions") or []:
                if not isinstance(raw_q, dict):
                    continue
                try:
                    question = Question.model_validate(raw_q)
                except Exception as err:  # noqa: BLE001
                    if notes is not None:
                        notes.append(f"isolated invalid question: {type(err).__name__}")
                    continue
                if not set(question.relatedClaimIds).issubset(seen_ids):
                    # 可能引用别段的结论：留到合并后再判，单段时由 _finalize_fragment 隔离。
                    deferred_questions.append(question.model_dump())
                    continue
                kept_questions.append(question.model_dump())
            root["questions"] = kept_questions
        out["rootCause"] = normalize_root(root)
        # normalize_root 会用 questions 重写 openQuestions；片段里仅有字符串问题时要保留。
        if preserved_open:
            out["rootCause"]["openQuestions"] = _unique_strings(
                list(out["rootCause"].get("openQuestions") or []) + preserved_open
            )
        if deferred_questions:
            out["rootCause"][_DEFERRED_QUESTIONS] = deferred_questions
    if isinstance(data.get("proposedFix"), dict):
        out["proposedFix"] = data["proposedFix"]
    if isinstance(data.get("localization"), dict):
        loc = dict(data["localization"])
        raw_candidates = loc.get("candidates")
        if isinstance(raw_candidates, list):
            kept = []
            for index, item in enumerate(raw_candidates):
                if not isinstance(item, dict):
                    if notes is not None:
                        notes.append(f"isolated non-object localization candidate[{index}]")
                    continue
                path = item.get("path")
                if not isinstance(path, str) or not path.strip():
                    if notes is not None:
                        notes.append(f"isolated localization candidate[{index}] without path")
                    continue
                kept.append(item)
            loc["candidates"] = kept
        out["localization"] = loc
    if isinstance(data.get("blockers"), dict) or data.get("blockers") is None:
        if "blockers" in data:
            out["blockers"] = data["blockers"]
    if data.get("confidence") in ("high", "medium", "low"):
        out["confidence"] = data["confidence"]
    elif "confidence" in data and data.get("confidence") is not None and notes is not None:
        notes.append("isolated illegal confidence")
    if isinstance(data.get("suggestedVerify"), dict):
        out["suggestedVerify"] = data["suggestedVerify"]
    if isinstance(data.get("patch"), dict) or data.get("patch") is None:
        if "patch" in data:
            out["patch"] = data["patch"]
    return out


def _norm_path(path: str) -> str:
    return str(path or "").replace("\\", "/").strip("/")


def _work_rel(candidate: dict[str, Any]) -> str:
    repo = candidate.get("repoPath") or "."
    path = _norm_path(str(candidate.get("path") or ""))
    if repo in (".", ""):
        return path
    return f"{_norm_path(str(repo))}/{path}" if path else _norm_path(str(repo))


def _is_catalog_path(rel: str, architecture: Optional[dict[str, Any]]) -> bool:
    if not architecture:
        return False
    path = _norm_path(rel)
    for mod in architecture.get("modules") or []:
        if not isinstance(mod, dict):
            continue
        if (mod.get("role") or "") not in _CATALOG_ROLES:
            continue
        if _norm_path(str(mod.get("path") or "")) == path:
            return True
    return False


def _candidate_exists(work_dir: str, candidate: dict[str, Any]) -> bool:
    repo = candidate.get("repoPath") or "."
    rel = Path(str(candidate.get("path") or ""))
    root = Path(work_dir)
    abs_path = root / repo / rel if repo not in (".", "") else root / rel
    try:
        return abs_path.resolve().is_file()
    except OSError:
        return False


def _sanitize_candidates(
    work_dir: Optional[str],
    candidates: list[Any],
    architecture: Optional[dict[str, Any]],
) -> list[tuple[int, dict[str, Any]]]:
    kept: list[tuple[int, dict[str, Any]]] = []
    for index, cand in enumerate(candidates, 1):
        if not isinstance(cand, dict) or not cand.get("path"):
            continue
        if not work_dir:
            kept.append((index, cand))
            continue
        rel = _work_rel(cand)
        if not _candidate_exists(work_dir, cand):
            continue
        candidate = dict(cand)
        if _is_catalog_path(rel, architecture):
            candidate["why"] = " ".join(filter(None, [candidate.get("why"), "Routing or host file. Confirm evidence of executable behavior here."]))
        if candidate.get("snippetSource") == "verified_codegraph":
            candidate.pop("snippetSource")
        kept.append((index, _with_live_snippet(work_dir, candidate)))
    return kept


def _remap_candidate_refs(
    root: dict[str, Any], kept: list[tuple[int, dict[str, Any]]],
) -> dict[str, Any]:
    positions = {f"candidate:{original}": f"candidate:{new}" for new, (original, _) in enumerate(kept, 1)}
    updated = dict(root)
    for field, refs in (("claims", "evidenceRefs"), ("questions", "newEvidenceRefs")):
        if isinstance(items := updated.get(field), list):
            updated[field] = [
                {**item, refs: [
                    positions.get(ref, "removed-" + ref)
                    if isinstance(ref, str) and ref.startswith("candidate:") else ref
                    for ref in item.get(refs) or []
                ]}
                for item in items if isinstance(item, dict)
            ]
    return updated


def _with_live_snippet(work_dir: str, cand: dict[str, Any]) -> dict[str, Any]:
    out = dict(cand)
    if out.get("snippetSource") == "verified_agent2":
        return out
    cited = str(out.get("snippet") or out.get("excerpt") or "").strip()
    if cited:
        out["snippet"] = cited
        return out
    path = _candidate_path(work_dir, out)
    if path is None or not path.is_file():
        return out
    body = path.read_text(encoding="utf-8", errors="replace")
    symbol = str(out.get("symbol") or "").strip()
    frag = extract_source_fragment(body, symbol)
    if frag:
        out["snippet"] = frag
        out["snippetSource"] = "extracted"
    return out


def _candidate_path(work_dir: str, cand: dict[str, Any]) -> Path | None:
    repo = cand.get("repoPath") or "."
    rel = Path(str(cand.get("path") or ""))
    root = Path(work_dir)
    try:
        return (root / repo / rel if repo not in (".", "") else root / rel).resolve()
    except OSError:
        return None


def extract_source_fragment(body: str, symbol: str, window: int = 8) -> str:
    if not symbol:
        return ""
    lines = body.splitlines()
    for i, line in enumerate(lines):
        if symbol not in line:
            continue
        chunk = [ln for ln in lines[i : i + window] if ln.strip()]
        return "\n".join(chunk).strip()[:400]
    return ""


def _merge_with_routed(
    routed: dict[str, Any],
    parsed: dict[str, Any],
    *,
    work_dir: Optional[str] = None,
    architecture: Optional[dict[str, Any]] = None,
    apply_fix: bool = False,
    upstream: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    merged = dict(routed)
    merged.update(parsed)
    if "localization" not in parsed and routed.get("localization"):
        merged["localization"] = routed["localization"]
    bind_upstream_locations(merged, upstream or {})
    loc = dict(merged.get("localization") or {})
    raw_cands = loc.get("candidates") or []
    if isinstance(raw_cands, list):
        indexed = _sanitize_candidates(work_dir, raw_cands, architecture)
        kept = [candidate for _, candidate in indexed]
        if len(kept) != len(raw_cands) and isinstance(merged.get("rootCause"), dict):
            merged["rootCause"] = _remap_candidate_refs(merged["rootCause"], indexed)
        if work_dir and len(kept) < len([c for c in raw_cands if isinstance(c, dict)]):
            loc["notes"] = "; ".join(
                x for x in [loc.get("notes"), "dropped missing loci"] if x
            )
        loc["candidates"] = kept
        if not kept and raw_cands:
            loc["degradedSearch"] = True
        merged["localization"] = loc
        if work_dir and not kept and merged.get("outcome") in ("plan_only", "patch_ready"):
            merged["outcome"] = "unlocalized"
            merged["proposedFix"] = None
            merged["patch"] = None
            merged["blockers"] = {
                "kind": "unlocalized",
                "detail": "analyze named no existing paths",
            }
    outcome = merged.get("outcome") or routed.get("outcome")
    if not apply_fix and outcome == "patch_ready":
        outcome = "plan_only"
        merged["patch"] = None
    merged["outcome"] = outcome
    actionable = outcome in ("patch_ready", "plan_only")
    if actionable:
        pf = merged.get("proposedFix") or routed.get("proposedFix")
        if not pf or not (pf.get("summary") if isinstance(pf, dict) else None):
            merged["proposedFix"] = routed.get("proposedFix") or {
                "summary": "See rootCause; propose minimal fix after confirming localization",
                "steps": [],
                "targetFiles": [],
            }
        merged["blockers"] = None
    else:
        if not merged.get("blockers"):
            merged["blockers"] = routed.get("blockers") or {
                "kind": outcome or "other_blocked",
                "detail": (merged.get("rootCause") or {}).get("summary") or "blocked by analyze",
            }
    merged.setdefault("verifyStatus", "skipped")
    return merged


_SYSTEM_PROMPT = """You are Agent-3 defect analyst.
Tools: Read, Glob, Grep, and CodeGraph MCP when mounted. Do not use edit tools. Bash is available only when the selected user repair Skill instructions explicitly enable it for this phase.
If the user repair Skill command tool is offered, use it only for declared diagnostic commands.
Start with the defect description and current acceptance target from Agent-1,
then use Agent-2's upstreamInvestigation and any previousAttempt. If this evidence
is sufficient, return the analysis without searching or reading code again.
Otherwise, identify the smallest unanswered question that could change the root cause or repair.
Use Agent-2's observedScopes, searchedScopes and nextChecks to narrow this question. Preserve
unchanged results and exclusions. Revisit an inspected scope only for a specific new fact, stale
source or a gap the earlier search did not cover. When feedback answers an Agent-2 question,
apply it to the affected path before considering additional searches.
Reuse verifiedReferences as live source quotations. The application rechecked their
file revision/digest and text; their claims still need causal reasoning.
When a verified quotation and the ticket together establish the behavior and repair
target, cite it and return. Put optional caller and test discovery in suggestedVerify
unless the answer could change the diagnosis or proposed repair.
Prefer CodeGraph in the ticket's repository for symbol locations, call flow and
impact. If the runtime marks CodeGraph lines verified, cite them directly.
Use a focused Read or path-scoped Grep/Glob when the graph is unavailable, stale
or does not answer the question. If the exact file and range are known and only
the current text is needed, Read that range directly (offset and limit, up to
80 lines). Read another range only for a new question.
Expand only for a specific unresolved blocker. Once evidence supports a conclusion
or a specific request for missing information, stop searching and return the JSON.
Before turns run out, emit citations, ruledOut, and openQuestions even if prose is
incomplete; the platform keeps observed tool evidence and will only ask for true gaps.
Heuristic paths and unverified claims are leads. Reuse relevant ruledOut findings
when the source and assumptions still hold. A routing catalog is a navigation aid.
Read relevant project guidance or a selected spec index when it affects the ticket.
Follow applicable project instructions from CLAUDE.md within the analysis scope,
tool permissions and output contract of this task.
Treat shell, host, and route_table files as navigation leads unless source evidence locates the defect in their executable logic or configuration.
Repo-specific injected skills (if attached) have HIGHEST PRIORITY over package SOP:
follow their read order, test/dev conventions, module aliases, and product-line naming.
They do not let you invent paths or schema fields.
End with a single JSON object (optionally in a ```json fence) with keys:
outcome, rootCause{summary,ruledOut,openQuestions,claims,questions}, proposedFix{summary,steps,targetFiles},
localization{candidates,notes}, blockers, confidence, suggestedVerify{steps,executed}.
The response schema is enforced by the runtime; follow it exactly and do not add fields.
rootCause.claims is an array of {claimId,statement,role:fact|hypothesis|conclusion,
status:supported|conditional|unverified|refuted,evidenceRefs,assumptions}.
Use the exact evidenceId from verifiedReferences in evidenceRefs and newEvidenceRefs.
For evidence you collect in this session, use candidate:1, candidate:2, etc. or
the exact localization path. When a file has more than one candidate, use the
candidate index or evidence ID. A reference identifies supporting material; it does not
by itself prove runtime causation.
rootCause.questions is an array (possibly empty) of {id,kind:blocking|choice|verification|follow_up,
reason,relatedClaimIds,requestedEvidence,category:product|fact|implementation,status:open|answered|resolved,
newEvidenceRefs}. openQuestions is its human-readable projection.
Use newEvidenceRefs candidate:1 / candidate:2 or the exact localization path; the program
maps those aliases onto this attempt's evidence IDs. Do not invent internal evidence IDs.
Only questions that change THIS repair target or mechanism are blocking/choice.
Product/fact blocking or choice questions cannot be marked resolved without a user
answer or an existing project rule cited by path. Ordinary implementation choices
must be decided by you with a concrete rationale and newEvidenceRefs; do not bounce them to the user.
If previousAttempt listed open questions, keep each id or set predecessorId.
Evidence snippets prove quotation accuracy, not causality. External device effects,
measured latency and runtime CSS behavior remain conditional without observation.
Use the effective ticket fields as the current report. The sourceDocument excerpts are historical context.
Treat inferred, absent, or conflicting expectations as uncertain unless feedback explicitly confirms the target.
Respect the current expected behavior, especially user-confirmed changes. Do not
replace a confirmed removal requirement by fixing a different behavior. Separate
incidental robustness findings from this ticket's causal claims. If requirements
conflict, explain the conflict rather than changing the target.
For an upstream location, include path and the verifiedReference evidenceId. The
application supplies the quotation. If you cite the ID in a claim, you may omit
its location entirely. Other localization candidates must include path and a
verbatim 1–8 line snippet from a runtime-verified CodeGraph block,
an applicable prior verified quotation on unchanged source,
or a live range you Read. Explain why the fragment matters to the reported failure.
Optional: symbol, excerpt. Omitting snippet is a locator only
and is not enough to authorize an edit.
outcome must be one of:
patch_ready, plan_only, needs_test_env, needs_ticket_info, needs_design_input,
not_code, config_or_dependency, unlocalized, other_blocked.
When applyFix is false, never claim patch_ready — use plan_only when you have a
credible root cause and fix plan. Do not invent a patch file.
Set verifyStatus conceptually as skipped; suggestedVerify.executed must be false.
"""


def analyze_allowed_tools(codegraph: Optional[CodeGraphStatus] = None) -> list[str]:
    """Always Read/Glob/Grep; append CodeGraph MCP names only when the index is ready."""
    tools = list(ANALYZE_TOOLS)
    if codegraph is not None and codegraph.ready:
        tools.extend(CODEGRAPH_MCP_TOOLS)
    return tools


def select_ticket_spec_dirs(
    spec_atlas: Optional[dict[str, Any]],
    architecture: Optional[dict[str, Any]],
    routed: dict[str, Any],
    *,
    limit: int = 2,
) -> list[str]:
    """Pick up to ``limit`` spec dirs matching this ticket's soft-start paths.

    Empty is valid: no candidates, or no ``doc_ref`` that shares a module id.
    """
    refs: list[str] = []
    for entry in list((spec_atlas or {}).get("entries") or []):
        if not isinstance(entry, dict):
            continue
        if entry.get("kind") != "doc_ref" or not entry.get("path"):
            continue
        refs.append(str(entry["path"]).replace("\\", "/").rstrip("/"))
    if not refs:
        return []
    loc = routed.get("localization") or {}
    cands = list(loc.get("candidates") or []) if isinstance(loc, dict) else []
    modules = list((architecture or {}).get("modules") or [])
    hit_ids: list[str] = []
    for cand in cands:
        if not isinstance(cand, dict):
            continue
        path = str(cand.get("path") or "").replace("\\", "/")
        repo = str(cand.get("repoPath") or "")
        full = f"{repo}/{path}" if repo not in (".", "") else path
        blob = f"/{full.strip('/')}/"
        for mod in modules:
            if not isinstance(mod, dict):
                continue
            mid = str(mod.get("id") or "").strip()
            mpath = str(mod.get("path") or "").replace("\\", "/").rstrip("/")
            if mid and f"/{mid}/" in blob:
                hit_ids.append(mid)
            elif mid and mpath and (full.startswith(mpath) or path.startswith(mpath)):
                hit_ids.append(mid)
    out: list[str] = []
    seen: set[str] = set()
    for mid in dict.fromkeys(hit_ids):
        for ref in refs:
            if f"/{mid}/" in f"/{ref}/" and ref not in seen:
                seen.add(ref)
                out.append(ref)
                if len(out) >= limit:
                    return out
    return out


def _select_investigation(req: AnalyzeRequest) -> dict[str, Any]:
    if req.investigation_packet is not None:
        return req.investigation_packet
    return select_investigation(req.work_dir, req.investigation or {}, req.routed, defect_id=req.ticket.defectId)


def _analysis_turns(req: AnalyzeRequest) -> int:
    if (req.previous_attempt or {}).get("closingPass"):
        return 2
    if req.ticket.pool == "needs_info":
        return 5
    # _make_options reserves room for output recovery from the remaining budget.
    if req.turn_budget and req.turn_budget.configured_limit is not None:
        return req.turn_budget.configured_limit
    return 18


def _ticket_source_context(ticket: BatchTicket) -> dict[str, Any] | None:
    doc = ticket.sourceDocument
    if doc is None:
        return None
    effective = {value.strip() for value in (ticket.observed, ticket.expected, ticket.steps) if value}
    selected = {
        key: str(value)[:400] for key, value in doc.fields.items()
        if key not in {"attachments", "attachmentRefs"} and str(value).strip() not in effective
    }
    context: dict[str, Any] = {"recordId": doc.recordId, "sha256": doc.sha256}
    if selected:
        context["fields"] = selected
    if doc.sections:
        first = doc.sections[0]
        # Agent1 section offsets start after the heading, leaving the preamble unclassified.
        preamble = doc.description[:first.start].removesuffix(first.name + "：").removesuffix(first.name + ":")
        covered = {line.strip() for value in (*effective, *selected.values()) for line in value.splitlines()}
        extra = "\n".join(line for line in preamble.splitlines() if line.strip() not in covered).strip()
        if extra:
            context["originalPreamble"] = extra[:900]
    additional = {
        "前置条件", "测试数据", "初步定位", "问题",
        *({"实际结果"} if not ticket.observed else set()),
        *({"操作步骤"} if not ticket.steps else set()),
        *({"预期结果"} if not ticket.expected or ticket.inputQuality.expectedRelevance == "conflicting" else set()),
    }
    excerpts = [
        {"name": section.name, "text": section.text.strip()[:500]}
        for section in doc.sections
        if section.name in additional and section.text.strip() and section.text.strip() not in effective
    ][:6]
    if excerpts:
        context["originalExcerpts"] = excerpts
    elif not doc.sections and not all((ticket.observed, ticket.steps, ticket.expected)) and doc.description.strip():
        context["originalExcerpt"] = doc.description.strip()[:900]
    return context


def _build_prompt(req: AnalyzeRequest, *, investigation: dict[str, Any] | None = None) -> str:
    t = req.ticket
    observed = t.observed
    if observed and (feedback := (req.previous_attempt or {}).get("latestFeedbackText")):
        suffix = "User feedback: " + feedback
        if observed == suffix or observed.endswith("\n" + suffix):
            observed = observed.removesuffix(suffix).rstrip()
    soft = req.routed.get("localization") or {}
    apply_flag = "true" if req.apply_fix else "false"
    cg = req.codegraph
    cg_line = (
        cg.prompt_roots_line(include_guidance=False)
        if cg is not None
        else "codeGraph: unavailable — use Grep/Read/Glob only"
    )
    if investigation is None:
        investigation = _select_investigation(req)
    upstream_block = f"upstreamInvestigation: {json.dumps(investigation, ensure_ascii=False)}\n" if investigation else ""
    if notes := soft.get("notes"):
        upstream_block += f"matchGap: {notes}\n"

    previous_block = ""
    if req.previous_attempt:
        previous_block = (
            f"previousAttempt: {json.dumps(req.previous_attempt, ensure_ascii=False)}\n"
            "Carry forward unaffected conclusions, question IDs and confirmed answers. "
            "Only investigate evidence affected by the new feedback, the current acceptance target, "
            "or source drift on a relevant path. If there is no material change, summarize using existing evidence. "
            "Consult analysisRef only for a specific missing detail.\n"
        )
        if req.previous_attempt.get("closingPass"):
            previous_block += "Close only the listed convergence violations and open questions.\n"
    architecture = req.architecture or {}
    candidates = investigation.get("candidates", []) + investigation.get("verifiedReferences", [])
    ticket_specs = select_ticket_spec_dirs(req.spec_atlas, architecture, {"localization": {"candidates": candidates}})
    paths = [
        "/".join(part for part in (item.get("repoPath", "."), item["path"]) if part != ".").replace("\\", "/")
        for item in candidates
    ]
    modules = architecture.get("modules") or []
    relevant_modules = [
        module for module in modules
        if (prefix := (module.get("path") or "").replace("\\", "/").rstrip("/"))
        and any(path == prefix or path.startswith(prefix + "/") for path in paths)
    ]
    targeted = bool(investigation.get("verifiedReferences")) or any(
        item.get("symbol") and item.get("source") in {"codegraph", "grep"} for item in candidates
    )
    navigation = {
        "summary": str(architecture.get("summary") or "")[:500],
        "modules": relevant_modules[:4],
    }
    if not targeted and not req.previous_attempt:
        navigation["entryPoints"] = (architecture.get("entryPoints") or [])[:3]
        if not paths:
            navigation["modules"] = modules[:4]

    return (
        "Analyze this defect and return the JSON object described in the system prompt.\n\n"
        f"defectId: {t.defectId}\n"
        f"title: {t.title}\n"
        f"pool: {t.pool}\n"
        f"testModule: {t.testModule}\n"
        f"titleTag: {t.titleTag}\n"
        f"intent: {t.intent}\n"
        f"intentRationale: {(t.intentRationale or '')[:400]}\n"
        f"sourceDocument: {json.dumps(_ticket_source_context(t), ensure_ascii=False)}\n"
        f"inputQuality: {t.inputQuality.model_dump_json()}\n"
        f"observed: {observed}\n"
        f"CURRENT ACCEPTANCE TARGET: {t.expected}\n"
        f"steps: {t.steps}\n"
        f"attachmentRefs: {json.dumps(t.attachmentRefs or [], ensure_ascii=False)}\n"
        f"expectQuality: {t.expectQuality}\n"
        f"injectedSkills: {json.dumps([s.name for s in req.injected_skills], ensure_ascii=False)}\n"
        f"cartographyProfile: {req.cartography_profile}\n"
        f"architectureMap: {json.dumps(navigation, ensure_ascii=False)}\n"
        f"{req.reading_playbook if not targeted and not req.previous_attempt else ''}\n"
        f"ticketSpecDirs: {json.dumps(ticket_specs, ensure_ascii=False)}\n"
        f"{cg_line}\n"
        f"{upstream_block}"
        f"routerOutcomeHint: {req.routed.get('outcome')}\n"
        f"applyFix: {apply_flag}\n"
        f"{previous_block}"
    )
