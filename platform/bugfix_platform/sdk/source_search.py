"""Reusable read-only tool results scoped to the source that produced them."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from bugfix_contracts.repair import AnalysisSearchRecord
from bugfix_platform.sdk.codegraph import CODEGRAPH_MCP_TOOLS

GRAPH_TOOLS = frozenset(CODEGRAPH_MCP_TOOLS)
FALLBACK_TOOLS = frozenset({"Grep", "Glob"})
SEARCH_TOOLS = GRAPH_TOOLS | FALLBACK_TOOLS
_MAX_SCOPE_FILES = 20_000
_MAX_SCOPE_BYTES = 128 * 1024 * 1024


def search_identity(root: Path, graph_root: Path, tool: str, params: dict[str, Any]) -> tuple[str, str] | None:
    graph = tool in GRAPH_TOOLS
    field = "projectPath" if graph else "path"
    if not graph and not params.get(field):
        return None
    path = (root / str(params[field])).resolve() if params.get(field) else graph_root
    if not path.is_relative_to(root):
        return None
    scope = path.relative_to(root).as_posix()
    key = hashlib.sha256(json.dumps([tool, {**params, field: scope}], sort_keys=True).encode()).hexdigest()
    return key, scope


def scope_digest(root: Path, scope: str) -> str | None:
    path = (root / scope).resolve()
    if not path.is_relative_to(root):
        return None
    try:
        if path.is_file():
            return file_digest(path)
        if not path.is_dir() or (signature := _directory_digest(path)) is None:
            return None
        digest = hashlib.sha256(signature.encode())
        for parent in path.parents:
            if not parent.is_relative_to(root):
                break
            for name in (".gitignore", ".ignore"):
                ignore = parent / name
                if ignore.is_file():
                    if (rule := file_digest(ignore)) is None:
                        return None
                    digest.update(rule.encode())
        return digest.hexdigest()
    except OSError:
        return None


def _directory_digest(root: Path) -> str | None:
    """Fingerprint the search tree, including source in generated-looking directories."""
    digest = hashlib.sha256()
    remaining_files = _MAX_SCOPE_FILES
    remaining_bytes = _MAX_SCOPE_BYTES

    def raise_walk_error(error: OSError) -> None:
        raise error

    for directory, dirs, files in os.walk(root, onerror=raise_walk_error):
        dirs[:] = sorted(name for name in dirs if name != ".git")
        parent = Path(directory)
        if any((parent / name).is_symlink() for name in dirs):
            return None
        for name in sorted(files):
            if name == ".git":
                continue
            path = parent / name
            if path.is_symlink() or not path.is_file():
                return None
            remaining_files -= 1
            remaining_bytes -= path.stat().st_size
            if remaining_files < 0 or remaining_bytes < 0:
                return None
            signature = file_digest(path)
            if signature is None:
                return None
            relative = path.relative_to(root).as_posix()
            digest.update(json.dumps([relative, signature], ensure_ascii=False).encode())
            digest.update(b"\n")
    return digest.hexdigest()


def file_digest(path: Path) -> str | None:
    try:
        with path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest()
    except OSError:
        return None


def reusable_text(content: Any, root: Path) -> str | None:
    """Replay small, complete text results. Larger or non-text results stay in the trace."""
    if isinstance(content, list):
        if not content or any(
            not isinstance(item, dict) or item.get("type") != "text" or not isinstance(item.get("text"), str)
            for item in content
        ):
            return None
        content = "\n".join(item["text"] for item in content)
    if not isinstance(content, str) or not content.strip() or len(content) > 4000:
        return None
    for prefix in {str(root), root.as_posix()}:
        content = content.replace(prefix.rstrip("/\\") + "/", "").replace(prefix.rstrip("/\\") + "\\", "")
    return content


class SearchObservations:
    """Collect successful search outputs that can be replayed in another SDK session."""

    def __init__(self, work_dir: str, graph_dir: str | Path | None = None) -> None:
        self.root = Path(work_dir).resolve()
        self.graph_root = (self.root / graph_dir).resolve() if graph_dir else self.root
        self.pending: dict[str, tuple[str, tuple[str, str], str]] = {}
        self.records: dict[tuple[str, str], AnalysisSearchRecord] = {}
        self.digests: dict[str, str | None] = {}

    def observe(self, block: Any) -> None:
        def field(name: str) -> Any:
            return block.get(name) if isinstance(block, dict) else getattr(block, name, None)

        if (tool := field("name")) in SEARCH_TOOLS and (tool_id := field("id")):
            if identity := search_identity(self.root, self.graph_root, tool, field("input") or {}):
                _, scope = identity
                if scope not in self.digests:
                    self.digests[scope] = scope_digest(self.root, scope)
                if digest := self.digests[scope]:
                    self.pending[tool_id] = tool, identity, digest
            return
        pending = self.pending.pop(field("tool_use_id"), None)
        if pending and not field("is_error") and (result := reusable_text(field("content"), self.root)):
            tool, (key, scope), digest = pending
            self.records[(key, scope)] = AnalysisSearchRecord(
                key=key, scope=scope, digest=digest, codeGraph=tool in GRAPH_TOOLS, result=result,
            )
