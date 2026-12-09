from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Callable, Sequence

from bugfix_contracts.code_knowledge import CartographyProfile, RepoRoot, SpecEntry

_ALLOWED_PROFILES = {"electron_node", "micro_frontend", "device_web", "unknown"}


def normalize_cartography_profile(value: str | None) -> CartographyProfile:
    """调用方给定的仓型；空值视为 ``unknown``，不猜测。"""
    if value is None:
        return "unknown"
    text = str(value).strip()
    if not text:
        return "unknown"
    if text not in _ALLOWED_PROFILES:
        raise ValueError(
            "unsupported cartographyProfile "
            f"{value!r}; expected electron_node|micro_frontend|device_web|unknown"
        )
    return text  # type: ignore[return-value]


class NoGitRepoError(ValueError):
    """``workDir`` 及其直接子目录都没有合法 git 仓。"""


def is_git_repo(path: str | Path) -> bool:
    """目录是否为 git 工作树（``.git`` 目录或 gitfile）。"""
    git = Path(path) / ".git"
    if git.is_dir():
        return True
    if git.is_file():
        try:
            return git.read_text(encoding="utf-8", errors="ignore").lstrip().lower().startswith(
                "gitdir:"
            )
        except OSError:
            return False
    return False


_SHELL_SKIP_DIRS = frozenset({
    "node_modules", "dist", "build", "coverage", "vendor", "out", "target",
    ".venv", "venv", "__pycache__",
})


def discover_repo_roots(
    work_dir: str | Path,
    *,
    max_depth: int = 2,
    explicit_roots: Sequence[str] | None = None,
) -> list[RepoRoot]:
    """只认 git 仓根：``workDir`` 自身，或壳目录下授权深度内的 git 仓。

    - 命中 ``workDir`` 自身为仓 → 只返回 ``.``（不再把子目录升成根；微前端
      submodule 的 ``.git`` 因此不会炸成几十个 repoRoots）。
    - ``workDir`` 是壳、下面并列多个仓（led）→ 每个子仓一条。
    - 壳下深层仓（如 ``deep/c``，S8）在 ``max_depth``（默认 2）内一并收录。
    - ``explicit_roots``：额外声明的相对路径，必须自身是 git 仓。
    - ``package.json`` / ``pyproject.toml`` 不再当仓的代理判据（只服务
      techStack / fingerprint）。
    - 一个 git 都没有 → :class:`NoGitRepoError`，禁止回落 ``['.']``。
    """
    root = Path(work_dir)
    if is_git_repo(root):
        return [
            RepoRoot(path=".", gitHead=_git_head(root), fingerprint=_fingerprint(root))
        ]

    roots: list[RepoRoot] = []
    seen: set[str] = set()

    def _add(rel: str, abs_path: Path) -> None:
        key = rel.strip().strip("/") or "."
        if key in seen:
            return
        seen.add(key)
        roots.append(
            RepoRoot(
                path=key,
                gitHead=_git_head(abs_path),
                fingerprint=_fingerprint(abs_path),
            )
        )

    depth = max(1, int(max_depth))
    try:
        _walk_shell_repos(root, root, depth=depth, add=_add)
    except OSError as err:
        raise NoGitRepoError(
            f"cannot read workDir {root}: {err}; point workDir at a git repo "
            "or a parent of git repos"
        ) from err

    for raw in explicit_roots or ():
        rel = str(raw).strip().replace("\\", "/").strip("/")
        if not rel or rel == ".":
            continue
        abs_path = (root / rel).resolve()
        try:
            abs_path.relative_to(root.resolve())
        except ValueError as err:
            raise NoGitRepoError(f"explicit repo root escapes workDir: {rel}") from err
        if is_git_repo(abs_path):
            _add(rel, abs_path)

    if not roots:
        raise NoGitRepoError(
            f"no git repo under workDir {root}: expected {root}/.git or "
            f"{root}/<child>/.git (depth<={depth}); point workDir at a git repo "
            "or its parent (do not use a non-git shell as the only root)"
        )
    return roots


def _walk_shell_repos(
    root: Path,
    current: Path,
    *,
    depth: int,
    add: Callable[[str, Path], None],
) -> None:
    """在非 git 壳下按深度收集 git 仓；子树已是仓则不再下钻。"""
    if depth < 1:
        return
    try:
        entries = list(current.iterdir())
    except OSError:
        return
    for child in entries:
        if not child.is_dir() or child.name.startswith(".") or child.name in _SHELL_SKIP_DIRS:
            continue
        if is_git_repo(child):
            rel = child.relative_to(root).as_posix()
            add(rel, child)
            continue
        _walk_shell_repos(root, child, depth=depth - 1, add=add)


_TS_SCAN_SKIP = {"node_modules", "dist", "build", "coverage", "vendor", "out", "target"}
_TS_SCAN_LIMIT = 20_000


def _has_typescript(dir_path: Path, files: list[str] | None = None) -> bool:
    """仓里真有 TypeScript 才算：``tsconfig.json`` 或存在 ``.ts`` / ``.tsx`` 源文件。

    旧实现只看 ``package.json`` 存在就断言 TS —— transport 与 peitao 的 ``.ts``
    文件数是 **0**，产物里却写着 ``typescript``，下游据此给一个纯 JS/Vue 仓注入
    TS 规则。判据必须是磁盘事实，不是"用了 npm"这个前提。

    ``files``（可选）：调用方已有的仓相对文件表；给了就查表，不走盘。没给才自己
    扫（有 ``_TS_SCAN_LIMIT`` 上限并剪掉依赖/产物目录）。
    """
    if (dir_path / "tsconfig.json").is_file():
        return True
    if files is not None:
        return any(f.endswith((".ts", ".tsx")) for f in files)
    seen = 0
    for base, dirs, files in os.walk(dir_path):
        dirs[:] = [
            d
            for d in dirs
            if d not in _TS_SCAN_SKIP and not d.startswith(".")
        ]
        for name in files:
            if name.endswith((".ts", ".tsx")):
                return True
            seen += 1
            if seen >= _TS_SCAN_LIMIT:
                return False
    return False


def _git_dir(dir_path: Path) -> Path | None:
    """解析 ``.git`` 目录（含 gitfile ``gitdir: …``）；失败返回 None。"""
    git = dir_path / ".git"
    if git.is_dir():
        return git
    if git.is_file():
        try:
            text = git.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            return None
        if text.lower().startswith("gitdir:"):
            target = text.split(":", 1)[1].strip()
            path = Path(target)
            if not path.is_absolute():
                path = (dir_path / path).resolve()
            return path if path.is_dir() else None
    return None


def _git_head(dir_path: Path) -> str | None:
    """尽力读 HEAD；取不到返回 None（仓仍合法，不因此否根）。"""
    git_dir = _git_dir(dir_path)
    if git_dir is None:
        return None
    head = git_dir / "HEAD"
    try:
        text = head.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if text.startswith("ref:"):
        ref = text.split(":", 1)[1].strip()
        ref_path = git_dir / ref
        try:
            return ref_path.read_text(encoding="utf-8").strip()[:40] or None
        except OSError:
            return ref
    return text[:40] or None


def _fingerprint(dir_path: Path) -> str:
    pkg = _read_json(dir_path / "package.json")
    if pkg:
        name = str(pkg.get("name") or dir_path.name)
        ver = str(pkg.get("version") or "0")
        return f"{name}@{ver}"
    py = dir_path / "pyproject.toml"
    if py.exists():
        return f"{dir_path.name}@py"
    return dir_path.name


_DEP_KEYS = (
    "dependencies",
    "devDependencies",
    "optionalDependencies",
    "peerDependencies",
    "autoDependencies",
)


def _package_deps(pkg: dict) -> dict:
    """Merge public and private package.json dependency tables."""
    deps: dict = {}
    for key in _DEP_KEYS:
        val = pkg.get(key)
        if isinstance(val, dict):
            deps.update(val)
    return deps


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def detect_cartography_profile(
    work_dir: str | Path,
    repo_roots: list[RepoRoot],
    files_by_root: dict[str, list[str]] | None = None,
) -> tuple[CartographyProfile, list[str], dict]:
    """记录技术栈与线索；**不判型**（第一个返回值恒为 ``unknown``）。

    ``files_by_root``（可选）：调用方已经为 match 建好的仓相对文件表。传进来的话
    判 TypeScript 时直接查表，不再自己走一趟盘——慢盘上那是几秒的重复开销。
    """
    frameworks: set[str] = set()
    languages: set[str] = set()
    hints: list[str] = []
    root = Path(work_dir)

    for rr in repo_roots:
        abs_path = root / rr.path
        pkg = _read_json(abs_path / "package.json") or {}
        deps = _package_deps(pkg)

        if pkg:
            languages.add("javascript")
        if _has_typescript(abs_path, (files_by_root or {}).get(rr.path)):
            languages.add("typescript")
        if "electron" in deps:
            frameworks.add("electron")
            hints.append(f"{rr.path}:electron")
        elif "vite-plugin-electron" in deps:
            hints.append(f"{rr.path}:vite-plugin-electron-only")
        if "single-spa" in deps or "@single-spa/devtools" in deps:
            frameworks.add("single-spa")
            hints.append(f"{rr.path}:single-spa")
        if "vue" in deps or "vue-router" in deps:
            frameworks.add("vue")
        if "react" in deps or "react-dom" in deps:
            frameworks.add("react")
        private = [
            name
            for name in deps
            if name.startswith("@hc-ui/") or name in {"hui-intl", "hui"}
        ]
        if private:
            frameworks.add("vue")
            frameworks.update(private[:6])
            hints.append(f"{rr.path}:autoDependencies")
        if (abs_path / "pyproject.toml").exists() or (abs_path / "requirements.txt").exists():
            languages.add("python")

        try:
            names = [p.name for p in abs_path.iterdir()]
        except OSError:
            continue
        if any(re.search(r"bridge|jsbridge|device-web|webview", n, re.I) for n in names):
            hints.append(f"{rr.path}:device-bridge-path")
        if (abs_path / "src" / "main-pc.js").is_file() and (
            abs_path / "src" / "main-mobile.js"
        ).is_file():
            hints.append(f"{rr.path}:dual-entry")

    if not languages:
        languages.add("unknown")

    return (
        "unknown",
        hints,
        {
            "languages": sorted(languages),
            "frameworks": sorted(frameworks),
            "notes": "cartographyProfile is caller-supplied; detect only records stack hints",
        },
    )


def read_conventions(work_dir: str | Path, repo_roots: list[RepoRoot]) -> dict:
    root = Path(work_dir)
    from_claude: list[str] = []  # 契约保留字段；不再填 CLAUDE.md 截取
    from_rules: list[str] = []
    bound_skills: list[str] = []
    entries: list[SpecEntry] = []
    code_graph = False
    framework_id = "unknown"

    for rr in repo_roots:
        abs_path = root / rr.path
        # 本地索引优先于文档提及：有 .codegraph/codegraph.db 即视为可用。
        cg_db = abs_path / ".codegraph" / "codegraph.db"
        if cg_db.is_file() and cg_db.stat().st_size > 0:
            code_graph = True
        mcp_json = abs_path / ".mcp.json"
        if mcp_json.is_file():
            try:
                if "codegraph" in mcp_json.read_text(encoding="utf-8", errors="ignore").lower():
                    code_graph = True
            except OSError:
                pass

        claude = abs_path / "CLAUDE.md"
        if claude.exists():
            entries.append(SpecEntry(path=f"{rr.path}/CLAUDE.md".replace("./", ""), kind="guide", source="repo_root"))
            try:
                text = claude.read_text(encoding="utf-8")
                # 只取判据，不抄正文：产物里带 CLAUDE.md 截取就是 30 行标题+首句的噪声，
                # 对定位零贡献。文件本身记在 specAtlas.entries 里，要读的人按路径读原文。
                if re.search(r"codegraph|code.?graph", text, re.I):
                    code_graph = True
                if re.search(r"superpowers", text, re.I):
                    framework_id = "superpowers"
                elif re.search(r"openspec", text, re.I):
                    framework_id = "openspec"
                elif re.search(r"trellis", text, re.I):
                    framework_id = "trellis"
            except OSError:
                pass

        skills_dir = abs_path / ".claude" / "skills"
        if skills_dir.is_dir():
            for name in skills_dir.iterdir():
                bound_skills.append(name.name)
                entries.append(
                    SpecEntry(
                        path=f"{rr.path}/.claude/skills/{name.name}",
                        kind="skill",
                        source="claude_dir",
                    )
                )

        rules_dir = abs_path / ".claude" / "rules"
        if rules_dir.is_dir():
            for name in rules_dir.iterdir():
                from_rules.append(name.name)
                entries.append(
                    SpecEntry(
                        path=f"{rr.path}/.claude/rules/{name.name}",
                        kind="rule",
                        source="claude_dir",
                    )
                )

        trellis_root = abs_path / ".trellis" / "spec"
        if trellis_root.is_dir():
            # 磁盘有 trellis 只补索引；CLAUDE.md 已判出的 superpowers/openspec 不覆盖。
            if framework_id == "unknown":
                framework_id = "trellis"
            _append_trellis_entries(abs_path, rr, entries)

    return {
        "fromClaudeMd": from_claude,
        "fromRules": from_rules,
        "boundSkills": bound_skills,
        "codeGraph": code_graph,
        "frameworkId": framework_id,
        "entries": entries,
    }


_TRELLIS_KINDS = ("frontend", "backend")
_MAX_TRELLIS_ENTRIES = 80


def _repo_rel(rr_path: str, rel: str) -> str:
    rel = rel.replace("\\", "/").strip("/")
    if rr_path in (".", ""):
        return rel
    return f"{rr_path}/{rel}"


def _append_trellis_entries(
    abs_path: Path, rr: RepoRoot, entries: list[SpecEntry]
) -> None:
    """把 ``.trellis/spec/src/<App>/{frontend,backend}/`` 记成 ``doc_ref`` 路径。

    只记目录，不读 markdown。已有同 path 的条目不重复追加。
    """
    spec_root = abs_path / ".trellis" / "spec"
    src = spec_root / "src"
    search = src if src.is_dir() else spec_root
    seen = {e.path.replace("\\", "/") for e in entries}
    added = 0
    try:
        app_dirs = sorted(p for p in search.iterdir() if p.is_dir())
    except OSError:
        return
    for app_dir in app_dirs:
        for kind in _TRELLIS_KINDS:
            kind_dir = app_dir / kind
            if not kind_dir.is_dir():
                continue
            try:
                rel = str(kind_dir.relative_to(abs_path)).replace("\\", "/")
            except ValueError:
                continue
            path = _repo_rel(rr.path, rel)
            if path in seen:
                continue
            seen.add(path)
            entries.append(SpecEntry(path=path, kind="doc_ref", source="repo_root"))
            added += 1
            if added >= _MAX_TRELLIS_ENTRIES:
                return
