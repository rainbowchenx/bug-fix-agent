"""Agent-3 交付门禁：改码后在隔离 worktree 里跑语法 / 编译 / lint 检查。

检查项来自 Agent-2 建图时发现并试跑过的 ``verifyCommands``，加上平台自带的
JS / TS / Vue 基础语法检查。worktree 里没有 node_modules，检查期间在仓根建一个
指向源仓 node_modules 的目录联接（junction），用完即删；不装包、不复制。

判定口径（与存量问题对比）：

- 改动前跑一次、改动后跑一次，**只有新增的问题才算失败**；两侧都有效执行时，
  存量 lint 报错可以记为通过（备注说明）。
- 检查跑不起来（缺工具、缺解析器、启动失败、超时、非零且无诊断）记为
  ``blocked``，**挡自动提交**。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from bugfix_contracts.code_knowledge import CodeKnowledge, VerifyCommand
from bugfix_contracts.repair import VerificationRun
from bugfix_platform.agents.cartographer.verify import empty_test_result, expand, recognizable_diagnostics, run_command

SYNTAX_SCRIPT = Path(__file__).resolve().parents[1] / "cartographer" / "scripts" / "check-syntax.mjs"
SOURCE_EXTENSIONS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue"})


def _link_target(source: Path, relative: str) -> Optional[Path]:
    """源仓里对应的 node_modules 目录；没有就不建联接。"""
    repo = source / relative if relative not in {"", "."} else source
    return repo / "node_modules" if (repo / "node_modules").is_dir() else None


def _unlink(path: Path) -> None:
    """只摘掉目录联接本身，绝不动联接指向的源仓目录。"""
    if os.name == "nt":
        # rmdir 只删联接入口；shutil.rmtree 会跟进去删源仓的文件。
        os.rmdir(path)
    else:
        path.unlink()


@contextmanager
def linked_dependencies(checkout: Path, source: Path, repos: tuple[Path, ...]) -> Iterator[None]:
    """检查期间把源仓的 node_modules 接进 worktree；退出时只摘掉联接本身。"""
    created: list[Path] = []
    try:
        for relative in repos:
            target = _link_target(source, relative.as_posix())
            link = checkout / relative / "node_modules"
            if target is None or link.exists():
                continue
            _make_link(link, target)
            created.append(link)
        yield
    finally:
        for link in reversed(created):
            try:
                _unlink(link)
            except OSError:
                pass


def _make_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True,
                       capture_output=True)
    else:
        os.symlink(target.resolve(), link, target_is_directory=True)


def _node() -> Optional[str]:
    from shutil import which

    return which("node")


def _syntax_pass(
    node: str, repo_dir: Path, deps: Path, paths: list[str], scratch: Path, base: Optional[Path],
) -> tuple[str, Optional[dict]]:
    """对一个仓跑一遍语法检查，返回 ``(结果, 本次输出)``。

    退出码 0 / 1 是检查结果，2 是脚本自身跑不起来（解析器缺失等）——那不是通过。
    """
    listing = scratch / "files.json"
    listing.write_text(json.dumps(paths), encoding="utf-8")
    command = [node, str(SYNTAX_SCRIPT), str(repo_dir), str(listing)]
    if base is not None:
        command += ["--base", str(base)]
    if deps != repo_dir:
        command += ["--deps", str(deps)]
    try:
        done = subprocess.run(command, capture_output=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as err:
        return "blocked", None
    if done.returncode not in (0, 1):
        return "blocked", None
    try:
        return ("failed" if done.returncode else "passed"), json.loads(done.stdout or b"{}")
    except ValueError:
        return "blocked", None


def _syntax_report(payload: dict) -> str:
    added = payload.get("added") or []
    if not added:
        return ""
    return "; ".join(f"{item.get('file')}: {item.get('problem')}" for item in added)[:1500]


def syntax_check(
    checkout: Path, source: Path, files: list[tuple[str, str]], scratch: Path,
) -> list[VerificationRun]:
    """基础语法检查：JS / TS / JSX / TSX / Vue 能不能解析。

    ``files`` 是 ``(仓相对路径, 仓内文件)``。同一批文件先在源仓（改动前）上跑一遍
    作为基准，再在 worktree（改动后）上跑一遍；只有新增的解析错误才算失败。
    """
    wanted = [(repo, path) for repo, path in files
              if Path(path).suffix in SOURCE_EXTENSIONS and (checkout / repo / path).is_file()]
    if not wanted:
        return []
    node = _node()
    scratch.mkdir(parents=True, exist_ok=True)
    grouped: dict[str, list[str]] = {}
    for repo, path in wanted:
        grouped.setdefault(repo, []).append(path)
    runs: list[VerificationRun] = []
    for index, (repo, paths) in enumerate(sorted(grouped.items())):
        work = scratch / f"syntax-{index}"
        work.mkdir(parents=True, exist_ok=True)
        checkout_repo = checkout / repo if repo not in {"", "."} else checkout
        source_repo = source / repo if repo not in {"", "."} else source
        if node is None:
            runs.append(_run(["node", "check-syntax.mjs"], "blocked", "node not found", work))
            continue
        before, before_payload = _syntax_pass(
            node, source_repo, source_repo, paths, work, None,
        )
        if before == "blocked":
            runs.append(_run([node, "check-syntax.mjs"], "blocked",
                             "syntax check unavailable before the change (parser not found)", work))
            continue
        base = work / "base.json"
        base.write_text(json.dumps(before_payload or {}), encoding="utf-8")
        after, after_payload = _syntax_pass(node, checkout_repo, source_repo, paths, work, base)
        if after == "blocked":
            runs.append(_run([node, "check-syntax.mjs"], "blocked",
                             "syntax check unavailable after the change", work))
            continue
        unchecked = (after_payload or {}).get("uncheckedTemplates") or []
        note = _syntax_report(after_payload or {})
        if not unchecked or after == "failed":
            runs.append(_run(
                [node, "check-syntax.mjs", *paths], after, note or "no new syntax problem", work,
            ))
        if unchecked:
            runs.append(_run([node, "check-syntax.mjs"], "blocked",
                             "Vue compiler unavailable for " + ", ".join(unchecked), work))
    return runs


def _run(command: list[str], result: str, note: str, work: Path) -> VerificationRun:
    log = work / f"check-{len(list(work.glob('check-*.log'))) + 1}.log"
    log.write_text(note + "\n", encoding="utf-8")
    return VerificationRun(
        command=command, result=result, coverage="syntax",  # type: ignore[arg-type]
        exitCode=None if result == "blocked" else (1 if result == "failed" else 0),
        logRef=str(log),
    )


_POSITION = re.compile(r":\d+(?::\d+)?(?=\s|$)|\bline\s+\d+\b|\bcolumn\s+\d+\b|[(\[]\d+,\d+[)\]]", re.I)


# ESLint stylish prints the file once above all line:column diagnostics.
_STYLISH_POSITION = re.compile(r"^\d+:\d+\s+(?=(?:error|warning)\b)", re.I)


def _problems(output: str) -> "Counter[str]":
    """把检查输出归一成「问题 → 出现次数」。

    去掉行号 / 列号：改动让文件多一行，后面所有存量问题的行号都会顺延，
    按原文比较会把它们全部误判成新增。
    """
    counter: Counter[str] = Counter()
    heading = ""
    for line in output.splitlines():
        text = " ".join(line.split())
        if not text:
            continue
        if match := _STYLISH_POSITION.match(text):
            text = f"{heading} {text[match.end():]}"
        else:
            heading = text
        counter[_POSITION.sub("", text)] += 1
    return counter


def _without_root(output: str, root: Path) -> str:
    """把输出里的仓根绝对路径换成占位符。

    eslint 等工具打印绝对路径；源仓与 worktree 位置不同，不换的话每个存量问题
    所在文件的标题行都不一样，会被整批误判成新增。
    """
    parts = [re.escape(part) for part in root.resolve().as_posix().split("/") if part]
    if not parts:
        return output
    lead = "/" if root.resolve().as_posix().startswith("/") else ""
    pattern = re.compile(lead + r"[\\/]+".join(parts) + r"(?=[\\/]|\b|$)", re.IGNORECASE)
    return pattern.sub("<repo>", output)


def _added_problems(before: str, after: str) -> list[str]:
    """改动后多出来的问题（按归一后的文本计数，而不是逐行比较）。"""
    old, new = _problems(before), _problems(after)
    out: list[str] = []
    for text, count in new.items():
        if count > old.get(text, 0):
            out.append(text)
    return out


def _executed(outcome: tuple[str, int | None, str]) -> bool:
    """两侧都真正跑起来了才允许做存量比较。"""
    status, _code, text = outcome
    if status == "blocked":
        return False
    if status == "failed" and not recognizable_diagnostics(text):
        return False
    return True


def command_check(
    command: VerifyCommand, checkout: Path, source: Path, scratch: Path, *,
    timeout: int = 300,
) -> VerificationRun:
    """在 worktree 上跑一条仓级检查命令，与源仓（改动前）的结果对比。

    - 改动后通过 → passed
    - 两侧都有效执行、改动前就失败、改动后没有新增问题 → 存量通过（备注说明）
    - 改动后出现改动前没有的问题 → failed
    - 任一次未有效执行（缺工具/配置/启动失败/超时/无诊断的非零）→ blocked，挡自动提交
    """
    scratch.mkdir(parents=True, exist_ok=True)
    log = scratch / "check.log"
    before: tuple[str, int | None, str] | None = None
    after: tuple[str, int | None, str] | None = None
    for label, root in (("before", source), ("after", checkout)):
        cwd = _command_root(root, command)
        repo_root = root if command.repoPath in {"", "."} else root / command.repoPath
        if (not repo_root.resolve().is_relative_to(root.resolve())
                or not cwd.resolve().is_relative_to(repo_root.resolve()) or not cwd.is_dir()):
            expanded, problem = None, "cwd missing or outside repository"
        else:
            expanded, problem = expand(command, cwd)
        if problem or expanded is None:
            outcome = ("blocked", None, problem or "cwd does not exist")
        else:
            outcome = run_command(
                expanded, cwd, timeout=timeout, env={"CI": "1"}, repo_root=repo_root,
            )
        if label == "before":
            before = outcome
        else:
            after = outcome
    assert after is not None and before is not None
    executed = _executed(before) and _executed(after)
    added = _added_problems(
        _without_root(before[2], _command_root(source, command)),
        _without_root(after[2], _command_root(checkout, command)),
    ) if executed else []
    if command.kind == "test" and any(
        status == "passed" and empty_test_result(output) for status, _, output in (before, after)
    ):
        result, note = "blocked", "no tests executed"
    elif not executed:
        result = "blocked"
        note = "check could not be executed: " + "; ".join(
            f"{label}: {_first_line(outcome[2]) or outcome[0]}"
            for label, outcome in (("before", before), ("after", after))
            if not _executed(outcome)
        )
    elif after[0] == "passed":
        result = "passed"
        note = "test failed before, passed after" if command.kind == "test" and before[0] == "failed" else ""
    elif command.kind == "test" and before[0] == "failed":
        result, note = "blocked", "existing failing tests cannot establish a passing regression"
    elif before[0] == "passed" or added:
        result, note = "failed", "new problems introduced by the change: " + "; ".join(added[:5])
    else:
        result, note = "passed", "failed before the change too; no new problem (pre-existing errors)"
    log.parent.mkdir(parents=True, exist_ok=True)
    # 结论放第一行：报告与改码重试的反馈只截取日志开头。
    log.write_text(
        f"{note or result}\n\n== before ({before[0]}) ==\n{before[2]}\n\n== after ({after[0]}) ==\n{after[2]}",
        encoding="utf-8",
    )
    return VerificationRun(
        command=[command.command], result=result, coverage=command.kind,
        exitCode=after[1] if result != "blocked" else None, logRef=str(log),
        cwd=str(_command_root(checkout, command)),
    )


def _first_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:200] if lines else ""


def _command_root(root: Path, command: VerifyCommand) -> Path:
    base = root if command.repoPath in {"", "."} else root / command.repoPath
    return base / command.cwd


def platform_checks(
    knowledge: CodeKnowledge, checkout: Path, source: Path, changed: list[tuple[str, str]],
    scratch: Path, *, timeout: int = 300,
) -> list[VerificationRun]:
    """对一个候选补丁跑全部平台检查，返回可并入 ``attempt.checks`` 的记录。

    ``changed`` 是 ``(仓相对路径, 仓内文件)``。只跑补丁涉及到的仓的命令。
    语法检查的基准取自源仓，命令检查同样与源仓对比；都只把新增问题算作失败。
    """
    touched = {repo for repo, _ in changed}
    runs: list[VerificationRun] = []
    commands = []
    folders = {Path(repo) for repo in touched}
    for command in knowledge.verifyCommands:
        if command.repoPath not in touched:
            continue
        scope = Path(command.cwd)
        if scope.is_absolute() or ".." in scope.parts:
            raise ValueError("check directory outside repository")
        if not any(repo == command.repoPath and Path(path).is_relative_to(scope) for repo, path in changed):
            continue
        folder = Path(command.repoPath) / scope
        if not (checkout / folder).resolve().is_relative_to(checkout.resolve()):
            raise ValueError("check directory outside worktree")
        if (checkout / folder).is_dir():
            folders.add(folder)
        commands.append(command)
    with linked_dependencies(checkout, source, tuple(sorted(folders))):
        runs.extend(syntax_check(checkout, source, changed, scratch / "syntax"))
        for index, command in enumerate(commands):
            runs.append(command_check(
                command, checkout, source, scratch / f"cmd-{index}", timeout=timeout,
            ))
    return runs
