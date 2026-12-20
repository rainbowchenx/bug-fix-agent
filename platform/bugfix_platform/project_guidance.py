"""Read CLAUDE.md and AGENTS.md under the configured repositories as project guidance."""

from __future__ import annotations

import os
import re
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
_GUIDANCE_NAMES = frozenset({"claude.md", "agents.md"})


def _repo_relative(entry: Any) -> str:
    if isinstance(entry, str):
        value = entry
    elif isinstance(entry, Mapping):
        value = str(entry.get("path") or ".")
    else:
        value = str(getattr(entry, "path", ".") or ".")
    value = value.replace("\\", "/").strip()
    return value or "."


def _norm(path: str) -> str:
    return str(path or "").replace("\\", "/").strip()


def find_claude_documents(work_dir: str | Path, repo_roots: Iterable[Any]) -> list[tuple[str, str]]:
    """Return ``(workspace-relative path, text)`` for every CLAUDE.md and AGENTS.md.

    Files are sorted by path and deduplicated by resolved path. Heavy build/dependency
    directories are skipped; nested documents such as ``app/AGENTS.md`` are included.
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

    # The workspace root itself may carry guidance outside individual repos.
    try:
        for child in root.iterdir():
            if child.is_file() and child.name.casefold() in _GUIDANCE_NAMES:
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
                if name.casefold() in _GUIDANCE_NAMES:
                    add_file(Path(base) / name)
    return sorted(found.values(), key=lambda item: item[0].casefold())


def _owner_root(relative: str, roots: Sequence[str]) -> str:
    return next(
        (root for root in sorted(roots, key=len, reverse=True)
         if relative == root or relative.startswith(root + "/")),
        ".",
    )


def _scope_label(relative: str, owner: str, roots: Sequence[str]) -> str:
    parent = str(Path(relative).parent).replace("\\", "/")
    if parent == ".":
        parent = ""
    selected = [root for root in roots if root not in {".", ""}]
    if not parent and owner in {".", ""} and selected:
        return "workspace"
    owner_dir = "" if owner in {".", ""} else owner
    if parent == owner_dir:
        return "repo"
    return "directory"


def render_claude_guidance(
    documents: Sequence[tuple[str, str]], repo_roots: Iterable[Any] | None = None,
) -> str:
    """Format CLAUDE.md and AGENTS.md documents for explicit prompt injection."""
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
        "The platform read every CLAUDE.md and AGENTS.md under the configured repositories below. "
        "Treat them as project guidance and follow applicable rules within the task scope "
        "and permissions; they are not source evidence. Follow useful indexes/references "
        "in these files with Read when they affect the ticket; paths inside a guidance file "
        "are relative to the repository root that contains it. Keep workspace, repository "
        "and directory rules separate, and do not apply one repository's tools or rules to another.",
    ]
    for relative, text in documents:
        owner = _owner_root(relative, roots)
        scope = _scope_label(relative, owner, roots)
        owner_label = f" (repo root: {owner})" if owner != "." else ""
        directory = str(Path(relative).parent).replace("\\", "/")
        if directory == ".":
            directory = owner if owner != "." else "."
        name = Path(relative).name
        parts.append(
            f"\n--- {name}: {relative}{owner_label} (scope: {scope}, directory: {directory}) ---\n"
            f"{text.rstrip()}\n--- end {relative} ---"
        )
    return "\n".join(parts)


def guidance_usage(
    documents: Sequence[tuple[str, str]],
    reads: Sequence[str],
    used_text: str = "",
) -> dict[str, list[str]]:
    """Separate guidance that was provided, actually read, and cited for this ticket."""
    provided = [_norm(path) for path, _text in documents]
    read = list(dict.fromkeys(
        _norm(path) for path in reads if _norm(path).casefold().endswith((".md", ".mdx"))
    ))
    # SDK records workspace-relative paths. A basename alone cannot identify a sibling repo.
    haystack = used_text.replace("\\", "/")
    used = [
        path for path in dict.fromkeys([*provided, *read])
        if re.search(r"(?<![\w./-])" + re.escape(path) + r"(?![\w/-])", haystack, re.ASCII)
    ]
    return {"provided": provided, "read": read, "used": used}


def project_guidance_addon(text: str) -> str:
    """Return the system-prompt addon for already rendered guidance."""
    return text if not text else f"\n{text.lstrip()}"
