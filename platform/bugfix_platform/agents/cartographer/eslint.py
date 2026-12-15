"""Project-local ESLint, with explicit coverage of the selected files."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from bugfix_contracts.code_knowledge import VerifyCommand


def scoped_flags(command: VerifyCommand) -> list[str] | None:
    """Only replace simple scan roots. Never reinterpret a shell script or drop options."""
    if command.kind != "lint" or command.files or not command.command.startswith("eslint "):
        return None
    try:
        args = iter(shlex.split(command.command)[1:])
    except ValueError:
        return None
    flags = []
    for arg in args:
        if arg == "--ext":
            # Explicit file arguments already specify the extensions.
            if not re.fullmatch(r"[\w.,]+", next(args, "")):
                return None
        elif arg in {"--max-warnings", "--config", "-c"}:
            value = next(args, "")
            if not re.fullmatch(r"[\w./-]+", value) or Path(value).anchor or ".." in Path(value).parts:
                return None
            flags.extend([arg, value])
        elif arg == "--quiet":
            flags.append(arg)
        elif arg.startswith("-") or not re.fullmatch(r"[\w./-]+", arg) or ".." in Path(arg).parts:
            return None
    return flags


def local_cli(cwd: Path, project: Path) -> Path | None:
    for directory in (cwd, *cwd.parents):
        if not directory.is_relative_to(project):
            break
        cli = directory / "node_modules/eslint/bin/eslint.js"
        if cli.is_file():
            return cli
    return None


def diagnostic(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return next((s for s in lines if re.search(
        r"ERR_MODULE_NOT_FOUND|Cannot find (?:module|package)|Error:|timed out|ignored", s, re.I,
    )), lines[0] if lines else "no diagnostic")[:320]


def run_eslint(cwd: Path, project: Path, flags: list[str], files: list[str], *,
               timeout: int, env: dict[str, str], probe: bool = False) -> tuple[str, int | None, str]:
    """Execute argv without a shell. Match every result to a requested path."""
    cli, node = local_cli(cwd, project), shutil.which("node")
    if not node or not cli:
        return "blocked", None, f"project-local ESLint or Node unavailable in {cwd}"
    args = ["--print-config", files[0]] if probe else ["--format", "json", "--", *files]
    try:
        result = subprocess.run([node, str(cli), *flags, *args], cwd=cwd, env=env,
                                capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as err:
        return "blocked", None, str(err)
    text = result.stdout.decode("utf-8", errors="replace")
    error = result.stderr.decode("utf-8", errors="replace")
    if result.returncode not in (0, 1):
        return "blocked", result.returncode, error or text
    if probe and text.strip() == "undefined":
        return "blocked", None, f"ignored or no matching config: {files[0]}"
    try:
        rows = json.loads(text)
    except ValueError:
        return "blocked", None, error or text or "ESLint did not report coverage"
    if probe:
        if isinstance(rows, dict) and result.returncode == 0:
            return "passed", 0, "configuration loaded"
        return "blocked", None, error or "ESLint configuration unavailable"
    pending = {(cwd / f).resolve(): f for f in files}
    problems = []
    ignored = []
    if not isinstance(rows, list):
        return "blocked", None, "invalid ESLint report"
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("messages"), list):
            return "blocked", None, "invalid ESLint result"
        file = pending.pop(Path(str(row.get("filePath"))).resolve(), None)
        if file is None:
            return "blocked", None, "unexpected ESLint result path"
        for message in row["messages"]:
            if not isinstance(message, dict) or not message.get("message"):
                return "blocked", None, f"invalid diagnostic for {file}"
            reason = message["message"]
            if not message.get("ruleId") and re.search(r"ignored|no matching configuration", reason, re.I):
                # 项目自己的 ignore 规则明确不覆盖这个文件：既不是环境问题，也不该替项目 --no-ignore。
                if re.search(r"matching ignore pattern", reason, re.I):
                    ignored.append(f"{file}: {reason}")
                    continue
                return "blocked", None, f"ignored: {file}: {reason}"
            if not message.get("line"):
                return "blocked", None, f"{file}: {reason}"
            severity = "error" if message.get("severity") == 2 else "warning"
            problems.append(f"{file}:{message['line']}:1 {severity} {message.get('ruleId')} {reason}")
    if pending:
        return "blocked", None, f"ESLint did not check {', '.join(pending.values())}"
    if result.returncode and not problems:
        return "blocked", None, error or "ESLint exited without diagnostics"
    if ignored and not problems:
        return "not_applicable", result.returncode, "项目 lint 配置不覆盖改动文件：" + "; ".join(ignored)
    return ("failed" if result.returncode else "passed"), result.returncode, "\n".join(problems)
