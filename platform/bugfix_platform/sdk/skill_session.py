"""Native Claude Code Skill permissions and observed Bash results."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from bugfix_contracts.repair import VerificationRun
from bugfix_platform.sdk.codegraph import CodeGraphStatus
from bugfix_platform.sdk.project_mcp import ProjectMcp, installed_plugins
from bugfix_platform.sdk.skill_inject import RepairSkill

_ENV_ERROR = re.compile(
    r"(?im)(?:^|\n)\s*(?:error:\s*)?(?:bash: .+: command not found|[^\n]+: command not found|"
    r"sh: .+: not found|'.+' is not recognized as an internal or external command|"
    r"npm (?:ERR!|error) code (?:ENOENT|EACCES|ENOTFOUND|ECONNREFUSED)|"
    r"Exit code (?:126|127)\b)"
)


def skill_options(
    project: ProjectMcp, cwd: str, skill: RepairSkill | None, *,
    shell: bool, codegraph: CodeGraphStatus | None = None,
    checks: SkillShellChecks | None = None, project_source: str | None = None,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    tools = (() if skill is None else ("Skill", "Bash") if shell else ("Skill",))
    options = project.sdk_options(cwd, codegraph)
    if skill is None:
        return options, tools
    if skill.skill_md:
        extra = str(skill.skill_md.parent)
        options["add_dirs"] = list(dict.fromkeys([*options.get("add_dirs", ()), extra]))
    else:
        options["setting_sources"] = ["user", "project", "local"]
        roots = {Path(cwd).resolve()}
        if project_source:
            roots.add(Path(project_source).resolve())
        if not project.full_access:
            plugins = installed_plugins(roots)
            if plugins:
                options["plugins"] = [{"type": "local", "path": str(path)} for path in plugins]
        skill_root = Path(project_source or cwd) / ".claude" / "skills" / skill.name
        if project_source and Path(project_source).resolve() != Path(cwd).resolve() and (skill_root / "SKILL.md").is_file():
            extra = str(Path(project_source).resolve())
            options["add_dirs"] = list(dict.fromkeys([*options.get("add_dirs", ()), extra]))
    if default_handler := options.get("can_use_tool"):
        async def approve_selected(tool_name: str, tool_input: Any, context: Any) -> Any:
            if tool_name in tools:
                from claude_agent_sdk.types import PermissionResultAllow

                return PermissionResultAllow()
            return await default_handler(tool_name, tool_input, context)

        options["can_use_tool"] = approve_selected
    if shell and checks:
        for event, matchers in checks.hooks().items():
            options.setdefault("hooks", {}).setdefault(event, []).extend(matchers)
    return options, tools


class SkillShellChecks:
    """Record native Bash receipts and bind selected verification to actual edits."""

    def __init__(
        self, cwd: str | Path, logs: Path | None, *,
        fingerprint: Callable[[], str | None] | None = None,
        invalidate: Callable[[], None] | None = None,
        defect_id: str | None = None,
        repo_path: str | None = None,
    ) -> None:
        self.cwd = str(cwd)
        self.defect_id = defect_id
        self.repo_path = repo_path
        self.logs = logs
        self.fingerprint = fingerprint
        self.invalidate = invalidate
        self.pending: dict[str, tuple[str, str | None, bool]] = {}
        self.receipts: dict[str, tuple[VerificationRun, str | None]] = {}

    def hooks(self) -> dict[str, list[Any]]:
        from claude_agent_sdk import HookMatcher

        return {
            "PreToolUse": [HookMatcher(matcher="Bash", hooks=[self.before])],
            "PostToolUse": [HookMatcher(matcher="Bash", hooks=[self.after])],
            "PostToolUseFailure": [HookMatcher(matcher="Bash", hooks=[self.after])],
        }

    async def before(self, event: Any, tool_id: str | None, _context: Any) -> dict[str, Any]:
        args = event.get("tool_input") or {}
        identifier = tool_id or event.get("tool_use_id")
        if identifier and isinstance(command := args.get("command"), str):
            self.pending[identifier] = (
                command, self.fingerprint() if self.fingerprint else None,
                bool(args.get("run_in_background")),
            )
        return {}

    async def after(self, event: Any, tool_id: str | None, _context: Any) -> dict[str, Any]:
        identifier = tool_id or event.get("tool_use_id")
        pending = self.pending.pop(identifier, None)
        if pending is None:
            return {}
        command, before, background = pending
        failed = event.get("hook_event_name") == "PostToolUseFailure"
        response = event.get("error") if failed else event.get("tool_response")
        output = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False, default=str)
        ended = self.fingerprint() if self.fingerprint else None
        if self.invalidate:
            self.invalidate()
        if background or isinstance(response, dict) and response.get("backgroundTaskId"):
            result, coverage, exit_code = "not_run", "background", None
        elif isinstance(response, dict) and response.get("interrupted"):
            result, coverage, exit_code = "blocked", "environment", None
        elif failed:
            blocked = _ENV_ERROR.search(output) or event.get("is_interrupt") or "timed out" in output.lower()
            raw_code = re.search(r"(?im)^\s*exit code\s+(\d+)\b", output)
            result, coverage = ("blocked", "environment") if blocked else ("failed", "native_bash")
            exit_code = int(raw_code[1]) if raw_code else None
        else:
            result, coverage, exit_code = "passed", "native_bash", 0
        log = None
        if self.logs:
            self.logs.mkdir(parents=True, exist_ok=True)
            log = self.logs / f"bash-{len(self.receipts) + 1}.log"
            log.write_text(output, encoding="utf-8")
        self.receipts[identifier] = (
            VerificationRun(
                command=[command], cwd=self.cwd, backend="claude_bash", logRef=str(log) if log else None,
                timeoutSeconds=None, exitCode=exit_code, result=result, coverage=coverage,
                defectId=self.defect_id, repoPath=self.repo_path,
            ),
            before if before == ended else None,
        )
        if not self.fingerprint:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": event.get("hook_event_name"),
                "additionalContext": f"Recorded Bash tool ID: {identifier}",
            }
        }

    def runs(self) -> list[VerificationRun]:
        return [run for run, _ in self.receipts.values()]
