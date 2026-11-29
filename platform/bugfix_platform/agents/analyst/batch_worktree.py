"""Persistent batch checkouts with a committed checkpoint per successful ticket."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import gettempdir
from uuid import uuid4

from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_contracts.repair import PatchSet
from bugfix_platform.workspace_fingerprint import _SKIP_COPY, _SKIP_FILES


class BatchStateError(RuntimeError):
    """The next ticket cannot safely reuse this checkout."""


def _git(path: Path, *args: str, check: bool = True, stdin: bytes | None = None) -> str:
    result = subprocess.run(
        ["git", "--literal-pathspecs", "-c", "core.hooksPath=" + os.devnull, "-C", str(path), *args],
        input=stdin, capture_output=True, check=False,
    )
    if result.returncode:
        if not check:
            return ""
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {args[0]} failed in {path}: {detail}")
    return result.stdout.decode("utf-8", errors="surrogateescape")


def _repo_root(path: Path) -> bool:
    top = _git(path, "rev-parse", "--show-toplevel", check=False).strip()
    return bool(top) and Path(top).resolve() == path.resolve()


@lru_cache(maxsize=128)
def _gitlinks(path: Path, head: str) -> dict[Path, str]:
    return {
        Path(name): metadata.split()[2]
        for record in _git(path, "ls-tree", "-rz", head).split("\0") if record
        for metadata, name in [record.split("\t", 1)]
        if metadata.startswith("160000 ")
    }


def _checkout_root(source: Path, manifest: Path | None, batch_id: str) -> Path:
    if manifest and not manifest.is_relative_to(source):
        return manifest.parent / "batches" / batch_id / "worktree"
    return Path(gettempdir()).resolve() / "bugfix-batches" / batch_id / "worktree"


@dataclass(frozen=True)
class BatchWorktree:
    source: Path
    root: Path
    branch: str
    repos: tuple[Path, ...]

    @classmethod
    def open(
        cls, source: Path, artifact: Path | None, roots: list[RepoRoot], *,
        create: bool, resume: bool,
    ) -> BatchWorktree | None:
        source = source.resolve()
        manifest = artifact.resolve() / ".bugfix" / "batch-worktree.json" if artifact else None
        if resume and manifest and manifest.is_file():
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if Path(data["source"]) != source:
                raise ValueError("batch worktree belongs to a different source directory")
            branch = data["branch"]
            batch_id = data["batchId"]
            if branch != f"bugfix/batch-{batch_id}" or len(batch_id) != 32 or not all(
                c in "0123456789abcdef" for c in batch_id
            ):
                raise ValueError("invalid batch worktree identity")
            batch = cls(source, _checkout_root(source, manifest, batch_id),
                        branch, tuple(Path(repo) for repo in data["repos"]))
            batch.check_ready()
            return batch
        if not create:
            return None

        if _repo_root(source):
            top_repos = [Path(".")]
        else:
            top_repos = [
                relative for repo in roots
                if (relative := Path(repo.path)) != Path(".")
                and (source / relative).resolve().is_relative_to(source)
                and _repo_root(source / relative)
            ]
        if not top_repos:
            # The programmatic analyst also accepts synthetic non-Git inputs.
            # Normal platform runs discover Git repositories before reaching Agent3.
            return None

        locations: dict[Path, str] = {}

        def register(relative: Path, head: str) -> None:
            repo = source / relative
            if not repo.resolve().is_relative_to(source) or not _repo_root(repo):
                raise ValueError(f"Initialize the local Git submodule before running Agent3: {relative}")
            if _git(repo, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all").strip():
                raise ValueError(f"Commit or set aside tracked changes before applying fixes: {relative}")
            locations[relative] = head
            for child, commit in _gitlinks(repo, head).items():
                register(relative / child, commit)

        for relative in dict.fromkeys(top_repos):
            register(relative, _git(source / relative, "rev-parse", "HEAD").strip())

        batch_id = uuid4().hex
        branch = f"bugfix/batch-{batch_id}"
        root = _checkout_root(source, manifest, batch_id)
        batch = cls(source, root, branch, tuple(locations))
        created: list[Path] = []
        try:
            for relative, head in locations.items():
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                _git(source / relative, "worktree", "add", "--no-track", "-b", branch, str(destination), head)
                created.append(relative)
            batch.check_ready()
            if manifest:
                manifest.parent.mkdir(parents=True, exist_ok=True)
                temp = manifest.with_suffix(".tmp")
                temp.write_text(json.dumps({
                    "source": str(source), "batchId": batch_id, "branch": branch,
                    "repos": [repo.as_posix() for repo in batch.repos],
                }), encoding="utf-8")
                temp.replace(manifest)
        except BaseException:
            for relative in reversed(created):
                _git(source / relative, "worktree", "remove", "--force", str(root / relative), check=False)
                _git(source / relative, "branch", "-D", branch, check=False)
            raise
        return batch

    def heads(self) -> dict[str, str]:
        heads = {}
        for relative in self.repos:
            repo = self.root / relative
            if (relative.is_absolute() or ".." in relative.parts or not repo.resolve().is_relative_to(self.root)
                    or not _repo_root(repo) or not (repo / ".git").is_file()
                    or _git(repo, "symbolic-ref", "HEAD", check=False).strip() != f"refs/heads/{self.branch}"):
                raise RuntimeError(f"Batch Git worktree ownership check failed: {repo}")
            common = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
            source_common = Path(_git(
                self.source / relative, "rev-parse", "--path-format=absolute", "--git-common-dir",
            ).strip())
            if common.resolve() != source_common.resolve():
                raise RuntimeError(f"Batch Git worktree belongs to a different repository: {repo}")
            heads[relative.as_posix()] = _git(repo, "rev-parse", "HEAD").strip()
        return heads

    def check_ready(self) -> dict[str, str]:
        heads = self.heads()
        if self.changes() or self.shell_extras():
            raise RuntimeError(f"Batch worktree has unfinished changes: {self.root}")
        for relative in self.repos:
            repo = self.root / relative
            head = heads[relative.as_posix()]
            if _git(repo, "diff", "--cached", "--name-only", "-z", "--ignore-submodules=none", head):
                raise RuntimeError(f"Batch worktree has an unfinished index: {repo}")
            for child, sha in _gitlinks(repo, head).items():
                if heads.get((relative / child).as_posix()) != sha:
                    raise RuntimeError(f"Batch submodule is out of sync: {relative / child}")
        return heads

    def changes(self) -> dict[str, tuple[Path, str]]:
        paths = {}
        for relative in self.repos:
            repo = self.root / relative
            changed = _git(repo, "diff", "HEAD", "--name-only", "-z", "--no-renames", "--ignore-submodules=all")
            new = _git(repo, "ls-files", "-z", "--others", "--exclude-standard")
            inputs = [path for path in new.split("\0") if Path(path).name not in _SKIP_FILES
                      and not _SKIP_COPY.intersection(Path(path).parts)]
            for path in dict.fromkeys([*changed.split("\0"), *inputs]):
                if path:
                    paths[(relative / path).as_posix()] = (relative, path)
        return paths

    def commit(self, bases: dict[str, str], patch: PatchSet, message: str) -> dict[str, str]:
        if self.heads() != bases:
            raise RuntimeError("Batch HEAD changed during the ticket")
        changed = self.changes()
        if set(changed) != {item.path for item in patch.patches}:
            raise RuntimeError("Git changes differ from the archived candidate")
        for item in patch.patches:
            file = self.root / item.path
            if file.is_symlink() or not file.resolve().is_relative_to(self.root):
                raise RuntimeError(f"Unsafe candidate path: {item.path}")
            if item.kind == "delete":
                if file.exists():
                    raise RuntimeError(f"Deleted candidate path returned: {item.path}")
            elif hashlib.sha256(file.read_bytes()).hexdigest()[:16] != item.digest:
                raise RuntimeError(f"Candidate contents changed before commit: {item.path}")
        prepared: dict[str, str] = {}
        for relative in reversed(self.repos):
            repo = self.root / relative
            key = relative.as_posix()
            base = bases[key]
            _git(repo, "read-tree", base)
            local_paths = [path for owner, path in changed.values() if owner == relative]
            if local_paths:
                _git(repo, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul",
                     stdin=b"".join(os.fsencode(path) + b"\0" for path in local_paths))
            for child in _gitlinks(repo, base):
                if sha := prepared.get((relative / child).as_posix()):
                    _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},{child.as_posix()}")
            tree = _git(repo, "write-tree").strip()
            if tree != _git(repo, "rev-parse", f"{base}^{{tree}}").strip():
                prepared[key] = _git(
                    repo, "-c", "user.name=Bugfix Agent", "-c", "user.email=bugfix-agent@localhost",
                    "-c", "commit.gpgSign=false",
                    "commit-tree", tree, "-p", base, "-F", "-", stdin=(message + "\n").encode("utf-8"),
                ).strip()
        if not prepared:
            raise RuntimeError("Archived candidate did not change a Git tree")
        for key, sha in prepared.items():
            _git(self.root / key, "update-ref", f"refs/heads/{self.branch}", sha, bases[key])
        self.clean()
        self.check_ready()
        return prepared

    def reset(self, heads: dict[str, str]) -> None:
        self.heads()
        for relative in self.repos:
            repo = self.root / relative
            _git(repo, "reset", "--hard", "--no-recurse-submodules", heads[relative.as_posix()])
        self.clean()
        self.check_ready()

    def clean(self) -> None:
        for relative in reversed(self.repos):
            _git(self.root / relative, "clean", "-ffdx", "-e", ".codegraph/")
        for path in self.shell_extras():
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()

    def shell_extras(self) -> list[Path]:
        if Path(".") in self.repos:
            return []
        roots = {repo.parts[0] for repo in self.repos}
        return [path for path in self.root.iterdir() if path.name not in roots]
