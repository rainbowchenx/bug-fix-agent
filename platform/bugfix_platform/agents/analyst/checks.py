"""受控检查执行。建议步骤不得记 passed；缺命令记 blocked。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

from bugfix_contracts.repair import VerificationRun


def run_check(
    spec: dict[str, Any],
    workspace: Path,
    timeout_seconds: int = 120,
    *,
    log_dir: Path | None = None,
) -> VerificationRun:
    """跑一条已声明的检查命令。cwd 必须落在候选工作区内。"""
    command = list(spec.get("command") or [])
    workspace = Path(workspace).resolve()
    cwd = _constrained_cwd(spec.get("cwd"), workspace)
    timeout = int(spec.get("timeoutSeconds") or timeout_seconds)
    suggested = bool(spec.get("suggested"))
    archive = Path(log_dir) if log_dir is not None else None
    if suggested:
        return VerificationRun(
            command=command,
            cwd=str(cwd),
            timeoutSeconds=timeout,
            result="not_run",
            coverage="suggested_only",
        )
    if not command:
        return VerificationRun(
            command=command,
            cwd=str(cwd),
            timeoutSeconds=timeout,
            result="blocked",
            coverage="empty_command",
        )
    bin_name = Path(command[0])
    explicit_path = command[0] != bin_name.name
    executable = shutil.which(str(cwd / bin_name) if explicit_path else str(bin_name))
    if executable is None:
        return VerificationRun(
            command=command,
            cwd=str(cwd),
            timeoutSeconds=timeout,
            result="blocked",
            coverage="missing_binary",
            logRef=_write_log(workspace, f"Executable not found: {command[0]}", archive=archive),
        )
    log_ref = _new_log(workspace, archive)
    exit_code = None
    with log_ref.open("wb") as log:
        try:
            proc = subprocess.run(
                [executable, *command[1:]],
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
            exit_code = proc.returncode
            result = "passed" if exit_code == 0 else "failed"
            coverage = "executed"
        except subprocess.TimeoutExpired:
            result, coverage = "blocked", "timeout"
            log.write(f"\nTimed out after {timeout} seconds.\n".encode("utf-8"))
        except OSError as err:
            result, coverage = "blocked", "exec_error"
            log.write(str(err).encode("utf-8", errors="replace"))
    return VerificationRun(
        command=command,
        cwd=str(cwd),
        timeoutSeconds=timeout,
        exitCode=exit_code,
        result=result,
        coverage=coverage,
        logRef=str(log_ref),
    )


def _constrained_cwd(spec_cwd: Any, workspace: Path) -> Path:
    """相对路径相对候选目录；越出候选则钳回候选，不改写执行记录。"""
    if not spec_cwd:
        return workspace
    raw = Path(str(spec_cwd))
    cand = raw if raw.is_absolute() else (workspace / raw)
    try:
        resolved = cand.resolve()
        resolved.relative_to(workspace)
        return resolved
    except (ValueError, OSError):
        return workspace


def _new_log(workspace: Path, archive: Path | None) -> Path:
    dest_dir = archive if archive is not None else workspace / ".bugfix" / "check-logs"
    dest_dir.mkdir(parents=True, exist_ok=True)
    return dest_dir / f"{uuid4().hex[:12]}.log"


def _write_log(workspace: Path, text: str, *, archive: Path | None = None) -> str:
    dest = _new_log(workspace, archive)
    dest.write_text(text, encoding="utf-8")
    return str(dest)
