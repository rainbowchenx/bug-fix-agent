"""改码后必须通过的检查命令（语法 / 编译 / lint / 单测）：程序发现 → 试跑 → 供模型校准。

建图时在源仓上试跑一次；Agent-3 交付补丁前在隔离 worktree 上重跑一遍。
两处共用 :func:`run_command`。build 不在内。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from bugfix_contracts.code_knowledge import VerifyCommand, VerifyTrial, mutating_reason
from bugfix_platform.agents.cartographer.eslint import diagnostic, run_eslint, scoped_flags

# npm 脚本名 → 检查类别。``build*`` / ``dev*`` / ``start`` / ``serve`` 不取。
_SCRIPT_KINDS: dict[str, str] = {
    "lint": "lint",
    "type-check": "compile", "typecheck": "compile", "check-types": "compile",
    "tsc": "compile", "compile": "compile",
}
# 名字本身说明「只修复 / 只处理暂存区 / 持续运行」的脚本不是检查。
_NOT_A_CHECK = re.compile(r"(?:^|[:_-])(?:fix|staged|watch|serve|start|dev|build)(?:$|[:_-])")
_FIX_FLAG = re.compile(r"\s--(?:fix|fix-dry-run)\b")
_SKIP_DIRS = {
    "node_modules", ".git", ".venv", "venv", "__pycache__",
    "dist", "build", ".bugfix", ".codegraph",
}
_SOURCE_EXTS = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue"}


def _script_kind(name: str) -> Optional[str]:
    if _NOT_A_CHECK.search(name):
        return None
    return _SCRIPT_KINDS.get(name.split(":")[0].strip().lower())


def _deps(pkg: dict) -> dict:
    out: dict = {}
    for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies",
                "autoDependencies"):
        value = pkg.get(key)
        if isinstance(value, dict):
            out.update(value)
    return out


def _read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _installed(repo: Path, package: str) -> bool:
    return (repo / "node_modules" / package / "package.json").is_file()


def _walk_sources(repo: Path, limit: int = 20000):
    """产出仓内源文件路径；依赖、产物与工具目录不进。"""
    seen = 0
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            seen += 1
            if seen > limit:
                return
            if Path(name).suffix in _SOURCE_EXTS or name.endswith(".py"):
                yield Path(dirpath) / name


def _rel(repo: Path, root: Path) -> str:
    return repo.relative_to(root).as_posix() if repo != root else "."


def workspace_dirs(repo: Path, pkg: dict) -> list[Path]:
    """Discover declared packages without traversing other repositories or dependencies."""
    patterns = pkg.get("workspaces", [])
    if isinstance(patterns, dict):
        patterns = patterns.get("packages", [])
    patterns = list(patterns) if isinstance(patterns, list) else []
    pnpm = repo / "pnpm-workspace.yaml"
    if pnpm.is_file():
        # Only the simple packages list. Do not infer packages from other YAML sections.
        lines = pnpm.read_text(encoding="utf-8", errors="replace").splitlines()
        in_packages = False
        for line in lines:
            line = line.split("#", 1)[0].rstrip()
            if line.lstrip().startswith("- ") and in_packages:
                patterns.append(line.strip()[2:].strip(" '\""))
            elif line and not line[0].isspace():
                in_packages = line == "packages:"
    found = {repo: None}
    excluded = set()
    for pattern in patterns:
        if not isinstance(pattern, str):
            continue
        name = pattern.removeprefix("!").strip("/")
        if not name or Path(pattern.lstrip("!")).anchor or ".." in Path(name).parts or "**" in name:
            continue
        for child in sorted(repo.glob(name)):
            if (any(part in _SKIP_DIRS for part in child.relative_to(repo).parts)
                    or not child.resolve().is_relative_to(repo.resolve()) or not (child / "package.json").is_file()):
                continue
            if pattern.startswith("!"):
                excluded.add(child)
            else:
                found[child] = None
    return [p for p in found if p not in excluded]


def nested_package_dirs(repo: Path, *, depth: int = 2) -> list[Path]:
    """仓根没有 package.json 时的兜底：浅层找嵌套包。

    只在「仓根既没有 package.json、也没有 pnpm-workspace.yaml」时使用，所以不会改变
    已有根清单的仓的行为。跳过依赖 / 产物 / 隐藏目录，也跳过嵌套 git 仓——那是另一个
    仓根，不是这个仓的包。
    """
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(repo):
        current = Path(dirpath)
        level = len(current.relative_to(repo).parts)
        if level >= depth:
            dirnames[:] = []
        dirnames[:] = [
            name for name in dirnames
            if name not in _SKIP_DIRS and not name.startswith(".")
            and not (current / name / ".git").exists()
        ]
        if level and "package.json" in filenames:
            found.append(current)
    return sorted(found)


def _package_manager(pkg_dir: Path, repo: Path) -> str:
    for directory in dict.fromkeys((pkg_dir, repo)):
        package = _read_json(directory / "package.json") or {}
        name = str(package.get("packageManager", "")).partition("@")[0]
        if name in {"npm", "pnpm", "yarn", "bun"}:
            return name
        for lock, manager in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"),
                              ("bun.lockb", "bun"), ("package-lock.json", "npm")):
            if (directory / lock).is_file():
                return manager
    return "pnpm" if (repo / "pnpm-workspace.yaml").is_file() else "npm"


# Only one-shot unit tests. No dev server, snapshot update, watch or generic e2e scripts.
_UNIT_TEST = re.compile(
    r"(?:vitest run|jest|vue-cli-service test:unit|node --test)"
    r"(?: (?:--ci|--runInBand|--silent|--no-cache|--watch=false|(?:\./)?[\w][\w./-]*))*"
)


def _unit_script(scripts: dict, name: str) -> bool:
    body = scripts.get(name)
    return (
        name in {"test", "test:unit", "test:bugfix"}
        and isinstance(body, str) and bool(_UNIT_TEST.fullmatch(body.strip()))
        and ".." not in body and not scripts.get("pre" + name) and not scripts.get("post" + name)
    )


_NPM_RUN = re.compile(r"(?:^|[\s;&|(])(?:npm|pnpm|yarn|bun)\s+run\s+([\w@/:.-]+)")


def expand_scripts(command: str, cwd: Path, *, depth: int = 0) -> str:
    """把命令里的 ``npm run <name>`` 换成 package.json 里该脚本的正文（递归到上限）。

    脚本名可以骗过只看命令文本的检查（``npm run lint:fix && eslint src`` 里没有
    ``--fix``），展开正文后再判一次才看得出它会改文件。
    """
    if depth > 4:
        return command
    pkg = _read_json(cwd / "package.json")
    scripts = pkg.get("scripts") if pkg and isinstance(pkg.get("scripts"), dict) else {}
    if not scripts:
        return command

    def replace(match: re.Match[str]) -> str:
        body = scripts.get(match.group(1))
        if not isinstance(body, str):
            return match.group(0)
        name = match.group(1)
        parts = (scripts.get("pre" + name), body, scripts.get("post" + name))
        return " " + " && ".join(expand_scripts(part, cwd, depth=depth + 1)
                                   for part in parts if isinstance(part, str)) + " "

    return _NPM_RUN.sub(replace, command)


def unsafe_reason(command: str, cwd: Path) -> Optional[str]:
    """命令（含展开后的脚本正文）会改文件 / 装包 / 起服务 / 写 git 的理由；安全返回 None。"""
    return mutating_reason(command) or mutating_reason(expand_scripts(command, cwd))


def _package_commands(pkg_dir: Path, *, repo: Path, root: Path,
                      micro_frontend: bool = False) -> list[VerifyCommand]:
    """一个 package.json 所在目录能提供的检查命令。"""
    pkg = _read_json(pkg_dir / "package.json")
    if not pkg:
        return []
    repo_rel = _rel(repo, root)
    cwd = pkg_dir.relative_to(repo).as_posix() or "."
    out: list[VerifyCommand] = []
    scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}

    def add(kind: str, command: str, source: str, note: str = "") -> None:
        where = repo_rel if cwd == "." else f"{repo_rel}/{cwd}"
        out.append(VerifyCommand(
            id=kind if where == "." else f"{kind}@{where}",
            kind=kind, command=command,
            repoPath=repo_rel, cwd=cwd, source=source, note=note,
        ))

    manager = _package_manager(pkg_dir, repo)
    test_name = next((name for name in ("test:bugfix", "test:unit", "test") if _unit_script(scripts, name)), None)
    for name in sorted(scripts):
        if not re.fullmatch(r"[\w:.-]+", name):
            continue
        kind = _script_kind(name)
        if name == test_name:
            kind = "test"
        if kind is None:
            continue
        body = str(scripts[name]).strip()
        if re.match(r"^(?:vue-)?tsc(?:\s|$)", body) and "--noEmit" not in body.split():
            # Compiling without --noEmit can create output files in the source checkout.
            continue
        if kind == "lint" and body in {"vue-cli-service lint", "vue-cli-service lint --no-fix"}:
            if "@vue/cli-service" in _deps(pkg) or _installed(pkg_dir, "@vue/cli-service"):
                add("lint", "vue-cli-service lint --no-fix", source="script")
            continue
        if (micro_frontend and kind == "lint" and body.startswith("eslint ")
                and not scripts.get("pre" + name) and not scripts.get("post" + name)
                and not unsafe_reason(body, pkg_dir)):
            direct = VerifyCommand(id=name, kind=kind, command=body)
            if scoped_flags(direct) is not None:
                add(kind, body, source="script")
                continue
        if _FIX_FLAG.search(body):
            # 带 --fix 的脚本不能经 npm run 调用（会把 --fix 一起跑掉）。脚本是
            # 「<工具> <参数>」这种直接形态时改为直接调工具并去掉 --fix，其余不取。
            stripped = _FIX_FLAG.sub("", body).strip()
            tool, _, args = stripped.partition(" ")
            if tool not in {"eslint", "tsc", "vue-tsc"} or not args:
                continue
            if unsafe_reason(f"{tool} {args}", pkg_dir):
                continue
            add(kind, f"{tool} {args}", source="script",
                note=f"package.json script {name!r} declares --fix; run without it")
        elif unsafe_reason(f"{manager} run {name}", pkg_dir):
            # 正文里串了修复 / 改写 / git 写命令，名字看不出来；宁可不取，不在源仓上跑。
            continue
        else:
            add(kind, f"{manager} run {name}", source="script")
    return out


_ESLINT_CONFIGS = (".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json", ".eslintrc.yml",
                   ".eslintrc.yaml", "eslint.config.js", "eslint.config.mjs", "eslint.config.cjs")
_TSCONFIGS = ("tsconfig.json",)


def _config_commands(pkg_dir: Path, *, repo: Path, root: Path, files: list[Path]) -> list[VerifyCommand]:
    """没有可用脚本时，按磁盘配置与已装依赖推断编译 / lint 命令。"""
    pkg = _read_json(pkg_dir / "package.json") or {}
    deps = _deps(pkg)
    repo_rel = _rel(repo, root)
    cwd = pkg_dir.relative_to(repo).as_posix() or "."
    has = lambda name: name in deps or _installed(pkg_dir, name)  # noqa: E731
    out: list[VerifyCommand] = []

    def add(kind: str, command: str, note: str = "") -> None:
        where = repo_rel if cwd == "." else f"{repo_rel}/{cwd}"
        out.append(VerifyCommand(
            id=kind if where == "." else f"{kind}@{where}",
            kind=kind, command=command, repoPath=repo_rel, cwd=cwd, source="config", note=note,
        ))

    if any((pkg_dir / name).is_file() for name in _TSCONFIGS) and (
        has("typescript") or has("vue-tsc")
    ):
        add("compile", "vue-tsc --noEmit" if has("vue-tsc") else "tsc --noEmit")
    if any((pkg_dir / name).is_file() for name in _ESLINT_CONFIGS) and has("eslint"):
        targets = sorted({p.relative_to(pkg_dir).parts[0] for p in files
                          if p.is_relative_to(pkg_dir) and p.suffix in _SOURCE_EXTS})
        if not all(re.fullmatch(r"[\w.][\w.-]*", target) for target in targets):
            targets = []
        add("lint", "eslint " + " ".join(targets) if targets else "eslint .")
    return out


def _python_command(repo: Path, root: Path, files: list[Path]) -> Optional[VerifyCommand]:
    """Python 仓：逐文件做字节码编译检查，``-B`` 不写 .pyc。

    命令里不能写死 ``sys.executable``：它会被持久化进 ``code-knowledge.json``，
    换一台机器或换一个虚拟环境就指向不存在的解释器（实测存下过
    ``…\\.langgraph\\agents\\<uuid>\\venv\\Scripts\\python.exe``）。改用 ``python``，
    由 ``process_env()`` 把项目本地 ``.bin`` 优先的 PATH 交给子进程解析。
    """
    if not any(f.suffix == ".py" for f in files):
        return None
    return VerifyCommand(
        id="compile", kind="compile", command="python -B -m compileall -q",
        repoPath=_rel(repo, root), cwd=".", source="config", note="python bytecode compile",
        files="**/*.py",
    )


def declared_modules(repo: Path) -> set[Path]:
    manifest = repo / ".gitmodules"
    if not manifest.is_file() or manifest.is_symlink():
        return set()
    paths = set()
    for name in re.findall(r"^\s*path\s*=\s*(.+?)\s*$", manifest.read_text(
            encoding="utf-8", errors="replace"), re.M):
        rel = Path(name.strip('"').replace("\\", "/"))
        if rel.parts and not rel.anchor and ".." not in rel.parts and (
                repo / rel).resolve() == repo.resolve() / rel:
            paths.add(rel)
    return paths


def module_packages(repo: Path) -> dict[Path, Path]:
    """Map a declared child to its npm project. Never infer across adjacent repos."""
    pkg = _read_json(repo / "package.json")
    workspaces = set(workspace_dirs(repo, pkg or {}))
    result = {}
    for child in declared_modules(repo):
        folder = repo / child
        if not folder.is_dir():
            continue
        if (folder / "package.json").is_file():
            result[child] = Path(".") if folder in workspaces else child
        elif pkg is not None and not any((folder / name).exists() for name in (
                "node_modules", "pnpm-workspace.yaml", "package-lock.json", "yarn.lock",
                "pnpm-lock.yaml", *_ESLINT_CONFIGS)):
            result[child] = Path(".")
    return result


def refresh_package_commands(source: Path, mapped: list[tuple[str, str]],
                             commands: list[VerifyCommand]) -> list[VerifyCommand]:
    """Recover missing checks from current manifests on resume, without rescanning the tree."""
    out = list(commands)
    for owner in sorted({repo for repo, _ in mapped}):
        repo = source / owner
        files = [repo / name for project, name in mapped if project == owner]
        for package in workspace_dirs(repo, _read_json(repo / "package.json") or {}):
            relevant = [path for path in files if path.is_relative_to(package)]
            if not relevant:
                continue
            scripts = _package_commands(package, repo=repo, root=source, micro_frontend=True)
            covered = {cmd.kind for cmd in scripts}
            candidates = scripts + [
                cmd for cmd in _config_commands(package, repo=repo, root=source, files=relevant)
                if cmd.kind not in covered
            ]
            cwd = package.relative_to(repo).as_posix()
            if not any(cmd.kind == "lint" for cmd in candidates) and any(
                    (package / name).is_file() for name in _ESLINT_CONFIGS):
                candidates.append(VerifyCommand(id="lint", kind="lint", command="eslint .",
                                                cwd=cwd, repoPath=owner, source="config"))
            for cmd in candidates:
                if not any((c.repoPath, c.cwd, c.kind) == (owner, cwd, cmd.kind) for c in out):
                    out.append(cmd)
    return out


def detect_verify_commands(work_dir: Path | str, repos: list[Path], *,
                           micro_frontend: bool = False) -> list[VerifyCommand]:
    """程序侧发现：每个仓读 package.json 脚本与磁盘配置，产出候选检查命令。

    只产出不修改文件的命令；build / dev / 起服务一律不取。
    """
    root = Path(work_dir)
    out: list[VerifyCommand] = []
    if micro_frontend:
        repos = list(dict.fromkeys([*repos, *(
            base / package for base in repos for package in module_packages(base).values()
            if package != Path(".")
        )]))
    for repo in repos:
        pkg = _read_json(repo / "package.json")
        files = list(_walk_sources(repo))
        if pkg or (repo / "pnpm-workspace.yaml").is_file():
            package_dirs = workspace_dirs(repo, pkg or {})
        else:
            # 没有根清单的仓（Electron 客户端常见：electron/ 与 web/ 各一个包），
            # 否则仓内所有项目检查都发现不到，改码后只剩平台自带的语法检查。
            package_dirs = nested_package_dirs(repo)
        for pkg_dir in package_dirs:
            script_cmds = _package_commands(pkg_dir, repo=repo, root=root, micro_frontend=micro_frontend)
            covered = {c.kind for c in script_cmds}
            out.extend(script_cmds)
            out.extend(c for c in _config_commands(pkg_dir, repo=repo, root=root, files=files)
                       if c.kind not in covered)
        py = _python_command(repo, root, files)
        if py is not None and "compile" not in {c.kind for c in out if c.repoPath == py.repoPath}:
            out.append(py)
    return out


def _command_dir(work_dir: Path | str, command: VerifyCommand) -> Path:
    root = Path(work_dir)
    base = root if command.repoPath in {".", ""} else root / command.repoPath
    return base / command.cwd


def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "gbk", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


# 命令首词 → 本地安装时所在的包（``node_modules/.bin`` 里的名字可能与包名不同）。
_TOOL_PACKAGES = {"vue-cli-service": "@vue/cli-service", "eslint": "eslint", "tsc": "typescript", "vue-tsc": "vue-tsc", "npm": None}


def _bin_dirs(cwd: Path, repo_root: Path | None = None) -> list[Path]:
    """从命令 cwd 向上到仓根（含），收集存在的 ``node_modules/.bin``。"""
    stop = (repo_root or cwd).resolve()
    found: list[Path] = []
    current = cwd.resolve()
    while True:
        candidate = current / "node_modules" / ".bin"
        if candidate.is_dir():
            found.append(candidate)
        if current == stop or current.parent == current:
            break
        if repo_root is not None and not current.is_relative_to(stop) and current != stop:
            break
        current = current.parent
    return found


def process_env(
    cwd: Path,
    *,
    repo_root: Path | None = None,
    extra: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    """给检查子进程用的环境：把项目本地 ``.bin`` 插到 PATH 前面，不改系统环境。"""
    merged = dict(os.environ)
    bins = [str(path) for path in _bin_dirs(cwd, repo_root)]
    if bins:
        merged["PATH"] = os.pathsep.join([*bins, merged.get("PATH", "")])
    merged.update(extra or {})
    return merged


_STARTUP_FAILURE = re.compile(
    r"(?:not recognized as an internal or external command|"
    r"不是内部或外部命令|"
    r"command not found|"
    r"No such file or directory|Traceback \(most recent call last\):|"
    r"无法将“[^”]+”项识别为|"
    r"is not recognized|ESLint couldn't (?:find|determine)|Oops! Something went wrong|"
    r"(?:failed to load|cannot find) (?:config|plugin|parser)|"
    r"^(?!.*\(\d+,\s*\d+\):\s+error TS\d+).*?(?:failed to load|cannot find) module|"
    r'command ["\x27][^"\x27]+["\x27] does not exist|Search string not found:|'
    r"error TS(?:5058|5083|18003|5023|6046)\b)",
    re.I | re.M,
)


# 只认带源码位置的诊断。配置错误、工具崩溃或帮助文本不能作为存量问题。
_SOURCE_DIAGNOSTIC = re.compile(
    r"(?:\S+:\d+(?::\d+)?:?\s+(?:error|warning)\b|"
    r"^\s*\d+:\d+\s+(?:error|warning)\b|"
    r"\(\d+,\s*\d+\):\s+error TS\d+|"
    r'^\s*File ".+\.py", line \d+)',
    re.I | re.M,
)


def recognizable_diagnostics(text: str) -> bool:
    return bool(_SOURCE_DIAGNOSTIC.search(text) or re.search(
        r"^\s*(?:FAIL\s+\S+|not ok \d+\b|✖ .+ \(\d+.*ms\))", text, re.M,
    )) and not _STARTUP_FAILURE.search(text)


def startup_failure(output: str, exit_code: int | None) -> bool:
    """非零退出且输出像「命令没启动」而不是 lint 诊断。"""
    if exit_code in (None, 0):
        return False
    text = (output or "").strip()
    if not text:
        return True
    return bool(_STARTUP_FAILURE.search(text))


def tool_available(command: str, cwd: Path, *, repo_root: Path | None = None) -> bool:
    """命令首词（工具）在当前目录环境里能否找到。

    Windows 的 cmd 找不到命令时只返回 exit 1，和 lint 真实报错的退出码相同，
    事后无法从输出区分（提示还是 GBK 编码的本地化文本）。所以执行前先显式确认。
    """
    tool = command.split()[0].strip('"')
    package = _TOOL_PACKAGES.get(tool)
    if package is None:
        return shutil.which(tool) is not None if tool != "npm" else shutil.which("npm") is not None
    stop = (repo_root or cwd).resolve()
    for directory in [cwd.resolve(), *cwd.resolve().parents]:
        if (directory / "node_modules" / ".bin" / f"{tool}.cmd").is_file() or (
            directory / "node_modules" / ".bin" / tool
        ).is_file():
            return True
        if directory == stop:
            break
    return shutil.which(tool) is not None

def run_command(
    command: str,
    cwd: Path,
    *,
    timeout: int = 300,
    env: Optional[dict[str, str]] = None,
    repo_root: Path | None = None,
) -> tuple[VerifyTrial, int | None, str]:
    """跑一条检查命令，返回 ``(结果, 退出码, 输出)``。

    - exit 0 → passed
    - 非 0 且有可识别诊断 → failed（检查跑起来了，报了问题）
    - 工具找不到 / 启动失败 / 超时 / 命令会改文件 → blocked（环境问题，不能算通过）
    """
    # 试跑跑在用户源仓上，Agent-3 的「改动前」一遍也是。命令或它串的脚本会写文件
    # 就一次都不执行——名字像检查的脚本可以串修复命令，展开正文后再判一次。
    reason = unsafe_reason(command, cwd)
    if reason:
        return "blocked", None, f"refused: command {reason}"
    if not tool_available(command, cwd, repo_root=repo_root):
        return "blocked", None, "tool not found"
    merged = process_env(cwd, repo_root=repo_root, extra=env)
    try:
        done = subprocess.run(
            command, cwd=cwd, shell=True, capture_output=True, timeout=timeout, env=merged,
        )
    except subprocess.TimeoutExpired:
        return "blocked", None, f"timed out after {timeout}s"
    except OSError as err:
        return "blocked", None, str(err)
    text = _decode((done.stdout or b"") + (done.stderr or b""))
    if done.returncode == 0:
        return "passed", done.returncode, text
    if startup_failure(text, done.returncode) or not recognizable_diagnostics(text):
        return "blocked", done.returncode, text
    return "failed", done.returncode, text


def empty_test_result(output: str) -> bool:
    return bool(re.search(
        r"no test(?: files|s)? found|^\s*(?:#|ℹ)\s*pass\s+0\b|^\s*Tests:\s+.*\b0 passed\b|"
        r"^\s*(?:Tests|Test Suites):?\s+\d+ skipped(?:,\s*\d+ total)?\s*$",
        output, re.I | re.M,
    ))


# Keep this narrower than startup_failure: missing source files, empty suites and
# timeouts can change between tickets even when the tool installation is unchanged.
_STABLE_STARTUP_ERROR = re.compile(
    r"""Search string not found:|command ["'][\w:.-]+["'] does not exist|"""
    r"ESLint couldn't find (?:a|an) .*config|failed to load (?:plugin|parser)", re.I,
)


def trial_fingerprint(command: VerifyCommand, cwd: Path, repo: Path) -> str | None:
    """Only reuse reproducible startup failures on the same tool installation and config."""
    digest = hashlib.sha256()
    digest.update(repr((command.command, command.kind, command.repoPath, command.cwd,
                        command.files, os.environ.get("PATH"))).encode())
    try:
        for folder in dict.fromkeys((repo, cwd)):
            for path in sorted(folder.iterdir()):
                if path.name not in {"package.json", "yarn.lock", "pnpm-lock.yaml", "package-lock.json",
                                     "bun.lock", "bun.lockb", *_ESLINT_CONFIGS} and "config" not in path.name:
                    continue
                if path.is_file():
                    digest.update(path.name.encode())
                    with path.open("rb") as stream:
                        digest.update(hashlib.file_digest(stream, "sha256").digest())
            modules = folder / "node_modules"
            for name in (".", ".bin", "vue-tsc", "typescript", "eslint", "@vue/cli-service", "@vue/cli-plugin-unit-jest"):
                path = modules / name
                if path.exists():
                    digest.update(f"{path.resolve()}:{path.stat().st_mtime_ns}".encode())
    except OSError:
        return None
    return digest.hexdigest()


def trial_run(
    work_dir: Path | str, commands: list[VerifyCommand], *, timeout: int = 120, micro_frontend: bool = False,
) -> list[VerifyCommand]:
    """建图时在源仓上把每条命令试跑一遍，记录能否在当前环境执行。"""
    out: list[VerifyCommand] = []
    for command in commands:
        # 建图后校准重跑时替换原试跑结论，保留命令来源说明。
        note = re.sub(r"(?:^|; )trial (?:blocked|failed): .*", "", command.note)
        command = command.model_copy(update={"note": note, "trialFingerprint": None})
        cwd = _command_dir(work_dir, command)
        repo_root = Path(work_dir) / command.repoPath
        if (not repo_root.resolve().is_relative_to(Path(work_dir).resolve())
                or not cwd.resolve().is_relative_to(repo_root.resolve()) or not cwd.is_dir()):
            out.append(command.model_copy(update={
                "trial": "blocked", "note": _join(command.note, "cwd does not exist"),
            }))
            continue
        if micro_frontend:
            flags = scoped_flags(command)
            if flags is not None:
                sample_root = cwd / "src" if (cwd / "src").is_dir() else cwd
                sample = next((p.relative_to(cwd).as_posix() for p in _walk_sources(sample_root)
                               if p.suffix in _SOURCE_EXTS), "src/index.js")
                status, _, detail = run_eslint(
                    cwd, repo_root, flags, [sample], timeout=min(timeout, 20),
                    env=process_env(cwd, repo_root=repo_root, extra={"CI": "1"}), probe=True,
                )
                note = _join(note, f"ESLint config probe only ({sample}): {diagnostic(detail)}")
            else:
                problem = unsafe_reason(command.command, cwd)
                if not problem and not tool_available(command.command, cwd, repo_root=repo_root):
                    problem = "tool not found"
                status = "blocked" if problem else None
                note = _join(note, problem or "tool probe only; run on candidate")
            out.append(command.model_copy(update={"trial": status, "note": note}))
            continue
        expanded, problem = expand(command, cwd)
        if problem:
            out.append(command.model_copy(update={
                "trial": "blocked", "note": _join(command.note, problem),
            }))
            continue
        trial, _code, output = run_command(
            expanded, cwd, timeout=timeout, env={"CI": "1"}, repo_root=repo_root,
        )
        if command.kind == "test" and trial == "passed" and empty_test_result(output):
            trial, output = "blocked", "no tests executed"
        note = command.note
        if trial != "passed":
            note = _join(note, f"trial {trial}: {_first_line(output)}")
        stamp = None
        if trial == "blocked":
            error = next((line.strip() for line in output.splitlines() if _STABLE_STARTUP_ERROR.search(line)), None)
            if error:
                stamp = trial_fingerprint(command, cwd, repo_root)
                note = _join(command.note, f"trial blocked: {error[:200]}")
        out.append(command.model_copy(update={"trial": trial, "note": note, "trialFingerprint": stamp}))
    return out


def expand(command: VerifyCommand, cwd: Path) -> tuple[str, Optional[str]]:
    """执行前校验命令里的路径参数确实存在，返回 ``(实际命令, 不能执行的原因)``。

    工具对不存在的目标会静默成功（实测 ``compileall`` 对缺失目录 exit 0），
    那样的「通过」是假的。``files`` 非空时把匹配文件显式追加到命令末尾。
    """
    if command.kind == "test":
        match = re.fullmatch(r"(?:npm|pnpm|yarn|bun) run (test|test:unit|test:bugfix)", command.command)
        scripts = (_read_json(cwd / "package.json") or {}).get("scripts")
        if not match or not isinstance(scripts, dict) or not _unit_script(scripts, match[1]) or command.files:
            return command.command, "unit test script missing or no longer a one-shot check"
    if not command.files:
        return command.command, None
    found = sorted(
        p for p in cwd.glob(command.files)
        if p.is_file() and not any(part in _SKIP_DIRS for part in p.relative_to(cwd).parts)
    )
    if not found:
        return command.command, f"no file matches {command.files}"
    listed = " ".join(f'"{p.relative_to(cwd).as_posix()}"' for p in found)
    return command.command + " " + listed, None


def _join(*parts: str) -> str:
    return "; ".join(p for p in parts if p)


def _first_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:200] if lines else ""


def merge_verify_commands(
    detected: list[VerifyCommand], model: list[dict[str, Any]] | None,
) -> list[VerifyCommand]:
    """用模型校准结果修正程序发现：同 id 替换 / 标 remove 的删除 / 新增补充。

    模型给来的命令同样要过契约闸门：改文件、装包、build 的一律忽略，保留程序结果。
    """
    by_id = {c.id: c for c in detected}
    for item in model or []:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        key = item["id"]
        if item.get("kind") == "test" or (key in by_id and by_id[key].kind == "test"):
            continue
        if item.get("remove") is True:
            by_id.pop(key, None)
            continue
        try:
            candidate = VerifyCommand.model_validate({
                "id": key,
                "kind": item.get("kind"),
                "command": item.get("command"),
                "repoPath": item.get("repoPath") or (by_id[key].repoPath if key in by_id else "."),
                "cwd": item.get("cwd") or (by_id[key].cwd if key in by_id else "."),
                "source": "model",
                "note": str(item.get("note") or ""),
                "trial": None,
            })
        except ValueError:
            continue
        by_id[key] = candidate
    return list(by_id.values())
