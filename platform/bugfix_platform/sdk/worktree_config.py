"""Expose local project integrations without writing into a Git checkout."""

from __future__ import annotations

import os
import shutil
import subprocess
import warnings
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator

from bugfix_platform.sdk.skill_inject import InjectedSkill, _load_skill


@dataclass(frozen=True)
class LocalRepo:
    source: Path
    relative: Path

    @cached_property
    def tracked(self) -> set[Path] | None:
        # A multi-repository workspace may have local settings above its Git roots.
        if self.relative == Path(".") and not (self.source / ".git").exists():
            return set()
        try:
            result = subprocess.run(
                ["git", "-C", str(self.source), "ls-files", "-z", "--cached", "--with-tree=HEAD",
                 "--", ".mcp.json", ".claude/skills", ".bugfix/skills"],
                capture_output=True, check=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            warnings.warn(f"Skipping local integrations: cannot check Git index in {self.source}", RuntimeWarning)
            return None
        return {Path(os.fsdecode(name)) for name in result.stdout.split(b"\0") if name}

    def local_file(self, path: Path) -> bool:
        return (path.is_file() and path.resolve() == path and self.tracked is not None
                and path.relative_to(self.source) not in self.tracked)

    def skills(self, checkout: Path, folders: tuple[str, ...] = (".claude", ".bugfix")) -> Iterator[InjectedSkill]:
        target = checkout / self.relative
        if not target.is_dir() or target.resolve() != target or target == self.source:
            return
        for folder in folders:
            if folder == ".bugfix" and self.relative != Path("."):
                continue
            directory = self.source / folder / "skills"
            if not directory.is_dir() or directory.resolve() != directory:
                continue
            destination = target / folder / "skills"
            if destination.resolve() != destination:
                continue
            kind = "claude_dir" if folder == ".claude" else "bugfix"
            names = set()
            for path in destination.glob("*/SKILL.md"):
                if path.resolve() == path and (skill := _load_skill(path, source=kind)):
                    names.add(skill.name)
            for path in sorted(directory.glob("*/SKILL.md")):
                if os.path.lexists(destination / path.parent.name) or not self.local_file(path):
                    continue
                skill = _load_skill(path, source=kind, repo_id=self.relative.as_posix())
                if skill and skill.name not in names:
                    names.add(skill.name)
                    yield skill


@contextmanager
def native_skill_dirs(repos: tuple[LocalRepo, ...], checkout: Path) -> Iterator[list[str]]:
    """Expose only missing Claude skills and their local resources via --add-dir."""
    selected = [(repo, skill.skill_md.parent) for repo in repos for skill in repo.skills(checkout, (".claude",))]
    if not selected:
        yield []
        return
    with TemporaryDirectory(prefix="bugfix-skills-") as temp:
        roots: dict[Path, str] = {}
        for repo, folder in selected:
            root = Path(temp) / str(len(roots))
            extra = roots.setdefault(repo.relative, str(root))
            destination = Path(extra) / ".claude" / "skills" / folder.name
            for base, dirs, files in os.walk(folder):
                current = Path(base)
                dirs[:] = [d for d in dirs if d != ".git" and (current / d).resolve() == current / d]
                for name in files:
                    path = current / name
                    if name == ".git" or not repo.local_file(path):
                        continue
                    output = destination / path.relative_to(folder)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(path, output)
        yield list(roots.values())
