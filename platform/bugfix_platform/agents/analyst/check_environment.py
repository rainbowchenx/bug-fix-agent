"""Temporary, narrowly scoped support files for isolated project checks."""

from __future__ import annotations

import hashlib
import re
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Iterator

from bugfix_platform.agents.cartographer.verify import _ESLINT_CONFIGS


# 隔离 worktree 只有 tracked 内容，而 ESLint 配置会引用两类本地文件：
# import/require 的模块，以及配置字段里的相对路径（babelOptions.configFile 等）。
# 两类都按「源仓里真实存在、且确实被引用」做闭包补齐，绝不整树搬运。
_LOCAL_REFERENCE = re.compile(r"""['"](\.{1,2}/[^'"\n]+)['"]""")
_CONFIG_REFERENCE = re.compile(
    r"""(?:configFile|project|extends|requireConfigFile)\s*:\s*['"]([^'"\n]+)['"]"""
)
_HELPER_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".json"})
_MAX_HELPER_BYTES = 1 << 20
# 依赖走 linked_dependencies 的目录联接；往联接里写等于改源仓，一律不碰。
_NEVER_STAGE = frozenset({"node_modules", ".git"})


def _plain_path(root: Path, path: Path) -> bool:
    # Do not follow symlinks or Windows junctions while creating or copying files.
    return path.is_relative_to(root) and path.resolve() == root.resolve() / path.relative_to(root)


def _referenced(rel: Path, text: str) -> Iterator[Path]:
    """``rel`` 这份配置引用到的本地文件（相对仓根的路径）。"""
    for name in (*_LOCAL_REFERENCE.findall(text), *_CONFIG_REFERENCE.findall(text)):
        if name.startswith(("http:", "https:", "node:", "file:", "data:")) or "$" in name or "*" in name:
            continue
        path = rel.parent / (name if name.startswith(".") else f"./{name}")
        if path.anchor or path.is_absolute() or ".." in path.parts:
            continue
        if any(part in _NEVER_STAGE for part in path.parts):
            continue
        if not path.suffix:
            path = path.with_suffix(".js")
        if path.suffix in _HELPER_SUFFIXES and not path.name.startswith("."):
            yield path


def probe_stamp(source: Path, project: Path, target: Path) -> str:
    """Invalidate advisory probes on dependency, helper, config or target changes."""
    digest = hashlib.sha256()
    paths = [project / name for name in (*_ESLINT_CONFIGS, "package.json", "eslintignore.config.js")]
    helpers = source / "build/eslint-plugins"
    if _plain_path(source, helpers) and helpers.is_dir():
        paths.extend(sorted(p for p in helpers.rglob("*") if p.suffix in {".js", ".mjs", ".cjs"}))
    for path in [*paths, target, source / "node_modules", source / "node_modules/eslint/package.json"]:
        if path.exists():
            stat = path.stat()
            digest.update(f"{path}:{stat.st_mtime_ns}:{stat.st_size}".encode())
    return digest.hexdigest()


@contextmanager
def eslint_helpers(source: Path, checkout: Path):
    """Stage only explicitly referenced local ESLint helpers, never an entire build tree.

    源仓有、worktree 没有的 ESLint 配置本身也要补：不少仓把 ``eslint.config.mjs`` /
    ``eslintignore.config.js`` 连同 ``build/`` 一起排除在版本库外，worktree 里没有
    配置就根本起不来。闭包只读**源仓**那份配置，候选补丁改写 checkout 里的配置不能
    借此多要文件；已存在的文件一律不覆盖。
    """
    with ExitStack() as stack:
        queue = [Path(name) for name in _ESLINT_CONFIGS if (source / name).is_file()]
        seen = set()
        while queue:
            rel = queue.pop()
            if rel in seen:
                continue
            seen.add(rel)
            config = checkout / rel
            if not _plain_path(checkout, config) or not _plain_path(source, source / rel):
                raise ValueError(f"unsafe ESLint helper path: {rel}")
            original = source / rel
            if not original.is_file():
                continue  # ESLint will report the exact missing module.
            text = original.read_text(encoding="utf-8", errors="replace")
            if not config.exists():
                if original.stat().st_size > _MAX_HELPER_BYTES:
                    continue  # 过大的文件不搬，让 ESLint 报出确切缺哪个模块。
                for parent in reversed(config.parents):
                    if parent.is_relative_to(checkout) and not parent.exists():
                        parent.mkdir()
                        stack.callback(parent.rmdir)
                with config.open("xb") as output:
                    stack.callback(config.unlink, missing_ok=True)
                    output.write(original.read_bytes())
            queue.extend(_referenced(rel, text))
        yield
