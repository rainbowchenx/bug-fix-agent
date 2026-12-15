"""Temporary, narrowly scoped support files for isolated project checks."""

from __future__ import annotations

import hashlib
import re
from contextlib import ExitStack, contextmanager
from pathlib import Path

from bugfix_platform.agents.cartographer.verify import _ESLINT_CONFIGS


_LOCAL_IMPORT = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*|\b(?:import|require)\s*\(\s*)['"](\.{1,2}/[^'"\n]+)['"]"""
)


def _plain_path(root: Path, path: Path) -> bool:
    # Do not follow symlinks or Windows junctions while creating or copying files.
    return path.is_relative_to(root) and path.resolve() == root.resolve() / path.relative_to(root)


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
    """Stage only explicitly referenced local ESLint helpers, never an entire build tree."""
    with ExitStack() as stack:
        queue = [Path(name) for name in _ESLINT_CONFIGS if (source / name).is_file() and (checkout / name).is_file()]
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
            if not config.exists():
                for parent in reversed(config.parents):
                    if parent.is_relative_to(checkout) and not parent.exists():
                        parent.mkdir()
                        stack.callback(parent.rmdir)
                with config.open("xb") as output:
                    stack.callback(config.unlink, missing_ok=True)
                    output.write(original.read_bytes())
            for name in _LOCAL_IMPORT.findall(original.read_text(encoding="utf-8", errors="replace")):
                path = rel.parent / name
                if path.anchor or ".." in path.parts or not path.is_relative_to("build/eslint-plugins"):
                    continue
                if not path.suffix:
                    path = path.with_suffix(".js")
                if path.suffix in {".js", ".mjs", ".cjs"} and not path.name.startswith("."):
                    queue.append(path)
        yield
