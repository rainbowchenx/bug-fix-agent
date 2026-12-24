"""Per-repair investigation feedback. Never replace shell permission hooks."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Any

from bugfix_contracts.analysis_report import RepairUsage
from bugfix_platform.component_libraries import protected_path
from bugfix_platform.sdk.shell import GIT_HISTORY, is_shell_tool, shell_command


_SEARCH = re.compile(r"(?:^|[;&|]\s*)(?:rg|grep|findstr|Select-String|git\s+(?:grep|diff|status))\b", re.I)


def _investigation(event: dict) -> str | None:
    name = event.get("tool_name", "")
    args = event.get("tool_input") or {}
    if is_shell_tool(name):
        command = shell_command(args).strip()
        if not (GIT_HISTORY.search(command) or _SEARCH.search(command)):
            return None
        # Count compound shell queries for guidance only. A pipeline may have side effects.
        if re.search(r"[;&|<>$\x60\n]", command):
            return ""
        return name + ":" + command
    if name in ("Read", "Grep", "Glob"):
        return name + ":" + json.dumps(args, sort_keys=True)
    return None


class RepairProgress:
    def __init__(self, usage: RepairUsage, *, engineering_retry: bool = False, libraries: list[dict] | None = None,
                 worktree: Path | None = None, probe_paths: tuple[str, ...] = ()):
        self.usage = usage
        self.worktree = worktree
        self.probe_paths = probe_paths
        self.libraries = libraries or []
        self.engineering_retry = engineering_retry
        self.streak = 0
        self.history = 0
        self.seen: dict[str, bytes] = {}
        self.repeated: set[str] = set()
        self.outputs: set[bytes] = set()
        self.stale = 0

    def hooks(self) -> dict[str, list[Any]]:
        try:
            from claude_agent_sdk import HookMatcher
        except ImportError:
            return {}
        return {
            "PreToolUse": [HookMatcher(hooks=[self.before])],
            "PostToolUse": [HookMatcher(hooks=[self.after])],
        }

    async def before(self, event: dict, _id: str | None, _context: Any) -> dict:
        if event.get("tool_name") in {"Edit", "Write", "MultiEdit"}:
            path = (event.get("tool_input") or {}).get("file_path")
            if isinstance(path, str) and protected_path(Path(path), self.libraries):
                return {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "deny",
                    "permissionDecisionReason": "组件库产物及配置只读，请报告归属证据，禁止改写。",
                }}
            if self.worktree and isinstance(path, str) and re.fullmatch(
                r"\.bugfix-(?:[\w-]+-probe|probe-[\w-]+)\.(?:cjs|mjs|py)", Path(path).name
            ):
                target = (self.worktree / path).resolve()
                if not any(target == self.worktree.resolve() / name for name in self.probe_paths):
                    hint = ", ".join(self.probe_paths) or "none available, do not create a probe"
                    return {"hookSpecificOutput": {
                        "hookEventName": "PreToolUse", "permissionDecision": "deny",
                        "permissionDecisionReason": f"Use only the allocated temporary probe path: {hint}",
                    }}
        key = _investigation(event)
        if key and key in self.repeated:
            self.usage.duplicateInvestigationsBlocked += 1
            return {"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "This exact query already succeeded twice since the last change. Reuse its "
                    "result, narrow the unresolved question or report the missing evidence."
                ),
            }}
        return {}

    async def after(self, event: dict, _id: str | None, _context: Any) -> dict:
        key = _investigation(event)
        if key is None or key == "":
            # Edits, tests, skills and unknown tools may change the workspace.
            self.seen.clear()
            self.repeated.clear()
        if key is None:
            self.outputs.clear()
            self.streak = self.stale = self.history = 0
            return {}
        self.usage.investigationCalls += 1
        self.streak += 1
        history = is_shell_tool(event.get("tool_name")) and GIT_HISTORY.search(shell_command(event["tool_input"]))
        if history:
            self.history += 1
        response = event.get("tool_response")
        digest = sha256(json.dumps(response, sort_keys=True, default=str).encode()).digest()
        if key and response is not None:
            if self.seen.get(key) == digest:
                self.repeated.add(key)
            else:
                self.repeated.discard(key)
            self.seen[key] = digest
        self.stale = self.stale + 1 if not response or digest in self.outputs else 0
        self.outputs.add(digest)
        if self.engineering_retry and self.streak == 4:
            note = ("Focus on the reported diagnostics in the current patch. The platform "
                    "reruns its checks. Expand scope only if the error changes the repair.")
        elif (self.streak >= 20 and self.streak % 10 == 0) or self.stale == 4:
            note = ("Stop broad investigation. State the specific counterexample or missing fact "
                    "preventing the edit. Continue only for new decisive evidence. If a business "
                    "fact determines the fix, return missing_info instead of guessing.")
        elif self.streak == 10 or (self.history == 5 and history):
            note = ("Reuse the verified analysis and current target lines. Prioritize the checked-out "
                    "branch over historical examples. Edit now if supported, otherwise identify "
                    "one deciding gap and narrow the next query.")
        else:
            return {}
        self.usage.investigationReminders += 1
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": note}}
