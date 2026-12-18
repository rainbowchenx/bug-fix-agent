"""Workspace input normalization for single-repo and Electron multi-repo runs."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any


@dataclass(frozen=True)
class Workspace:
    """Resolved workspace root plus optional explicitly selected repo paths."""

    root: Path
    repo_paths: tuple[str, ...] | None = None


def _is_git_repo(path: Path) -> bool:
    git = path / ".git"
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


def normalize_work_dir(
    value: Any,
    cartography_profile: str | None = None,
    *,
    enforce_profile: bool = True,
) -> Workspace:
    """Normalize ``work_dir`` from a path or Electron repo list.

    A list is accepted only for ``cartography_profile="electron_node"`` when
    ``enforce_profile`` is enabled. Every listed path must be a Git repository
    root. Two or more repositories are addressed relative to their common
    ancestor workspace root so existing relative-path and batch-worktree logic
    remains unchanged.
    """
    if isinstance(value, (str, Path)):
        return Workspace(Path(value).expanduser(), None)
    if not isinstance(value, (list, tuple)):
        raise ValueError("work_dir 必须是路径字符串或路径数组")
    if enforce_profile and cartography_profile != "electron_node":
        raise ValueError("只有 cartography_profile=electron_node 时 work_dir 才能填写多个代码仓")
    if not value:
        raise ValueError("work_dir 数组不能为空")

    repos: list[Path] = []
    for index, item in enumerate(value):
        if not isinstance(item, (str, Path)) or not str(item).strip():
            raise ValueError(f"work_dir[{index}] 必须是非空路径")
        path = Path(str(item).strip()).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError) as err:
            raise ValueError(f"work_dir[{index}] 无法解析：{item}: {err}") from err
        if not resolved.is_dir():
            raise ValueError(f"work_dir[{index}] 不是目录：{item}")
        if not _is_git_repo(resolved):
            raise ValueError(f"work_dir[{index}] 不是 Git 仓库根目录：{item}")
        if resolved in repos:
            continue
        repos.append(resolved)

    if not repos:
        raise ValueError("work_dir 数组不能为空")
    if len(repos) == 1:
        return Workspace(repos[0], None)

    for index, first in enumerate(repos):
        for second in repos[index + 1:]:
            if first in second.parents or second in first.parents:
                raise ValueError(
                    "electron_node 多仓路径不能互相包含："
                    f"{first} 与 {second}"
                )
    try:
        common = Path(os.path.commonpath([str(path) for path in repos]))
    except ValueError as err:
        raise ValueError("electron_node 多仓路径必须位于同一盘符/公共目录下") from err
    # Existing batch worktrees treat a Git work_dir as a single repository.
    # If the common ancestor is itself a Git repo, move one level above it.
    while _is_git_repo(common) and common.parent != common:
        common = common.parent
    if not common.is_dir():
        raise ValueError(f"多仓公共工作目录不存在：{common}")

    relative: list[str] = []
    for repo in repos:
        try:
            rel = repo.relative_to(common)
        except ValueError as err:
            raise ValueError(f"代码仓不在公共工作目录下：{repo}") from err
        if not rel.parts or rel.as_posix() in {"", "."}:
            raise ValueError(f"代码仓路径不能等于工作目录：{repo}")
        relative.append(rel.as_posix())
    return Workspace(common, tuple(relative))


def checked_relative(value: str) -> Path:
    path = Path(value.replace("\\", "/"))
    if not path.parts or PureWindowsPath(value).anchor or ".." in path.parts:
        raise ValueError(f"Repair target is outside the workspace: {value}")
    return path


def repo_file_matches(root: Path, repos: tuple[Path, ...], path: Path) -> set[Path]:
    """Check exact paths only. Never infer ownership from a basename or a symlink escape."""
    matches = set()
    for repo in repos:
        base = (root / repo).resolve()
        file = base / path
        if base.is_relative_to(root) and file.is_file() and file.resolve().is_relative_to(base):
            matches.add(repo / path)
    return matches
