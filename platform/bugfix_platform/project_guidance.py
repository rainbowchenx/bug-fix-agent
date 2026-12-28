"""Repository entry points for metadata and observed project document usage."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Sequence

from bugfix_contracts.code_knowledge import RepoRoot, SpecEntry


def root_guides(work_dir: Path, repo_roots: Sequence[RepoRoot]) -> list[tuple[str, str]]:
    """Read root markers for framework detection only. The SDK loads instructions."""
    root = work_dir.resolve()
    docs: dict[str, str] = {}
    for directory in dict.fromkeys([root, *(root / repo.path for repo in repo_roots)]):
        for name in ("CLAUDE.md", "AGENTS.md", ".claude/CLAUDE.md", ".claude/AGENTS.md"):
            try:
                path = (directory / name).resolve()
                if not path.is_relative_to(root) or not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                if relative not in docs:
                    docs[relative] = path.read_text(encoding="utf-8-sig", errors="replace")
            except (OSError, RuntimeError):
                continue
    return sorted(docs.items(), key=lambda item: item[0].casefold())


def _norm(path: str) -> str:
    return str(path or "").replace("\\", "/").strip()


def guidance_usage(
    entries: Iterable[SpecEntry],
    reads: Sequence[str],
    used_text: str = "",
) -> dict[str, list[str]]:
    """Native loading is not a platform injection or a successful Read event."""
    guides = [_norm(item.path) for item in entries if item.kind == "guide"]
    read = list(dict.fromkeys(
        _norm(path) for path in reads if _norm(path).casefold().endswith((".md", ".mdx"))
    ))
    # SDK records workspace-relative paths. A basename alone cannot identify a sibling repo.
    haystack = used_text.replace("\\", "/")
    used = [
        path for path in dict.fromkeys([*guides, *read])
        if re.search(r"(?<![\w./-])" + re.escape(path) + r"(?![\w/-])", haystack, re.ASCII)
    ]
    return {"provided": [], "read": read, "used": used}
