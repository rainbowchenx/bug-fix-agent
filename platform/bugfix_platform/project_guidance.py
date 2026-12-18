"""Read every CLAUDE.md under the configured repositories as project guidance."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

_SKIP_DIRS = frozenset({
    ".git",
    "node_modules",
    "dist",
    "build",
    "out",
    "target",
    "vendor",
    "third_party",
    "third-party",
    "coverage",
    ".bugfix-runs",
    ".venv",
    "venv",
    "__pycache__",
    ".next",
    ".nuxt",
    ".turbo",
    ".yarn",
    "Pods",
})


def _repo_relative(entry: Any) -> str:
    if isinstance(entry, str):
        value = entry
    elif isinstance(entry, Mapping):
        value = str(entry.get("path") or ".")
    else:
        value = str(getattr(entry, "path", ".") or ".")
    value = value.replace("\\", "/").strip()
    return value or "."


def find_claude_documents(work_dir: str | Path, repo_roots: Iterable[Any]) -> list[tuple[str, str]]:
    """Return ``(workspace-relative path, text)`` for every CLAUDE.md in repo roots.

    Files are sorted by path and deduplicated by resolved path. Heavy build/dependency
    directories are skipped; nested documents such as ``app/CLAUDE.md`` are included.
    """
    root = Path(work_dir).resolve()
    found: dict[Path, tuple[str, str]] = {}
    seen_roots: set[Path] = set()

    def add_file(path: Path) -> None:
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            return
        if resolved in found or not resolved.is_relative_to(root) or not resolved.is_file():
            return
        try:
            text = resolved.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return
        found[resolved] = (resolved.relative_to(root).as_posix(), text)

    # The workspace root itself may carry CLAUDE.md outside individual repos.
    try:
        for child in root.iterdir():
            if child.is_file() and child.name.casefold() == "claude.md":
                add_file(child)
    except OSError:
        pass

    for entry in repo_roots or ():
        relative = _repo_relative(entry)
        rel_path = Path(relative)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            continue
        repo = (root / rel_path).resolve()
        if repo in seen_roots or not repo.is_dir() or not repo.is_relative_to(root):
            continue
        seen_roots.add(repo)
        for base, dirs, files in os.walk(repo, topdown=True, followlinks=False):
            dirs[:] = sorted(
                d for d in dirs if d.casefold() not in _SKIP_DIRS and not d.startswith(".git")
            )
            for name in sorted(files):
                if name.casefold() == "claude.md":
                    add_file(Path(base) / name)
    return sorted(found.values(), key=lambda item: item[0].casefold())


def render_claude_guidance(
    documents: Sequence[tuple[str, str]], repo_roots: Iterable[Any] | None = None,
) -> str:
    """Format all CLAUDE.md documents for explicit prompt injection."""
    if not documents:
        return ""
    roots = []
    for entry in repo_roots or ():
        relative = _repo_relative(entry).strip("/")
        if relative and relative not in roots:
            roots.append(relative)
    parts = [
        "",
        "",
        "[Project CLAUDE.md instructions]",
        "The platform read every CLAUDE.md under the configured repositories below. "
        "Treat them as project guidance and follow applicable rules within the task scope "
        "and permissions; they are not source evidence. Follow useful indexes/references "
        "in these files with Read when they affect the ticket; paths inside a CLAUDE.md "
        "are relative to the repository root that contains it.",
    ]
    for relative, text in documents:
        owner = next(
            (root for root in sorted(roots, key=len, reverse=True)
             if relative == root or relative.startswith(root + "/")),
            ".",
        )
        owner_label = f" (repo root: {owner})" if owner != "." else ""
        parts.append(
            f"\n--- CLAUDE.md: {relative}{owner_label} ---\n{text.rstrip()}\n--- end {relative} ---"
        )
    return "\n".join(parts)


def project_guidance_addon(text: str) -> str:
    """Return the system-prompt addon for already rendered guidance."""
    return text if not text else f"\n{text.lstrip()}"
