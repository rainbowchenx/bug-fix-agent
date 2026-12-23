from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Sequence

from bugfix_contracts.code_knowledge import CartographyProfile, RepoRoot, SpecEntry
from bugfix_platform.project_guidance import find_claude_documents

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


def discover_repo_roots(
    work_dir: str | Path, selected: Sequence[str] | None = None,
) -> list[RepoRoot]:
    """只认 git 仓根：``workDir`` 自身，或其**直接子目录**里带 ``.git`` 的项。

    - 命中 ``workDir`` 自身为仓 → 只返回 ``.``（不再把子目录升成根；微前端
      submodule 的 ``.git`` 因此不会炸成几十个 repoRoots）。
    - ``workDir`` 是壳、下面并列多个仓（led）→ 每个子仓一条。
    - 入参给了 ``selected`` 时只接受这些显式代码仓路径（electron_node 多仓）。
    - ``package.json`` / ``pyproject.toml`` 不再当仓的代理判据（只服务
      techStack / fingerprint）。
    - 一个 git 都没有 → :class:`NoGitRepoError`，禁止回落 ``['.']``。
    """
    root = Path(work_dir)
    if selected is not None:
        found: list[RepoRoot] = []
        seen: set[str] = set()
        for raw in selected:
            relative = str(raw).replace("\\", "/").strip()
            rel_path = Path(relative)
            if not relative or rel_path.is_absolute() or ".." in rel_path.parts:
                raise NoGitRepoError(f"invalid selected repo path: {raw!r}")
            if relative in seen:
                continue
            repo = root / rel_path
            if not repo.is_dir() or not is_git_repo(repo):
                raise NoGitRepoError(
                    f"selected repo is not a Git repository under workDir {root}: {relative}"
                )
            seen.add(relative)
            found.append(
                RepoRoot(path=rel_path.as_posix(), gitHead=_git_head(repo), fingerprint=_fingerprint(repo))
            )
        if found:
            return found
        raise NoGitRepoError(f"no selected Git repositories found under workDir {root}")
    if is_git_repo(root):
        return [
            RepoRoot(path=".", gitHead=_git_head(root), fingerprint=_fingerprint(root))
        ]

    roots: list[RepoRoot] = []
    try:
        entries = list(root.iterdir())
    except OSError as err:
        raise NoGitRepoError(
            f"cannot read workDir {root}: {err}; point workDir at a git repo "
            "or a parent of git repos"
        ) from err

    for child in entries:
        if not child.is_dir() or child.name.startswith(".") or child.name in {
            "node_modules",
            "dist",
            ".venv",
        }:
            continue
        if not is_git_repo(child):
            continue
        roots.append(
            RepoRoot(
                path=child.name,
                gitHead=_git_head(child),
                fingerprint=_fingerprint(child),
            )
        )

    if not roots:
        raise NoGitRepoError(
            f"no git repo under workDir {root}: expected {root}/.git or "
            f"{root}/<child>/.git; point workDir at a git repo or its parent "
            "(do not use a non-git shell as the only root)"
        )
    return roots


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
            # Linked worktrees keep branch refs in the common Git directory (possibly packed).
            if (git_dir / "commondir").is_file():
                try:
                    result = subprocess.run(
                        ["git", "-C", str(dir_path), "rev-parse", "--verify", "HEAD"],
                        capture_output=True, timeout=10,
                    )
                    if result.returncode == 0:
                        return result.stdout.decode("ascii").strip()
                except (OSError, subprocess.TimeoutExpired):
                    pass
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
    from bugfix_platform.agents.cartographer.verify import workspace_dirs

    frameworks: set[str] = set()
    languages: set[str] = set()
    hints: list[str] = []
    root = Path(work_dir)

    for rr in repo_roots:
        abs_path = root / rr.path
        pkg = _read_json(abs_path / "package.json") or {}
        deps = _package_deps(pkg)

        if pkg or (abs_path / "pnpm-workspace.yaml").is_file():
            languages.add("javascript")
            for package_dir in workspace_dirs(abs_path, pkg):
                manifest = pkg if package_dir == abs_path else (_read_json(package_dir / "package.json") or {})
                local = _package_deps(manifest)
                stack = {label for name, label in (
                    ("vue", "vue"), ("vite", "vite"), ("@vue/cli-service", "vue-cli"),
                    ("electron", "electron"), ("react", "react"),
                ) if name in local}
                # Installed versions are authoritative when ranges are ambiguous.
                installed = _read_json(package_dir / "node_modules/vue/package.json") if "vue" in local else {}
                version = str((installed or {}).get("version") or local.get("vue") or "")
                if match := re.fullmatch(r"[\^~]?([23])(?:\.[\w.*-]+)*", version):
                    stack.add("vue" + match.group(1))
                if "typescript" in local or (package_dir / "tsconfig.json").is_file():
                    languages.add("typescript")
                if stack:
                    frameworks.update(stack)
                    hints.append(f"{package_dir.relative_to(root).as_posix()}:stack={','.join(sorted(stack))}")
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


def read_conventions(
    work_dir: str | Path,
    repo_roots: list[RepoRoot],
    *,
    documents: Sequence[tuple[str, str]] | None = None,
    native_skills: bool = False,
) -> dict:
    root = Path(work_dir)
    from_claude: list[str] = []  # 契约保留字段；不再填 CLAUDE.md 截取
    from_rules: list[str] = []
    bound_skills: list[str] = []
    entries: list[SpecEntry] = []
    code_graph = False
    framework_id = "unknown"
    docs = list(documents) if documents is not None else find_claude_documents(root, repo_roots)
    covered_docs: set[str] = set()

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

        prefix = "" if rr.path in (".", "") else rr.path.replace("\\", "/").strip("/") + "/"
        repo_docs = [(rel, text) for rel, text in docs if not prefix or rel == prefix.rstrip("/") or rel.startswith(prefix)]
        for rel, _text in repo_docs:
            if rel in covered_docs:
                continue
            entries.append(SpecEntry(path=rel, kind="guide", source="repo_root"))
            covered_docs.add(rel)
        if repo_docs:
            text = "\n".join(text for _rel, text in repo_docs)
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

        skills_dir = abs_path / ".claude" / "skills"
        if not native_skills and skills_dir.is_dir():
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

    root_trellis = root / ".trellis" / "spec"
    if root_trellis.is_dir() and not any(
        (root / rr.path).resolve() == root.resolve() for rr in repo_roots
    ):
        if framework_id == "unknown":
            framework_id = "trellis"
        _append_trellis_entries(root, RepoRoot(path="."), entries)

    orphan_docs = [(rel, text) for rel, text in docs if rel not in covered_docs]
    for rel, _text in orphan_docs:
        entries.append(SpecEntry(path=rel, kind="guide", source="repo_root"))
    if orphan_docs:
        text = "\n".join(text for _rel, text in orphan_docs)
        if re.search(r"codegraph|code.?graph", text, re.I):
            code_graph = True
        if re.search(r"superpowers", text, re.I):
            framework_id = "superpowers"
        elif re.search(r"openspec", text, re.I):
            framework_id = "openspec"
        elif re.search(r"trellis", text, re.I):
            framework_id = "trellis"

    return {
        "fromClaudeMd": from_claude,
        "fromRules": from_rules,
        "boundSkills": bound_skills,
        "codeGraph": code_graph,
        "frameworkId": framework_id,
        "entries": entries,
    }


_TRELLIS_KINDS = ("frontend", "backend")
_TRELLIS_FLAT = ("frontend", "backend", "guides", "shared")
_TRELLIS_INDEX_FILES = ("index.md", "README.md")
_MAX_TRELLIS_ENTRIES = 80


def _repo_rel(rr_path: str, rel: str) -> str:
    rel = rel.replace("\\", "/").strip("/")
    if rr_path in (".", ""):
        return rel
    return f"{rr_path}/{rel}"


def _add_trellis_ref(
    abs_path: Path, rr: RepoRoot, target: Path, entries: list[SpecEntry], seen: set[str],
) -> bool:
    try:
        rel = str(target.relative_to(abs_path)).replace("\\", "/")
    except ValueError:
        return False
    path = _repo_rel(rr.path, rel)
    if path in seen:
        return False
    seen.add(path)
    entries.append(SpecEntry(path=path, kind="doc_ref", source="repo_root"))
    return True


def _append_trellis_entries(
    abs_path: Path, rr: RepoRoot, entries: list[SpecEntry]
) -> None:
    """把 Trellis 入口记成 ``doc_ref`` 路径，不读 markdown 正文。

    兼容 ``.trellis/spec/src/<App>/{frontend,backend}/``、直接位于
    ``.trellis/spec/`` 下的 frontend/backend/guides/shared，以及入口 index/README。
    """
    spec_root = abs_path / ".trellis" / "spec"
    if not spec_root.is_dir():
        return
    seen = {e.path.replace("\\", "/") for e in entries}
    added = 0

    def remember(target: Path) -> bool:
        nonlocal added
        if _add_trellis_ref(abs_path, rr, target, entries, seen):
            added += 1
        return added >= _MAX_TRELLIS_ENTRIES

    def remember_directory(folder: Path) -> bool:
        if remember(folder):
            return True
        return any((folder / name).is_file() and remember(folder / name) for name in _TRELLIS_INDEX_FILES)

    for name in _TRELLIS_INDEX_FILES:
        index = spec_root / name
        if index.is_file() and remember(index):
            return
    for kind in _TRELLIS_FLAT:
        kind_dir = spec_root / kind
        if kind_dir.is_dir() and remember_directory(kind_dir):
            return

    parents: list[Path] = []
    src = spec_root / "src"
    if src.is_dir():
        parents.append(src)
    parents.append(spec_root)
    skip = set(_TRELLIS_FLAT) | {"src"}
    for parent in parents:
        try:
            app_dirs = sorted(p for p in parent.iterdir() if p.is_dir())
        except OSError:
            continue
        for app_dir in app_dirs:
            if parent == spec_root and app_dir.name in skip:
                continue
            for kind in _TRELLIS_KINDS:
                kind_dir = app_dir / kind
                if kind_dir.is_dir() and remember_directory(kind_dir):
                    return
