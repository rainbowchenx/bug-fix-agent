"""Agent-3 gated fix session: Edit/Write inside a per-ticket worktree."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Optional

from bugfix_contracts.analysis_report import SdkUsage
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.repair import VerificationRun
from bugfix_platform.sdk.credentials import has_credentials
from bugfix_platform.sdk.model_env import model_from_env, sdk_options_env
from bugfix_platform.sdk.parse import parse_json_payload
from bugfix_platform.sdk.project_mcp import ProjectMcp
from bugfix_platform.sdk.repair_commands import repair_command_options
from bugfix_platform.sdk.skill_inject import InjectedSkill, fix_skills_addon, repair_skill_addon
from bugfix_platform.sdk.skills import skills_system_addon
from bugfix_platform.sdk.trace import open_recorder, record_sdk_usage
from bugfix_platform.sdk.turn_budget import TicketTurnBudget

FIX_TOOLS = ["Read", "Glob", "Grep", "Edit", "Write"]
DISALLOWED_TOOLS = ["Bash", "NotebookEdit"]
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass
class FixRequest:
    work_dir: str
    ticket: BatchTicket
    analysis: dict[str, Any]
    worktree_path: str
    artifact_dir: Optional[str] = None
    max_turns: int | None = 16
    model: Optional[str] = None
    injected_skills: tuple[InjectedSkill, ...] = ()
    project_mcp: ProjectMcp = field(default_factory=ProjectMcp)
    repair_skill: InjectedSkill | None = None
    turn_budget: TicketTurnBudget | None = None
    execute_skill_command: Callable[[tuple[str, ...]], VerificationRun] | None = None


@dataclass
class FixResult:
    ok: bool
    payload: dict[str, Any]
    source: Literal["sdk", "sdk_fallback", "skipped"] = "skipped"
    detail: Optional[str] = None
    usage: SdkUsage | None = None


FixRunner = Callable[[FixRequest], FixResult]


def apply_fix_from_env(explicit: Optional[bool] = None) -> bool:
    """Resolve ``--apply-fix`` / ``BUGFIX_APPLY_FIX`` (default off)."""
    if explicit is True or explicit is False:
        return explicit
    raw = (os.environ.get("BUGFIX_APPLY_FIX") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def ticket_worktree_slug(defect_id: str) -> str:
    slug = _SLUG_RE.sub("_", defect_id).strip("._") or "ticket"
    return slug[:80]


def ensure_ticket_worktree(work_dir: str | Path, defect_id: str) -> tuple[Path | None, str | None]:
    """Create ``workDir/.bugfix/worktrees/{id}`` from HEAD.

    Returns ``(path, None)`` on success, or ``(None, reason)`` when the workDir
    is not a git repo / worktree add failed.
    """
    root = Path(work_dir)
    check = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check.returncode != 0 or check.stdout.strip() != "true":
        return None, "workDir is not a git repository; skip apply-fix"
    dest = root / ".bugfix" / "worktrees" / ticket_worktree_slug(defect_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        return dest, None
    added = subprocess.run(
        ["git", "-C", str(root), "worktree", "add", "--detach", str(dest), "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if added.returncode != 0:
        return None, (added.stderr or added.stdout or "git worktree add failed").strip()[:300]
    return dest, None


def create_fix_runner() -> FixRunner:
    return run_claude_fix


def run_claude_fix(req: FixRequest) -> FixResult:
    """Edit inside the worktree; PatchSet collection judges the actual files."""
    if not has_credentials():
        return FixResult(
            ok=False,
            source="sdk_fallback",
            detail="no Anthropic credentials for apply-fix",
            payload={},
        )
    try:
        import anyio
        from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query
    except ImportError as err:
        return FixResult(
            ok=False,
            source="sdk_fallback",
            detail=f"claude-agent-sdk not installed ({err})",
            payload={},
        )

    budget = req.turn_budget or TicketTurnBudget()
    # 只有提供上限的调用才从剩余的逐票预算分配轮次。
    if req.max_turns is None:
        offered = None
    else:
        offered = budget.offer(req.max_turns)
        if offered < 1:
            return FixResult(ok=False, source="skipped", detail="ticket SDK turn budget exhausted", payload={})
    prompt = _build_fix_prompt(req)
    model = model_from_env(req.model)
    if req.injected_skills:
        system_prompt = _FIX_SYSTEM_PROMPT + fix_skills_addon(req.injected_skills)
    else:
        system_prompt = _FIX_SYSTEM_PROMPT + skills_system_addon(
            ("hierarchical-localization", "systematic-debugging")
        )
    system_prompt += repair_skill_addon(req.repair_skill)
    if req.project_mcp.full_access:
        system_prompt += "\nUse the available project MCP tools and Claude Code plugins when relevant. Keep repairs in the supplied isolated worktree."
    texts: list[str] = []
    usage = SdkUsage()

    trace = open_recorder(
        req.artifact_dir,
        f"agent3-fix-{req.ticket.defectId}",
        tag="[agent3-fix]",
    )

    async def _run() -> None:
        trace.begin("repair", prompt, tickets=[req.ticket.defectId])
        usage.sdkCalls += 1
        terminal_error: str | None = None
        reported = None
        try:
            async for message in query(prompt=prompt, options=options):
                trace.message(message)
                if isinstance(message, ResultMessage):
                    record_sdk_usage(usage, message)
                    reported = getattr(message, "num_turns", None)
                    if message.is_error:
                        if terminal_error is None:
                            terminal_error = "; ".join(message.errors or []) or message.result or "fix SDK error"
                        continue
                    if isinstance(message.result, str) and message.result.strip():
                        texts.append(message.result)
        finally:
            if offered is not None:
                budget.charge(offered, reported)
        if terminal_error is not None:
            raise RuntimeError(terminal_error)

    try:
        integrations, extra_tools, command_prompt = repair_command_options(
            req.project_mcp, req.worktree_path, req.repair_skill, req.execute_skill_command,
            guidance=(
                "Use a declared command to reproduce the defect, prepare the environment, or verify the fix. "
                "A check of an earlier edit does not verify later edits."
            ),
        )
        options_kwargs = {
            "cwd": req.worktree_path,
            "system_prompt": system_prompt + command_prompt,
            "allowed_tools": [*FIX_TOOLS, *req.project_mcp.allowed_tools(), *extra_tools],
            "disallowed_tools": list(DISALLOWED_TOOLS),
            "permission_mode": "dontAsk",
            "model": model,
            **integrations,
            **trace.sdk_options(ClaudeAgentOptions),
        }
        if offered is not None:
            options_kwargs["max_turns"] = offered
        options = ClaudeAgentOptions(**sdk_options_env(options_kwargs))
        anyio.run(_run)
    except Exception as err:  # noqa: BLE001
        trace.error(err)
        return FixResult(
            ok=False,
            source="sdk_fallback",
            detail=f"sdk fix failed: {err}",
            payload={},
            usage=usage,
        )
    finally:
        trace.close()

    review = _parse_semantic_review(texts)
    payload: dict[str, Any] = {
        "outcome": "plan_only",
        "semanticReview": review["text"],
        "semanticReviewStatus": review["status"],
        "semanticReviewExecuted": review["status"] != "not_executed",
    }
    if review.get("commitMessage"):
        payload["commitMessage"] = review["commitMessage"]
    return FixResult(
        ok=True,
        source="sdk",
        payload=payload,
        usage=usage,
    )


_FIX_SYSTEM_PROMPT = """You are Agent-3 fix editor.
Apply the proposed fix already written in the analysis JSON.
Use Edit/Write for file changes. Minimal diff. Do not expand scope.
Stay inside proposedFix.targetFiles unless a file you read proves another file is required.
Do not commit, push, or use Bash. Run commands only through the provided user repair Skill command tool, if available. Do not invent extra features.
IRON LAW: if the analysis has no real root cause, make no edits.
After editing, Read the files you changed. End with a JSON object:
commitMessage: a concise Git subject describing the actual fix, with an optional body.
Include the defect ID. Omit it when no files changed.
semanticReviewStatus: passed | failed | not_executed
semanticReviewExecuted: true only if you judged the actual edited lines
semanticReview: how THIS diff restores expected behavior, whether success /
fail / retry paths remain, and which changed lines are the basis.
Judge the actual edits, not the analysis plan. Use failed if the change does
not restore the expected behavior or breaks a success/fail/retry path.
Do not emit a generic template. If you cannot judge, status=not_executed.
"""


_REVIEW_STATUSES = frozenset({"passed", "failed", "not_executed"})


def _annotate_review(review: str, reason: str) -> str:
    if review:
        return f"{reason}: {review}"
    return reason


def _parse_semantic_review(texts: list[str]) -> dict[str, str]:
    for text in reversed(texts):
        parsed = parse_json_payload(text)
        if not isinstance(parsed, dict):
            continue
        raw_message = parsed.get("commitMessage")
        message_fields = {}
        if isinstance(raw_message, str) and raw_message.strip():
            message_fields["commitMessage"] = raw_message.strip()
        review = str(parsed.get("semanticReview") or parsed.get("reviewConclusion") or "").strip()
        executed = parsed.get("semanticReviewExecuted")
        raw_status = parsed.get("semanticReviewStatus")
        if raw_status is None:
            raw_status = parsed.get("reviewStatus")
        status = str(raw_status or "").strip().lower()
        if executed is False:
            return {
                **message_fields,
                "status": "not_executed",
                "text": _annotate_review(review, "semanticReviewExecuted=false"),
            }
        if status in _REVIEW_STATUSES:
            if review:
                return {**message_fields, "status": status, "text": review}
            if status == "not_executed":
                return {**message_fields, "status": status, "text": "semantic review not executed"}
            return {**message_fields, "status": status, "text": f"semantic review {status}"}
        if not status:
            return {
                **message_fields,
                "status": "not_executed",
                "text": _annotate_review(review, "semantic review not executed (missing semanticReviewStatus)"),
            }
        return {
            **message_fields,
            "status": "not_executed",
            "text": _annotate_review(
                review, f"semantic review not executed (unknown semanticReviewStatus={status})"
            ),
        }
    return {"status": "not_executed", "text": "semantic review not executed"}


def _build_fix_prompt(req: FixRequest) -> str:
    t = req.ticket
    expected = t.expected or ""
    return (
        "Apply the proposed fix for this ticket in the current worktree.\n\n"
        f"defectId: {t.defectId}\n"
        f"title: {t.title}\n"
        f"expected: {expected}\n"
        f"analysis: {json.dumps(req.analysis, ensure_ascii=False)}\n"
        "After the edits, Read the changed files and return JSON with "
        "commitMessage, semanticReviewStatus and semanticReview based on those exact lines.\n"
    )
