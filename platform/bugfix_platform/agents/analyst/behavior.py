"""Run a focused test in the ticket worktree, separately from project checks."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from bugfix_contracts.repair import VerificationRun
from bugfix_platform.agents.analyst.verify import linked_dependencies
from bugfix_platform.sdk.shell import shell_enabled

_TIMEOUT = 30
_ASSERTION = re.compile(r"\b(?:AssertionError|ERR_ASSERTION|AssertionFailedError)\b")
_ENVIRONMENT = re.compile(
    r"ModuleNotFoundError|ImportError|SyntaxError|Cannot find (?:module|package)|"
    r"ERR_MODULE_NOT_FOUND|ENOENT|EACCES|ECONNREFUSED|TimeoutError|FileNotFoundError|PermissionError"
)
_PROBES = {"@probe.py", "@probe.cjs", "@probe.mjs"}


def probe_paths(attempt: str) -> dict[str, str]:
    if not shell_enabled("repair"):
        return {}
    return {name: f".bugfix-{attempt}-{name[1:]}" for name in sorted(_PROBES)}


def select_check(plan: dict[str, Any], report: dict[str, Any], scripts: dict[str, bytes]) -> dict[str, Any]:
    """The editor can supply a local check even when full reproduction is unavailable."""
    if scripts:
        name = next(iter(scripts))
        command = ["python" if name.endswith(".py") else "node", name]
    else:
        command = report.get("behaviorCommand")
    if command:
        return {**plan, "method": "function_call" if scripts else "test", "command": command,
                "unavailableReason": ""}
    if report.get("unavailableReason") and not plan.get("command"):
        return {**plan, "method": "unavailable", "unavailableReason": report["unavailableReason"]}
    return plan


def safe_behavior_command(command: Any, checkout: Path, scratch: Path) -> list[str] | None:
    """Resolve the runtime ourselves. Never accept a model-selected executable path."""
    if not shell_enabled("repair") or not isinstance(command, list) or len(command) < 2:
        return None
    if not all(isinstance(arg, str) and "\0" not in arg for arg in command):
        return None
    exe, name, *args = command
    if exe in ("python", "python3", "py", sys.executable):
        launcher, extensions = sys.executable, {".py"}
    elif exe == "node":
        launcher, extensions = shutil.which("node"), {".js", ".cjs", ".mjs"}
    else:
        return None
    relative = Path(name.replace("\\", "/"))
    if (not launcher or relative.anchor or ".." in relative.parts or name.startswith("-")
            or relative.suffix not in extensions or any(arg.startswith("-") for arg in args)):
        return None
    root = scratch if name in _PROBES else checkout
    script = root.resolve() / relative
    if script.resolve() != script or not script.is_file():
        return None
    return [launcher, str(script), *args]


def _run(command: list[str], cwd: Path) -> tuple[str, int | None, str]:
    try:
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("ANTHROPIC_", "OPENAI_")) and k != "PYTHONOPTIMIZE"}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, timeout=_TIMEOUT,
                              text=True, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired, ValueError) as err:
        return "blocked", None, str(err)
    output = ((done.stdout or "") + "\n" + (done.stderr or "")).strip()
    if done.returncode == 0:
        if re.search(r"(?im)^(?:Ran 0 tests|# tests 0|# pass 0|No tests found|No tests ran)", output):
            return "blocked", 0, output
        return "passed", 0, output
    # Python and Node also exit 1 for import, configuration and harness errors.
    if done.returncode == 1 and _ASSERTION.search(output) and not _ENVIRONMENT.search(output):
        return "failed", 1, output
    return "blocked", done.returncode, output or f"exit {done.returncode}, no assertion evidence"


def _observation(status: str, code: int | None, output: str) -> str:
    text = " ".join(output.split())
    text = re.sub(r"(?i)\b(authorization|password|token|api[_-]?key)([=:]\s*)(?:bearer\s+)?\S+",
                  r"\1\2[redacted]", text)
    if len(text) > 400:
        text = text[:180] + " … " + text[-215:]
    return f"{status} (exit {code}) {text}".strip()


def run_behavior_check(
    behavior: dict[str, Any] | None, *, checkout: Path, baseline: Path | None, scratch: Path,
    source: Path | None = None, repos: tuple[Path, ...] = (), probe: bytes | None = None,
    observations: dict[str, str] | None = None,
) -> VerificationRun:
    payload = behavior or {}
    raw = payload.get("command")
    method = payload.get("method") or "function_call"
    log = scratch / "behavior.log"
    command = ["behavior"]
    observed = observations if observations is not None else {}

    def finish(result: str, detail: str, code: int | None = None) -> VerificationRun:
        observed.update(result=result, detail=detail)
        try:
            log.write_text("\n".join([detail, f"method: {method}", *(
                f"{key}: {observed[key]}" for key in ("before", "after") if key in observed
            )]) + "\n", encoding="utf-8")
            ref = str(log)
        except OSError:
            ref = None
        return VerificationRun(command=command, result=result, blocking=result == "failed",
                               coverage="behavior", exitCode=code, logRef=ref, cwd=str(checkout),
                               timeoutSeconds=_TIMEOUT)

    try:
        scratch.mkdir(parents=True, exist_ok=True)
        if method == "unavailable" or not raw:
            return finish("not_applicable", payload.get("unavailableReason") or "没有可执行的局部检查")
        if isinstance(raw, list) and len(raw) >= 2 and str(raw[1]) in _PROBES:
            if not probe or not shell_enabled("repair"):
                return finish("blocked", "未取得临时检查脚本或执行权限关闭")
            (scratch / raw[1]).write_bytes(probe)
        resolved = safe_behavior_command(raw, checkout, scratch)
        if not resolved:
            return finish("blocked", "脚本缺失、格式不支持或执行权限关闭")
        command = resolved
        before = safe_behavior_command(raw, baseline, scratch) if baseline and baseline.is_dir() else None
        if before and Path(before[1]).read_bytes() != Path(command[1]).read_bytes():
            before = None
        with ExitStack() as stack:
            if source:
                for root in ([baseline, checkout] if before else [checkout]):
                    folders = tuple(repo for repo in repos if (root / repo).is_dir()
                                    and (root / repo).resolve() == root.resolve() / repo)
                    stack.enter_context(linked_dependencies(root, source, folders))
            if before:
                previous = _run(before, baseline)
                observed["baselineResult"] = previous[0]
                observed["before"] = _observation(*previous)
            else:
                previous = None
                observed["before"] = "无相同脚本或基线，改前未复现"
            current = _run(command, checkout)
            observed["after"] = _observation(*current)
        result, code, _ = current
        if result == "failed":
            return finish(result, "改后故障或正常对照断言失败", code)
        if result == "blocked":
            return finish(result, "环境、脚本或测试数据异常，未确认业务失败", code)
        if previous and previous[0] == "failed":
            return finish(result, "改前断言失败，改后通过", code)
        return finish(result, "改后通过，改前未复现", code)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        return finish("blocked", f"局部检查无法执行 {err}")
