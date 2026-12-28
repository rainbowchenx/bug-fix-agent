"""Read-only workspace fingerprints shared by investigation and repair."""
import hashlib
import os
from pathlib import Path
from typing import Iterable

_SKIP_COPY = {
    "node_modules",
    ".git",
    "dist",
    "build",
    ".venv",
    "__pycache__",
    ".bugfix",
    ".bugfix-runs",
    ".codegraph",
}

_SKIP_FILES = frozenset({".git", ".env", "credentials.json"})


def io_path(path: Path) -> Path:
    """Use extended Windows paths for filesystem I/O only, never for relative identifiers."""
    if os.name != "nt":
        return path
    value = os.path.abspath(path)
    if value.startswith(("\\\\?\\", "\\\\.\\")):
        return Path(value)
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


def _raise_walk_error(error: OSError) -> None:
    # A partial tree must never be accepted as a complete safety snapshot.
    raise error


def source_walk(root: Path):
    return os.walk(io_path(root), onerror=_raise_walk_error)


def _list_source_files(root: Path, *, exclude_dirs: frozenset[Path] = frozenset()) -> list[str]:
    root = io_path(root)
    # Agent2 can fingerprint an empty, not-yet-created input. Once traversal
    # starts, propagate all errors instead of accepting a partial file list.
    if not root.exists():
        return []
    exclude_dirs = frozenset(io_path(d) for d in exclude_dirs)
    out: list[str] = []
    for dirpath, dirnames, filenames in source_walk(root):
        dirnames[:] = [
            name for name in dirnames
            if name not in _SKIP_COPY and (not exclude_dirs or Path(dirpath, name) not in exclude_dirs)
        ]
        for name in filenames:
            if name in _SKIP_FILES:
                continue
            rel = (Path(dirpath) / name).relative_to(root).as_posix()
            out.append(rel)
    return out


def workspace_digest(
    root: Path, *, exclude_dirs: frozenset[Path] = frozenset(), files: dict[str, bytes] | None = None,
) -> str:
    """所有普通源文件的内容摘要，不只 dirty / 首个文件。"""
    return _content_digest(root, _list_source_files(root, exclude_dirs=exclude_dirs), files)


def _content_digest(root: Path, rels: Iterable[str], files: dict[str, bytes] | None = None) -> str:
    root = io_path(root)
    h = hashlib.sha256()
    for rel in sorted(rels):
        path = root / rel
        h.update(rel.encode("utf-8"))
        if path.is_file():
            data = path.read_bytes()
            h.update(data)
            if files is not None:
                files[rel] = hashlib.sha256(data).digest()
    return h.hexdigest()[:16]
