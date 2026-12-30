"""Read-only workspace fingerprints shared by investigation and repair."""
import hashlib
import os
import subprocess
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


def _git_entries(repo: Path) -> set[str]:
    # Pin .git explicitly: a broken worktree must not resolve to a parent repository.
    result = subprocess.run(
        ["git", "-c", "core.longpaths=true", "--git-dir=.git", "--work-tree=.",
         "ls-files", "--cached", "--others", "--exclude-standard", "-z",
         *(f"--exclude={name}/" for name in sorted(_SKIP_COPY))],
        cwd=repo, capture_output=True, check=False,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files failed in {repo}: {detail}")
    return {os.fsdecode(name).rstrip("/") for name in result.stdout.split(b"\0") if name}


def _list_source_files(root: Path, *, exclude_dirs: frozenset[Path] = frozenset()) -> list[str]:
    root = io_path(root)
    # Agent2 can fingerprint a not-yet-created input. Never suppress a traversal failure.
    if not root.exists():
        return []
    excluded = {io_path(d) for d in exclude_dirs}
    out: list[str] = []

    def visit(base: Path) -> None:
        entries = None
        folders: set[str] = set()
        for dirpath, dirnames, filenames in source_walk(base):
            current = Path(dirpath)
            if ".git" in dirnames or ".git" in filenames:
                if current != base:
                    dirnames.clear()
                    visit(current)
                    continue
                entries = _git_entries(current)
                # Walk only parents of selected files. Gitlinks and nested repos
                # appear as directory entries and get their own Git rules.
                for name in entries:
                    parent = name.rpartition("/")[0]
                    while parent and parent not in folders:
                        folders.add(parent)
                        parent = parent.rpartition("/")[0]
            prefix = current.relative_to(base).as_posix() + "/" if current != base else ""
            dirnames[:] = [
                d for d in dirnames if d not in _SKIP_COPY and current / d not in excluded
                and (entries is None or prefix + d in folders or prefix + d in entries)
            ]
            for name in filenames:
                if name in _SKIP_FILES or (entries is not None and prefix + name not in entries):
                    continue
                out.append((current / name).relative_to(root).as_posix())

    visit(root)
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
