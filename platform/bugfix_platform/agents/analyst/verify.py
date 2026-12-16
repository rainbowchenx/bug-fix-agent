"""Agent-3 交付门禁：改码后在隔离 worktree 里跑语法 / 编译 / lint 检查。

检查项来自 Agent-2 建图时发现并试跑过的 ``verifyCommands``，加上平台自带的
JS / TS / Vue 基础语法检查。worktree 里没有 node_modules，检查期间在仓根建一个
指向源仓 node_modules 的目录联接（junction），用完即删；不装包、不复制。

基础语法必须完整通过。项目命令只比较新增问题，修改前已无法启动的命令
记录为非阻塞项。平台执行异常和修改后丢失的校验能力仍阻止交付。
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
from collections import Counter
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Iterator, Optional

from bugfix_contracts.code_knowledge import CodeKnowledge, VerifyCommand
from bugfix_contracts.repair import VerificationRun
from bugfix_platform.agents.analyst.check_environment import eslint_helpers, probe_stamp
from bugfix_platform.agents.cartographer.eslint import diagnostic, local_cli, run_eslint, scoped_flags
from bugfix_platform.agents.cartographer.verify import (
    empty_test_result, expand, expand_scripts, module_packages, process_env,
    recognizable_diagnostics, refresh_package_commands, run_command, trial_fingerprint,
)

SYNTAX_SCRIPT = Path(__file__).resolve().parents[1] / "cartographer" / "scripts" / "check-syntax.mjs"
SOURCE_EXTENSIONS = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".tsx", ".vue"})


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
    node: str, repo_dir: Path, deps: Path, paths: list[str], scratch: Path,
) -> tuple[str, Optional[dict]]:
    """对一个仓跑一遍语法检查，返回 ``(结果, 本次输出)``。

    退出码 0 / 1 是检查结果，2 是脚本自身跑不起来（解析器缺失等）——那不是通过。
    """
    listing = scratch / "files.json"
    listing.write_text(json.dumps(paths), encoding="utf-8")
    command = [node, str(SYNTAX_SCRIPT), str(repo_dir), str(listing)]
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
    return "; ".join(f"{file}: {issue}" for file, issues in payload["files"].items() for issue in issues)[:1500]


def _invalid_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant {value}")


def _json_syntax(root: Path, paths: list[str], work: Path) -> VerificationRun:
    problems = []
    for name in paths:
        path = root / name
        try:
            text = path.read_text(encoding="utf-8-sig")
            if path.suffix.lower() == ".jsonc" or re.fullmatch(r"(?:ts|js)config(?:\..+)?\.json", path.name):
                text = _strip_json_comments(text)
            json.loads(text, parse_constant=_invalid_constant)
        except ValueError as err:
            problems.append(f"{name}: {err}")
        except (OSError, RecursionError) as err:
            return _run(["json", *paths], "blocked", f"{name}: {err}", work)
    return _run(["json", *paths], "failed" if problems else "passed",
                "; ".join(problems) or "valid JSON", work)


def syntax_check(
    checkout: Path, source: Path, files: list[tuple[str, str]], scratch: Path,
    *, dependencies: Path | None = None,
) -> list[VerificationRun]:
    """Require every retained or newly added source file to parse on the final candidate."""
    grouped: dict[str, list[str]] = {}
    for repo, name in files:
        if Path(name).suffix.lower() not in SOURCE_EXTENSIONS | {".json", ".jsonc"}:
            continue
        if not (checkout / repo / name).exists() and (source / repo / name).is_file():
            continue  # Deleted file.
        grouped.setdefault(repo, []).append(name)
    runs: list[VerificationRun] = []
    for index, (repo, names) in enumerate(sorted(grouped.items())):
        work = scratch / f"syntax-{index}"
        work.mkdir(parents=True, exist_ok=True)
        root = checkout / repo
        paths = [p for p in names if Path(p).suffix.lower() in SOURCE_EXTENSIONS]
        data = [p for p in names if Path(p).suffix.lower() in {".json", ".jsonc"}]
        if data:
            runs.append(_json_syntax(root, data, work))
        if not paths:
            continue
        node = _node()
        command = [node or "node", "check-syntax.mjs", *paths]
        if not node or not all((root / path).is_file() for path in paths):
            runs.append(_run(command, "blocked", "node or candidate file not found", work))
            continue
        status, payload = _syntax_pass(node, root, (dependencies or source) / repo, paths, work)
        if status == "blocked" or not isinstance(payload, dict):
            runs.append(_run(command, "blocked", "syntax check unavailable (parser not found or failed)", work))
            continue
        checked = payload.get("files")
        unchecked = payload.get("uncheckedTemplates")
        if (not isinstance(checked, dict) or set(checked) != set(paths)
                or not all(isinstance(errors, list) for errors in checked.values())
                or not isinstance(unchecked, list) or not all(isinstance(p, str) for p in unchecked)):
            runs.append(_run(command, "blocked", "incomplete syntax coverage", work))
            continue
        if any(checked.values()):
            status = "failed"
        if not unchecked or status == "failed":
            runs.append(_run(command, status, _syntax_report(payload) or status, work))
        if unchecked:
            runs.append(_run(command, "blocked", "Vue compiler unavailable for " + ", ".join(unchecked), work))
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
    timeout: int = 300, lint_files: list[str] | None = None,
) -> VerificationRun:
    """在 worktree 上跑一条仓级检查命令，与源仓（改动前）的结果对比。

    - 改动后通过 → passed
    - 两侧都有效执行、改动前就失败、改动后没有新增问题 → 存量通过（备注说明）
    - 改动后出现改动前没有的问题 → failed
    - 基准上无法执行的项目检查只记录提醒。改动后才无法执行仍然阻止提交。
    """
    scratch.mkdir(parents=True, exist_ok=True)
    log = scratch / "check.log"
    before: tuple[str, int | None, str] | None = None
    after: tuple[str, int | None, str] | None = None
    tools = []
    flags = scoped_flags(command) if lint_files is not None else None
    recorded = ["eslint", *flags, "--", *lint_files] if flags is not None else [command.command]

    def unavailable(detail: str) -> VerificationRun:
        log.write_text(f"baseline unavailable: {_first_line(detail)}\n== before (blocked) ==\n{detail}",
                       encoding="utf-8")
        return VerificationRun(command=recorded, cwd=str(_command_root(checkout, command)),
                               result="blocked", coverage=command.kind, logRef=str(log),
                               blocking=False, reason="baseline_unavailable")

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
        elif (
            label == "before" and lint_files is None and command.trial == "blocked"
            and command.trialFingerprint and command.trialFingerprint == trial_fingerprint(command, cwd, repo_root)
            and command.trialFingerprint == trial_fingerprint(
                command, _command_root(checkout, command), checkout / command.repoPath)
        ):
            return unavailable(command.note)
        elif flags is not None:
            cli = local_cli(cwd, repo_root)
            if cli:
                manifest = cli.parent.parent / "package.json"
                version = json.loads(manifest.read_text(encoding="utf-8")).get("version") if manifest.is_file() else "?"
                tools.append(f"{label}: {cwd} ESLint {version} ({cli.resolve()})")
            files = [name for name in lint_files if (cwd / name).is_file()]
            if files:
                outcome = run_eslint(
                    cwd, repo_root, flags, files, timeout=timeout,
                    env=process_env(cwd, repo_root=repo_root, extra={"CI": "1"}),
                )
            elif label == "before":
                outcome = ("passed", 0, "")  # All files are new.
            else:
                outcome = ("blocked", None, "no remaining file to lint")
        elif lint_files is not None and re.search(r"\beslint\b", expand_scripts(expanded, cwd)):
            # An opaque wrapper may report exit 0 without checking a single target.
            # Do not let it download or fall back to an unrelated system installation.
            problem = ("project-local ESLint missing" if not local_cli(cwd, repo_root)
                       else "cannot verify per-file coverage of this ESLint wrapper")
            outcome = ("blocked", None, problem)
        else:
            outcome = run_command(
                expanded, cwd, timeout=timeout, env={"CI": "1"}, repo_root=repo_root,
            )
        if label == "before":
            status, _, detail = outcome
            # Only actual project runs qualify. Platform refusals, bad paths and
            # malformed per-file reports must not silently remove coverage.
            if (command.kind == "test" and problem and problem.startswith("unit test script missing")
                    and not (cwd / "package.json").is_file()):
                return unavailable(problem)
            if command.kind == "test" and status == "passed" and empty_test_result(detail):
                return unavailable("no tests executed")
            if (not _executed(outcome) and not problem
                    and not detail.startswith(("refused:", "invalid ESLint", "unexpected ESLint",
                                               "ESLint did not check", "invalid diagnostic"))):
                return unavailable(detail)
            before = outcome
        else:
            after = outcome
    assert after is not None and before is not None
    executed = _executed(before) and _executed(after)
    added = _added_problems(
        _without_root(before[2], _command_root(source, command)),
        _without_root(after[2], _command_root(checkout, command)),
    ) if executed else []
    not_applicable = [outcome for outcome in (before, after) if outcome[0] == "not_applicable"]
    if not_applicable and not any(outcome[0] in {"blocked", "failed"} for outcome in (before, after)):
        # 项目自己的 ignore 规则不覆盖改动文件：不是环境问题，也不参与门禁，报告里写清楚。
        result, note = "not_applicable", _first_line(not_applicable[0][2])
    elif command.kind == "test" and any(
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
    elif flags is not None and added:
        result, note = "failed", "new ESLint diagnostics: " + "; ".join(added[:5])
    elif after[0] == "passed":
        result = "passed"
        note = "test failed before, passed after" if command.kind == "test" and before[0] == "failed" else ""
    elif command.kind == "test" and before[0] == "failed":
        result, note = "blocked", "existing failing tests cannot establish a passing regression"
    elif (before[0] == "passed" and flags is None) or added:
        result, note = "failed", "new problems introduced by the change: " + "; ".join(added[:5])
    else:
        result, note = "passed", "failed before the change too; no new problem (pre-existing errors)"
    log.parent.mkdir(parents=True, exist_ok=True)
    # 结论放第一行：报告与改码重试的反馈只截取日志开头。
    details = "\n".join(tools)
    log.write_text(
        f"{note or result}\n{details}\n== before ({before[0]}) ==\n{before[2]}\n\n== after ({after[0]}) ==\n{after[2]}",
        encoding="utf-8",
    )
    return VerificationRun(
        command=recorded,
        result=result, coverage=command.kind,
        exitCode=after[1] if result != "blocked" else None, logRef=str(log),
        cwd=str(_command_root(checkout, command)),
    )


def _first_line(text: str) -> str:
    return diagnostic(text) if text.strip() else ""


def _command_root(root: Path, command: VerifyCommand) -> Path:
    base = root if command.repoPath in {"", "."} else root / command.repoPath
    return base / command.cwd


def _glob_matches(pattern: str, name: str) -> bool:
    """改动文件是否可能被 ``cwd.glob(pattern)`` 选中。

    保守取向：宁可多选一条命令，也不能把真正覆盖到改动文件的检查漏掉。
    ``fnmatch`` 的 ``*`` 会跨目录，所以 ``**/*.py`` 能匹配 ``a/b.py``；
    顶层文件靠去掉 ``**/`` 前缀补上。
    """
    return fnmatch.fnmatchcase(name, pattern) or (
        pattern.startswith("**/") and fnmatch.fnmatchcase(name, pattern[3:])
    )


def _strip_json_comments(text: str) -> str:
    """tsconfig 允许注释；按字符串感知的方式去掉，避免把 ``"http://…"`` 截断。"""
    out: list[str] = []
    index, size = 0, len(text)
    quote = ""
    while index < size:
        char = text[index]
        if quote:
            out.append(char)
            if char == "\\" and index + 1 < size:
                out.append(text[index + 1])
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "\"'":
            quote = char
            out.append(char)
            index += 1
            continue
        if char == "/" and index + 1 < size and text[index + 1] == "/":
            out.append(" ")
            while index < size and text[index] != "\n":
                index += 1
            continue
        if char == "/" and index + 1 < size and text[index + 1] == "*":
            index += 2
            while index + 1 < size and not (text[index] == "*" and text[index + 1] == "/"):
                index += 1
            if index + 1 >= size:
                raise ValueError("unterminated JSONC comment")
            index += 2
            out.append(" ")
            continue
        out.append(char)
        index += 1
    # Strip trailing commas outside strings only. A lone comma is not valid.
    return re.sub(r'"(?:\\.|[^"\\])*"|(?<=[\w"\]}])\s*,(?=\s*[}\]])',
                  lambda m: m[0] if m[0].startswith('"') else "", "".join(out))


def _read_jsonc(path: Path) -> dict | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        data = json.loads(_strip_json_comments(text))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _tsconfig_patterns(package: Path) -> list[str] | None:
    """包内 tsconfig 声明的 ``include`` / ``files`` 通配（相对 tsconfig 所在目录）。"""
    patterns: list[str] = []
    found = False
    for config in sorted(package.glob("tsconfig*.json")):
        data = _read_jsonc(config)
        if data is None:
            continue
        found = True
        for key in ("include", "files"):
            value = data.get(key)
            if isinstance(value, list):
                patterns.extend(item for item in value if isinstance(item, str))
    return patterns if found else None


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """TypeScript 风格的通配：``**/`` 匹配零层或多层目录，``*`` 不跨目录。"""
    parts: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(parts))


def _covered_by_tsconfig(package: Path, name: str, scope: str) -> bool:
    """改动文件不在命令的 cwd 下，但被该包的 tsconfig 显式纳入（例如 ``../common/*``）。"""
    if not package.is_dir():
        return False
    patterns = _tsconfig_patterns(package)
    if not patterns:
        return False
    relative = os.path.relpath(name, scope).replace("\\", "/")
    return any(_glob_regex(pattern).fullmatch(relative) for pattern in patterns)


def check_scope(
    knowledge: CodeKnowledge, source: Path, changed: list[tuple[str, str]],
) -> tuple[list[tuple[str, str]], list[tuple[VerifyCommand, list[str]]]]:
    """Translate Git-local paths once. Never change Git ownership for delivery."""
    micro = knowledge.cartographyProfile == "micro_frontend"
    projects = {Path(rr.path) for rr in knowledge.repoRoots}
    owners = {project: project for project in projects}
    for project in projects if micro else ():
        if project.anchor or ".." in project.parts or not (source / project).resolve().is_relative_to(source.resolve()):
            raise ValueError("project outside workspace")
        for child, package in module_packages(source / project).items():
            owners[project / child] = project / package
    mapped = []
    for owner, name in changed:
        git_root = Path(owner)
        path = git_root / name
        if git_root.anchor or Path(name).anchor or ".." in path.parts:
            raise ValueError("invalid verification path")
        if micro and git_root not in owners:
            raise ValueError(f"undetermined package for {owner}")
        project = owners.get(git_root, git_root)
        mapped.append((project.as_posix(), path.relative_to(project).as_posix()))
    selected = []
    seen = set()
    commands = (refresh_package_commands(source, mapped, knowledge.verifyCommands)
                if micro else knowledge.verifyCommands)
    for command in commands:
        scope = Path(command.cwd)
        if scope.anchor or ".." in scope.parts:
            raise ValueError("check directory outside repository")
        paths = sorted({Path(name).relative_to(scope).as_posix() for repo, name in mapped
                        if repo == command.repoPath and Path(name).is_relative_to(scope)})
        outside: list[str] = []
        if command.kind == "compile":
            # 包外的共享目录（Electron 客户端常见：仓根的 common/ 被两个包引用）不在
            # cwd 下，按目录包含判断会漏掉它的类型检查。tsconfig 显式 include 到就选。
            package = source / command.repoPath / scope
            outside = sorted(
                name for repo, name in mapped
                if repo == command.repoPath and not Path(name).is_relative_to(scope)
                and _covered_by_tsconfig(package, name, scope.as_posix())
            )
        if command.files:
            # expand() 会按 cwd.glob(command.files) 取文件。改动文件一个都不匹配时，
            # 这条命令与本次补丁无关——实测 **/*.py 会被一次 .vue 改动选中，
            # 然后在源仓侧撞 Windows 命令行长度上限、在 worktree 侧报 no file matches。
            paths = [name for name in paths if _glob_matches(command.files, name)]
        key = (command.repoPath, command.cwd, command.kind, command.command, command.files)
        if (paths or outside) and key not in seen:
            selected.append((command, paths))
            seen.add(key)
    return mapped, selected


@contextmanager
def check_environment(source, root, mapped, selected, micro):
    folders = {Path(repo) for repo, _ in mapped}
    folders.update(Path(cmd.repoPath) / cmd.cwd for cmd, _ in selected)
    for base in (source, root):
        for folder in folders:
            if (base / folder).resolve() != base.resolve() / folder:
                raise ValueError(f"unsafe project directory: {folder}")
        for repo, name in mapped:
            if not (base / repo / name).resolve().is_relative_to((base / repo).resolve()):
                raise ValueError("verification file outside project")
    with ExitStack() as stack:
        if root != source:
            stack.enter_context(linked_dependencies(root, source, tuple(sorted(folders))))
            if micro:
                for folder in {Path(cmd.repoPath) / cmd.cwd for cmd, _ in selected if cmd.kind == "lint"}:
                    stack.enter_context(eslint_helpers(source / folder, root / folder))
        yield


def preview_checks(knowledge: CodeKnowledge, checkout: Path, source: Path,
                   targets: tuple[Path, ...], repos: tuple[Path, ...], *, cache: dict | None = None) -> list[dict]:
    """Ask the same project as final verification. Never treat a probe as a candidate check."""
    planned = []
    for path in targets:
        owner = max((p for p in repos if path.is_relative_to(p)), key=lambda p: len(p.parts), default=Path("."))
        planned.append((owner.as_posix(), path.relative_to(owner).as_posix()))
    try:
        mapped, selected = check_scope(knowledge, source, planned)
        checks = []
        with check_environment(source, checkout, mapped, selected, True):
            for command, paths in selected:
                info = command.model_dump(include={"repoPath", "cwd", "command", "kind", "trial"})
                info["files"] = paths
                flags = scoped_flags(command)
                if flags is not None and paths:
                    cwd = _command_root(checkout, command)
                    project = checkout / command.repoPath
                    key = (cwd, command.command, paths[0], probe_stamp(
                        _command_root(source, command), cwd, cwd / paths[0],
                    ))
                    if cache is not None and key in cache:
                        status, detail = cache[key]
                    else:
                        status, _, detail = run_eslint(
                            cwd, project, flags, paths[:1], timeout=20, probe=True,
                            env=process_env(cwd, repo_root=project, extra={"CI": "1"}),
                        )
                        detail = diagnostic(detail)
                        if cache is not None:
                            cache[key] = (status, detail)
                    info.update(probe=status, detail=detail)
                checks.append(info)
        return checks
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as err:
        return [{"probe": "blocked", "detail": str(err)[:320]}]


def platform_checks(
    knowledge: CodeKnowledge, checkout: Path, source: Path, changed: list[tuple[str, str]],
    scratch: Path, *, timeout: int = 300, baseline: Path | None = None,
) -> list[VerificationRun]:
    """Compare a candidate to this ticket's frozen input, borrowing tools only from source."""
    micro = knowledge.cartographyProfile == "micro_frontend"
    # 冻结输入副本比实时源仓可靠：多仓联动时中途有人改过任一仓，前后对比的基准会漂。
    before = baseline if baseline is not None and baseline.is_dir() else source
    mapped, selected = check_scope(knowledge, source, changed)
    runs = []
    with ExitStack() as stack:
        for root in dict.fromkeys([before, checkout]):
            stack.enter_context(check_environment(source, root, mapped, selected, micro))
        runs.extend(syntax_check(checkout, before, mapped, scratch / "syntax", dependencies=source))
        for index, (command, paths) in enumerate(selected):
            files = None
            if micro and command.kind == "lint":
                files = [path for path in paths if Path(path).suffix in SOURCE_EXTENSIONS]
                if not files and scoped_flags(command) is not None:
                    continue
            runs.append(command_check(
                command, checkout, before, scratch / f"cmd-{index}", timeout=timeout, lint_files=files,
            ))
    return runs
