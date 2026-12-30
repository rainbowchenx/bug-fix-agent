"""Agent-3 shell access.

Windows 上 CLI 暴露的 shell 工具叫 ``PowerShell``，Linux/macOS 叫 ``Bash``，
部分版本还叫 ``Shell``。历史上策略只认 ``Bash``，导致 Windows 上
allowlist / denylist / hook matcher / 命令黑名单全部空转——实测一轮 4 票共 14 次
PowerShell 尝试无一成功，其中 8 次发生在修复会话（i18n skill 的 node 脚本跑不了，
退化成 35 次手工 Edit）。这里把工具名和命令闸门集中到一个地方。
"""

from __future__ import annotations

import os
import re
from typing import Any, Literal

SHELL_TOOLS: tuple[str, ...] = ("Bash", "PowerShell", "Shell")
# HookMatcher 的 matcher 是正则，不需要锚点。
SHELL_TOOL_PATTERN = "Bash|PowerShell|Shell"
GIT_HISTORY = re.compile(r"""\bgit\s+(?:-C\s+(?:"[^"]+"|'[^']+'|\S+)\s+)?(?:log|show|blame|reflog)\b""", re.I)

ShellPhase = Literal["analysis", "repair"]

# 两个阶段都不许：破坏性、提权、出网、装包、VCS 写（提交由平台负责）。
_DENY_RE = re.compile(
    r"""(?ix)
    (?:^|[;&|`]\s*|\$\()
    (?:
        rm\b|sudo\b|runas\b|chmod\b|chown\b|mkfs\b|dd\b|truncate\b|
        remove-item|ri\b|rd\b|rmdir\b|erase\b|del\b|format-volume\b|clear-disk\b|
        initialize-disk\b|stop-computer\b|restart-computer\b|
        set-executionpolicy\b|set-itemproperty\s+hk(lm|cu)|
        start-process\b[^\n]*-verb\s+runas|
        git\s+(?:push|commit|rebase|reset|clean|tag|add|stash|checkout|switch|merge|cherry-pick|pull)|
        (?:npm|pnpm|yarn|bun)\s+(?:publish|install|add|uninstall|update)|
        pip(?:3)?\s+install|
        (?:choco|winget|scoop)\b|
        (?:curl|wget|nc|ncat|ssh|scp|rsync|ftp)\b|
        invoke-webrequest|iwr\b|invoke-restmethod|irm\b|
        docker\b|kubectl\b|
        python(?:3)?\s+-m\s+pip\s+install
    )
    """
)

# 只读阶段额外不许：重定向、tee、就地写文件的解释器内联脚本。
_ANALYSIS_WRITE_RE = re.compile(
    r"""(?ix)
    (?:>>|tee\b|python(?:3)?\s+-c\b|(?<![0-9])>\s*\S+|
        out-file|set-content|add-content|new-item|copy-item|move-item|rename-item)
    """
)

# Compilers and project scripts can update caches or tracked outputs even with --noEmit.
_ANALYSIS_BUILD_RE = re.compile(
    r"""(?im)(?:^|[;&|\n])\s*(?:&\s*)?(?:call\s+)?(?:[\w.-]+=\S+\s+)*"""
    r"""(?:node(?:\.exe)?\s+)?["']?(?:[^\s;&|]*[/\\])?"""
    r"""(?:(?:vue-tsc|tsc|webpack|rollup|esbuild|vite|vitest|jest|pytest|gradlew?|mvn|make|javac)"""
    r"""|(?:npm|pnpm|yarn|bun)(?:\.cmd)?\s+(?:run(?:-script)?|build|test|exec|typecheck|lint|tsc)"""
    r"""|(?:cargo|go|dotnet)\s+(?:build|test|check))"""
    r"""(?:\.(?:cmd|bat|exe|ps1|[cm]?js))?["']?(?=\s|$|[;&|])"""
    r"""(?![ \t]+(?:--version|-v|--help|-h)[ \t]*(?:$|[;&|]))"""
)


_REASON = (
    "shell blocked: mutating, elevated, network, package-install or VCS-write "
    "commands are not allowed; use Read/Grep/Glob or the edit tools instead"
)


def shell_enabled(phase: ShellPhase) -> bool:
    """``BUGFIX_AGENT3_SHELL=0`` closes shell access for Agent-3 again."""
    raw = (os.environ.get("BUGFIX_AGENT3_SHELL") or "").strip().lower()
    if raw in ("0", "off", "false", "no"):
        return False
    return phase in ("analysis", "repair")


def is_shell_tool(name: str | None) -> bool:
    return str(name or "") in SHELL_TOOLS


def shell_command(payload: Any) -> str:
    """从工具入参里取命令文本（Bash 用 command，PowerShell/Shell 也可能用 script）。"""
    if not isinstance(payload, dict):
        return ""
    for key in ("command", "script", "cmd", "cmdline"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def shell_command_allowed(command: str, *, phase: ShellPhase = "analysis") -> tuple[bool, str]:
    text = (command or "").strip()
    if not text:
        return False, "empty shell command"
    if _DENY_RE.search(text) or re.search(
        r"(?i)(?<![\w.-])(?:npx|bunx|(?:pnpm|yarn)(?:\.cmd)?\s+dlx|npm(?:\.cmd)?\s+(?:exec|i))\b", text
    ):
        return False, _REASON
    if phase == "analysis" and _ANALYSIS_BUILD_RE.search(text):
        return False, "shell blocked: read-only analysis; defer project scripts, tests and builds to isolated repair"
    if phase == "analysis" and (_ANALYSIS_WRITE_RE.search(text) or shell_edit_request(text)):
        return False, "shell blocked: this phase is read-only; redirects and file writes are not allowed"
    return True, ""


def shell_edit_request(command: str) -> bool:
    """Recognize explicit inline write requests without inferring success."""
    if re.search(r"(?im)(?:^|[;&|])\s*(?:Set-Content|Add-Content|Out-File)\b", command):
        return True
    if re.search(r"(?i)\[(?:System\.)?IO\.File\]::(?:WriteAll(?:Text|Lines|Bytes)|AppendAllText)\s*\(", command):
        return True
    if re.search(r"(?im)(?:^|[;&|])\s*node(?:\.exe)?\s+(?:-e\b|--eval\b|<<)", command):
        return bool(re.search(r"\b(?:writeFile|appendFile)(?:Sync)?\s*\(", command))
    if re.search(r"(?im)(?:^|[;&|])\s*(?:python[\d.]*|py)(?:\.exe)?\s+(?:-c\b|(?:-\s*)?<<)", command):
        return bool(re.search(r"""\.write_(?:text|bytes)\s*\(|\bopen\([^,\n]+,\s*(?:mode\s*=\s*)?['"][wax]""", command))
    return False


def shell_gate_hooks(phase: ShellPhase) -> dict[str, list[Any]]:
    """PreToolUse 拦截被禁的 shell 命令；命令白名单不做，只做黑名单。"""
    try:
        from claude_agent_sdk import HookMatcher
    except ImportError:
        return {}
    from bugfix_platform.sdk.claude_cli import hook_on_failure_supported

    async def pre_tool_use(hook_input: Any, _tool_use_id: str | None, _ctx: Any) -> dict[str, Any]:
        payload = hook_input if isinstance(hook_input, dict) else {}
        tool = str(payload.get("tool_name") or "")
        tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else payload
        if not is_shell_tool(tool):
            return {}
        command = shell_command(tool_input)
        ok, reason = shell_command_allowed(command, phase=phase)
        if ok:
            return {}
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }

    matcher_kwargs: dict[str, Any] = {"matcher": SHELL_TOOL_PATTERN, "hooks": [pre_tool_use]}
    if hook_on_failure_supported():
        matcher_kwargs["on_failure"] = "block"
    return {"PreToolUse": [HookMatcher(**matcher_kwargs)]}


def without_shell(tools: list[str] | tuple[str, ...]) -> list[str]:
    return [tool for tool in tools if tool not in SHELL_TOOLS]
