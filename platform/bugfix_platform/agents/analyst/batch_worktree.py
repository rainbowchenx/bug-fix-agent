"""Persistent batch checkouts with a committed checkpoint per successful ticket."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from tempfile import gettempdir
from typing import Any
from uuid import uuid4

from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_contracts.repair import PatchSet
from bugfix_platform.workspace_fingerprint import _SKIP_COPY, _SKIP_FILES, io_path

# Standard JS/TS verification output from c8, Jest, and Playwright.
_TEST_OUTPUT_DIRS = frozenset({"coverage", "test-results", "playwright-report"})


class BatchStateError(RuntimeError):
    """The next ticket cannot safely reuse this checkout."""


class BatchJoinError(RuntimeError):
    """A new repository could not join the batch; the existing checkout is unchanged."""


def _git(path: Path, *args: str, check: bool = True, stdin: bytes | None = None) -> str:
    # ``core.longpaths`` 用 ``-c`` 逐次传，不写进用户仓的 config：平台不该改别人的
    # 仓配置，而 Windows 上 checkout 深路径时 git 自己就会撞 MAX_PATH。
    result = subprocess.run(
        ["git", "--literal-pathspecs", "-c", "core.hooksPath=" + os.devnull,
         "-c", "core.longpaths=true", "-C", str(path), *args],
        input=stdin, capture_output=True, check=False,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )
    if result.returncode:
        if not check:
            return ""
        if args[0] == "merge-tree" and result.returncode == 1:
            conflicts = result.stdout.decode("utf-8", errors="replace").split("\0")[1:]
            raise BatchStateError(f"本地基线合并冲突，未同步 {path}：{', '.join(filter(None, conflicts[:10]))}")
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {args[0]} failed in {path}: {detail}")
    return result.stdout.decode("utf-8", errors="surrogateescape")


def _branch_commit(repo: Path, name: str) -> str:
    """Resolve exact branch refs only. Never fetch or interpret Git revision expressions."""
    if (not isinstance(name, str) or not name.strip() or name.startswith(("-", "refs/"))
            or name in {"HEAD", "origin/HEAD"} or "\0" in name
            or _git(repo, "check-ref-format", "--normalize", f"refs/heads/{name}",
                    check=False).rstrip("\r\n") != f"refs/heads/{name}"):
        raise ValueError(f"Invalid fix_branch: {name!r}")
    refs = ([f"refs/remotes/{name}"] if name.startswith("origin/") else
            [f"refs/heads/{name}", f"refs/remotes/origin/{name}"])
    for ref in refs:
        sha = _git(repo, "show-ref", "--verify", "--hash", ref, check=False).strip()
        if sha:
            return sha
    raise ValueError(f"fix_branch {name!r} not found in {repo}; fetch the branch first")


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


_ROOT_ENV = "BUGFIX_WORKTREE_ROOT"


def _inside_source_tree(path: Path, source: Path) -> bool:
    try:
        return path.resolve().is_relative_to(source.resolve())
    except ValueError:
        return False


def _worktree_base(source: Path) -> Path | None:
    override = (os.environ.get(_ROOT_ENV) or "").strip()
    if not override:
        return None
    base = Path(override).expanduser()
    if not base.is_absolute():
        return None
    base = base.resolve()
    if _inside_source_tree(base, source):
        raise ValueError(
            f"{_ROOT_ENV} must not point inside the source work tree: {base}"
        )
    return base


def _checkout_root(source: Path, manifest: Path | None, batch_id: str) -> Path:
    """批次 worktree 的落点：尽量短，且不写进源仓。

    旧路径 ``<temp>/bugfix-batches/<32 位 hex>/worktree`` 在 Windows 上有 100+ 字符
    固定开销：electron 仓里一条 121 字符的目录拼出来正好 248 字符，顶在 Windows
    目录上限（MAX_PATH 260 − 12）上，``git worktree add`` 直接 ``Filename too long``。
    所以目录名只取 batchId 前 8 位，并允许 ``BUGFIX_WORKTREE_ROOT`` 指到更短的根
    （如 ``C:\\bt``）。

    新建批次时 ``BUGFIX_WORKTREE_ROOT`` 优先于外置产物旁的 ``batches/`` 落点；resume
    走 ``_resume_root()`` 读 manifest，不经过这里。
    """
    short = batch_id[:8]
    if base := _worktree_base(source):
        return base / short / "worktree"
    if manifest and not manifest.is_relative_to(source):
        return manifest.parent / "batches" / short / "worktree"
    return Path(gettempdir()).resolve() / "bt" / short / "worktree"


def _legacy_checkout_root(source: Path, manifest: Path | None, batch_id: str) -> Path:
    """升级前的落点，只用于 resume 兼容：新路径找不到时回退。"""
    if manifest and not manifest.is_relative_to(source):
        return manifest.parent / "batches" / batch_id / "worktree"
    return Path(gettempdir()).resolve() / "bugfix-batches" / batch_id / "worktree"


def _resume_root(source: Path, manifest: Path | None, batch_id: str, recorded: Any) -> Path:
    """resume 时优先用 manifest 里记下的 root，其次新路径，最后旧路径。

    三个候选都要过 ``check_ready()``（仓是源仓的 worktree、分支一致、无未提交改动），
    所以猜错只会报错，不会改到别的目录。
    """
    candidates: list[Path] = []
    if isinstance(recorded, str) and recorded.strip():
        recorded_path = Path(recorded.strip())
        if not recorded_path.is_absolute():
            raise ValueError("invalid batch worktree identity")
        candidates.append(recorded_path)
    candidates.append(_checkout_root(source, manifest, batch_id))
    candidates.append(_legacy_checkout_root(source, manifest, batch_id))
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


_BRANCH_SLUG = re.compile(r"[^A-Za-z0-9]+")


def branch_slug(text: str, limit: int = 40) -> str:
    """把自由文本压成 URL 安全的小写片段。"""
    cleaned = _BRANCH_SLUG.sub("-", text or "").strip("-").lower()
    return "-".join(word for word in cleaned.split("-") if word)[:limit].strip("-")


def describe_branch(defect_id: str, *hints: str) -> str:
    """``bugfix/<票号>-<意图>``：分支名直接说明修的是哪张票、哪类问题。

    票号保留原始大小写（``BGCM...``），只有描述部分小写。
    批量场景请用 ``batch_branch``：这个批次只建一个分支，用首票号命名会误导。
    """
    head = _BRANCH_SLUG.sub("-", defect_id or "defect").strip("-")
    tail = [branch_slug(hint) for hint in hints if branch_slug(hint)]
    slug = "-".join([head, *dict.fromkeys(tail)])
    return f"bugfix/{slug}"


def batch_branch(product_line: str, tickets: int, *, now: datetime | None = None) -> str:
    """批次分支名：``bugfix/batch-<产品线>-<票数>tickets-<yyyymmdd>``。

    批次里所有票共用这一个分支，因此不能拿某一张票的号命名——首票可能恰好是
    没有产出的 plan_only，用它命名会让 review 的人看不出这个分支修了哪几张票。
    产品线为空时退成 ``bugfix/batch-<票数>tickets-<yyyymmdd>``。
    ``_unique_branch`` 会在同一天重复跑时追加序号``-2``、``-3``。
    """
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d")
    count = max(1, int(tickets))
    parts = ["batch"]
    if line := branch_slug(product_line):
        parts.append(line)
    parts.append(f"{count}tickets")
    parts.append(stamp)
    return "bugfix/" + "-".join(parts)


def _branch_head(repo: Path, branch: str) -> str:
    # 空结果才表示不存在，读取 Git 失败必须上抛。
    ref = f"refs/heads/{branch}"
    rows = _git(repo, "for-each-ref", "--format=%(objectname) %(refname)", ref)
    return next((sha for row in rows.splitlines() for sha, name in [row.split(" ", 1)] if name == ref), "")


def _registration(repo: Path, destination: Path) -> list[str] | None:
    for record in _git(repo, "worktree", "list", "--porcelain", "-z").split("\0\0"):
        fields = record.split("\0")
        if fields[0].startswith("worktree ") and Path(fields[0][9:]).resolve() == destination.resolve():
            return fields
    return None


def _rollback_join(repo: Path, destination: Path, branch: str, expected: str) -> None:
    """Only undo this add. A changed branch or ambiguous checkout stops the batch."""
    current = _branch_head(repo, branch)
    registered = _registration(repo, destination)
    if current and current != expected:
        raise BatchStateError(f"Branch moved during checkout: {branch} in {repo}")
    if registered is not None:
        if f"branch refs/heads/{branch}" not in registered or f"HEAD {expected}" not in registered:
            raise BatchStateError(f"Unconfirmed worktree ownership: {destination}")
        _git(repo, "worktree", "remove", "--force", str(destination))
        if _registration(repo, destination) is not None:
            raise BatchStateError(f"Worktree is still registered: {destination}")
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise BatchStateError(f"Checkout files remain at {destination}")
    if current:
        # Git refuses to delete a branch still in use by another worktree.
        if _branch_head(repo, branch) != expected:
            raise BatchStateError(f"Branch changed during rollback: {branch}")
        _git(repo, "branch", "-D", branch)
        if _branch_head(repo, branch):
            raise BatchStateError(f"Branch remains after rollback: {branch}")


def _source_heads(source: Path, repos: tuple[Path, ...]) -> dict[str, str]:
    return {
        relative.as_posix(): _git(source / relative, "rev-parse", "HEAD").strip()
        for relative in repos
    }


def _join_recoverable(
    *,
    existing: BatchWorktree,
    existing_heads: dict[str, str],
    pre_source_heads: dict[str, str],
) -> bool:
    try:
        if existing.check_ready() != existing_heads:
            return False
    except RuntimeError:
        return False
    for key, sha in pre_source_heads.items():
        if _git(existing.source / Path(key), "rev-parse", "HEAD").strip() != sha:
            return False
    return True


def _unique_branch(repos: tuple[Path, ...], base: str) -> str:
    """Choose a branch name that's available in every selected repository."""
    for index in range(1, 1000):
        candidate = base if index == 1 else f"{base}-{index}"
        if not any(_git(repo, "rev-parse", "--verify", f"refs/heads/{candidate}", check=False).strip()
                   for repo in repos):
            return candidate
    raise RuntimeError(f"cannot allocate a branch name for {base}")


def _save_manifest(path: Path, data: dict) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data), encoding="utf-8")
    temp.replace(path)


def _merge_target(repo: Path, head: str, new: str) -> str:
    """Compute without touching the index, files or refs, including on conflict."""
    common = _git(repo, "merge-base", head, new).strip()
    if common == new:
        return head
    if common == head:
        return new
    tree = _git(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", head, new)
    return _git(repo, "-c", "user.name=Bugfix Agent", "-c", "user.email=bugfix-agent@localhost",
                "-c", "commit.gpgSign=false", "commit-tree", tree.split("\0")[0],
                "-p", head, "-p", new, "-m", f"Merge local baseline {new[:10]} into repair batch").strip()


def _move_checkout(repo: Path, branch: str, old: str, new: str) -> None:
    # Two-tree checkout refuses overlapping changes. Never hard-reset or clean user files.
    ref = f"refs/heads/{branch}"
    if _git(repo, "symbolic-ref", "HEAD").strip() != ref or _branch_head(repo, branch) != old:
        raise BatchStateError(f"同步时隔离分支已变化：{repo}")
    _git(repo, "read-tree", "-m", "-u", "--no-recurse-submodules", old, new)
    try:
        _git(repo, "update-ref", ref, new, old)
    except BaseException:
        _git(repo, "read-tree", "-m", "-u", "--no-recurse-submodules", new, old)
        raise


@dataclass(frozen=True)
class BatchWorktree:
    source: Path
    root: Path
    branch: str
    repos: tuple[Path, ...]
    fix_branch: str | None = None

    @classmethod
    def open(
        cls, source: Path, artifact: Path | None, roots: list[RepoRoot], *,
        create: bool, resume: bool, branch_name: str | None = None,
        fix_branch: str | None = None,
        targets: tuple[Path, ...] | None = None, existing: BatchWorktree | None = None,
        sync_notes: list[str] | None = None,
    ) -> BatchWorktree | None:
        source = source.resolve()
        manifest = artifact.resolve() / ".bugfix" / "batch-worktree.json" if artifact else None
        if existing is None and resume and manifest and manifest.is_file():
            data = json.loads(manifest.read_text(encoding="utf-8"))
            if Path(data["source"]) != source:
                raise ValueError("batch worktree belongs to a different source directory")
            branch = data["branch"]
            batch_id = data["batchId"]
            if not 8 <= len(batch_id) <= 32 or not all(c in "0123456789abcdef" for c in batch_id):
                raise ValueError("invalid batch worktree identity")
            if not branch.startswith("bugfix/") or branch != data["branch"].strip():
                raise ValueError("invalid batch worktree identity")
            batch = cls(source, _resume_root(source, manifest, batch_id, data.get("root")),
                        branch, tuple(Path(repo) for repo in data["repos"]), data.get("fixBranch"))
            if fix_branch is not None and batch.fix_branch != fix_branch:
                raise BatchStateError("Batch worktree does not match fix_branch")
            before = batch.check_ready()
            if sync_notes is not None:
                sync_notes.extend(batch._sync_local(manifest, data, before))
            return batch
        if not create:
            return None
        batch, _ = cls.prepare_for_edit(
            source, artifact, roots, branch_name=branch_name, fix_branch=fix_branch,
            targets=targets, existing=existing,
        )
        return batch

    @classmethod
    def prepare_for_edit(
        cls, source: Path, artifact: Path | None, roots: list[RepoRoot], *,
        branch_name: str | None = None, fix_branch: str | None = None,
        targets: tuple[Path, ...] | None = None, existing: BatchWorktree | None = None,
    ) -> tuple[BatchWorktree | None, dict[str, str] | None]:
        """Return the checkout and its freshly checked bases for this edit only."""
        source = source.resolve()
        manifest = artifact.resolve() / ".bugfix" / "batch-worktree.json" if artifact else None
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
            if existing is not None:
                raise BatchStateError("Cannot locate repositories for the existing batch")
            # The programmatic analyst also accepts synthetic non-Git inputs.
            # Normal platform runs discover Git repositories before reaching Agent3.
            return None, None

        if existing:
            fix_branch = existing.fix_branch
            try:
                existing_heads = existing.check_ready()
            except RuntimeError as err:
                raise BatchStateError(str(err)) from err
        else:
            existing_heads = {}
        locations: dict[Path, str] = {}
        baselines = {}

        def wanted(relative: Path) -> bool:
            return targets is None or any(path.is_relative_to(relative) for path in targets)

        def register(relative: Path, head: str) -> None:
            if not wanted(relative):
                return
            repo = source / relative
            if relative.as_posix() in existing_heads:
                head = existing_heads[relative.as_posix()]
            elif not repo.resolve().is_relative_to(source) or not _repo_root(repo):
                raise ValueError(f"Initialize the local Git submodule before running Agent3: {relative}")
            elif _git(repo, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all").strip():
                raise ValueError(f"Commit or set aside tracked changes before applying fixes: {relative}")
            elif fix_branch is None and (checked_out := _git(repo, "rev-parse", "HEAD").strip()) != head:
                # 子模块内容干净，但检出在另一个提交上：父仓 gitlink 决定 batch worktree
                # 检出哪个提交，Agent-2/3 读的却是源仓工作树。分析过的文件在 worktree 里
                # 可能根本不存在，交付前才会以 baseline differs 拒掉整票。
                raise ValueError(
                    f"Submodule {relative.as_posix()} is checked out at {checked_out[:12]} but the parent "
                    f"records {head[:12]}; the batch worktree would not contain the analyzed files. "
                    "Run 'git submodule update' or commit the pointer before running Agent3."
                )
            locations[relative] = head
            for child, commit in _gitlinks(repo, head).items():
                register(relative / child, commit)

        for relative in dict.fromkeys(top_repos):
            if wanted(relative):
                repo = source / relative
                head = existing_heads.get(relative.as_posix())
                if not head:
                    head = (_branch_commit(repo, fix_branch) if fix_branch is not None
                            else _git(repo, "rev-parse", "HEAD").strip())
                    if manifest:
                        name = fix_branch or _git(repo, "branch", "--show-current").strip()
                        remote_only = fix_branch and fix_branch.startswith("origin/")
                        local = name if name and not remote_only and _branch_head(repo, name) == head else None
                        baselines[relative.as_posix()] = {"branch": local, "initial": head, "synced": head}
                register(relative, head)
        if not locations:
            raise ValueError("No Git repository owns the proposed repair paths")
        added = {relative: head for relative, head in locations.items() if relative.as_posix() not in existing_heads}
        if not added:
            return existing, existing_heads

        if manifest and existing and manifest.is_file():
            prior = json.loads(manifest.read_text(encoding="utf-8"))
            baselines = {**prior.get("baselines", {}), **baselines}

        batch_id = existing.root.parent.name if existing else uuid4().hex
        # batchId 只用于 worktree 路径；分支名按批次命名，见 batch_branch()。
        # 新批次把 batchId 前 8 位带进分支名：同日重跑不撞名，残留分支也能一眼认出来。
        # 已有批次必须沿用 existing.branch —— heads() 用同一个分支名校验每一个仓，
        # 重新分配会让批次里出现两个分支名，check_ready() 直接 ownership check failed。
        base_branch = f"{branch_name}-{batch_id[:8]}" if branch_name else f"bugfix/batch-{batch_id[:8]}"
        branch = existing.branch if existing else _unique_branch(tuple(source / repo for repo in locations), base_branch)
        root = existing.root if existing else _checkout_root(source, manifest, batch_id)
        all_repos = dict.fromkeys([*(existing.repos if existing else ()), *locations])
        # Parent repos must be processed before their submodules.
        batch = cls(source, root, branch, tuple(sorted(all_repos, key=lambda path: len(path.parts))), fix_branch)
        # 只记录「本次真正发起过 worktree add 的仓」。前置检查保证了两件事，所以清理
        # 可以放心撤销：分支在 add 之前不存在（branch -D 只会删我们自己建的），
        # 目标目录在 add 之前是空的或不存在（worktree remove --force 不会删掉别人的
        # 内容）。别人的 worktree / 分支（含上一批的 repair commit）一律不碰。
        attempted: list[Path] = []
        created_parents: list[Path] = []
        join_heads = dict(locations)
        pre_source_heads = _source_heads(source, tuple(Path(p) for p in join_heads))
        try:
            for relative, head in added.items():
                repo = source / relative
                destination = root / relative
                if _branch_head(repo, branch):
                    raise RuntimeError(f"Branch {branch} already exists in {repo}; refusing to reuse or delete it.")
                if _registration(repo, destination) is not None:
                    raise BatchStateError(f"Worktree already registered: {destination}")
                # 父仓 checkout 会为 submodule 预留一个空目录，那是合法落点；只有目录
                # 里已经有东西（或不是目录）才拒绝。
                if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
                    raise BatchStateError(
                        f"Worktree destination is not empty: {destination}; refusing to overwrite it."
                    )
                parent = destination.parent
                while not parent.exists():
                    created_parents.append(parent)
                    parent = parent.parent
                destination.parent.mkdir(parents=True, exist_ok=True)
                attempted.append(relative)
                _git(repo, "worktree", "add", "--no-track", "-b", branch, str(destination), head)
            checked_heads = batch.check_ready()
            if manifest:
                manifest.parent.mkdir(parents=True, exist_ok=True)
                _save_manifest(manifest, {
                    "source": str(source), "batchId": batch_id, "branch": branch, "root": str(root),
                    "repos": [repo.as_posix() for repo in batch.repos],
                    "baselines": baselines,
                    **({"fixBranch": fix_branch} if fix_branch is not None else {}),
                })
        except BaseException as err:
            failures = []
            for relative in reversed(attempted):
                try:
                    _rollback_join(source / relative, root / relative, branch, join_heads[relative])
                except (RuntimeError, OSError) as cleanup_error:
                    failures.append(f"{root / relative}: {cleanup_error}")
            for parent in created_parents:
                try:
                    parent.rmdir()
                except OSError:
                    pass
            if failures:
                raise BatchStateError("Could not roll back checkout: " + "; ".join(failures)) from err
            if existing is not None and isinstance(err, (RuntimeError, OSError)) and not isinstance(err, BatchStateError):
                try:
                    healthy = _join_recoverable(
                        existing=existing, existing_heads=existing_heads, pre_source_heads=pre_source_heads,
                    )
                except (RuntimeError, OSError) as check_error:
                    raise BatchStateError(f"Cannot verify batch after checkout failure: {check_error}") from err
                if not healthy:
                    raise BatchStateError(f"Batch changed during checkout: {err}") from err
                raise BatchJoinError(str(err)) from err
            raise
        return batch, checked_heads

    def _sync_local(self, manifest: Path, data: dict, before: dict[str, str]) -> list[str]:
        """Plan all local updates before moving any checkout. Only called under the run lock."""
        records = data.get("baselines") or {}
        notes = []
        try:
            advanced = False
            targets = {}
            for relative in self.repos:
                if any(parent in self.repos for parent in relative.parents):
                    continue  # Submodules follow their parent's gitlink, never their own branch.
                key = relative.as_posix()
                record = records.get(key)
                if not record or not record.get("branch"):
                    notes.append(f"{key} 缺少可靠的本地基线分支，沿用原工作树。")
                    continue
                branch, old = record["branch"], record["synced"]
                source, repo = self.source / relative, self.root / relative
                if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", old) or branch == self.branch:
                    raise BatchStateError(f"无效的本地基线记录：{key}")
                _git(source, "check-ref-format", f"refs/heads/{branch}")
                new = _branch_head(source, branch)
                if not new:
                    raise BatchStateError(f"{key} 本地基线分支 {branch} 已不存在，未切换到其他分支")
                status = _git(source, "--no-optional-locks", "status", "--porcelain", "-z",
                              "--untracked-files=normal", "--ignore-submodules=all")
                if any(row and (not row.startswith("?? ") or not _SKIP_COPY.intersection(Path(row[3:]).parts))
                       for row in status.split("\0")):
                    notes.append(f"{key} 源仓有未提交的修改，续跑只读取 {branch} 已提交的内容。")
                head = before[key]
                if head != old and _git(repo, "merge-base", old, head, check=False).strip() != old:
                    raise BatchStateError(f"{key} 隔离分支已偏离已同步基线 {old[:10]}")
                if new == old:
                    continue
                if _git(repo, "merge-base", old, new, check=False).strip() != old:
                    raise BatchStateError(f"{key} 本地分支 {branch} 历史已改写，不能自动同步")
                target = _merge_target(repo, head, new)
                if target != head:
                    targets[key] = target
                    if any(relative in sub.parents for sub in self.repos):
                        links = _gitlinks(repo, target)
                        for child, sha in _gitlinks(repo, head).items():
                            if relative / child in self.repos and links.get(child) != sha:
                                raise BatchStateError(f"{key} 子模块指针变化，需核对后再同步：{child}")
                advanced = True
                record["synced"] = new
                notes.append(f"{key} 已同步本地 {branch}，{old[:10]} → {new[:10]}。")

            if targets:
                if self.check_ready() != before:
                    raise BatchStateError("预检期间隔离工作区发生变化")
                moved = []
                try:
                    for key, target in targets.items():
                        _move_checkout(self.root / key, self.branch, before[key], target)
                        moved.append(key)
                    if self.check_ready() != {**before, **targets}:
                        raise BatchStateError("同步期间隔离工作区发生变化")
                    _save_manifest(manifest, data)
                except BaseException as error:
                    failures = []
                    for key in reversed(moved):
                        try:
                            _move_checkout(self.root / key, self.branch, targets[key], before[key])
                        except (OSError, RuntimeError) as rollback:
                            failures.append(str(rollback))
                    if failures:
                        raise BatchStateError(f"{error}；同步回滚失败，请核对工作树：{failures}") from error
                    raise
            elif advanced:
                _save_manifest(manifest, data)
        except (RuntimeError, OSError, KeyError, TypeError, ValueError) as err:
            raise BatchStateError(f"本地基线同步中止：{err}") from err
        return notes

    def heads(self) -> dict[str, str]:
        heads = {}
        for relative in self.repos:
            repo = self.root / relative
            if (relative.is_absolute() or ".." in relative.parts or not repo.resolve().is_relative_to(self.root)
                    or not (repo / ".git").is_file()):
                raise RuntimeError(f"Batch Git worktree ownership check failed: {repo}")
            # Read all three values from the same Git process. Ambiguous output must fail closed.
            metadata = _git(repo, "rev-parse", "--path-format=absolute", "--show-toplevel",
                            "--git-common-dir", "HEAD", check=False).splitlines()
            if (len(metadata) != 3 or not all(metadata) or Path(metadata[0]).resolve() != repo.resolve()
                    or _git(repo, "symbolic-ref", "HEAD", check=False).strip() != f"refs/heads/{self.branch}"):
                raise RuntimeError(f"Batch Git worktree ownership check failed: {repo}")
            common = Path(metadata[1])
            source_common = Path(_git(
                self.source / relative, "rev-parse", "--path-format=absolute", "--git-common-dir",
            ).strip())
            if common.resolve() != source_common.resolve():
                raise RuntimeError(f"Batch Git worktree belongs to a different repository: {repo}")
            heads[relative.as_posix()] = metadata[2]
        return heads

    def check_ready(self) -> dict[str, str]:
        heads = self.heads()
        changes = list(self.changes()) + [p.name for p in self.shell_extras()]
        if changes:
            raise BatchStateError(f"Batch worktree has unfinished changes: {self.root} ({', '.join(changes[:10])})")
        for relative in self.repos:
            repo = self.root / relative
            head = heads[relative.as_posix()]
            if _git(repo, "diff", "--cached", "--name-only", "-z", "--ignore-submodules=none", head):
                raise RuntimeError(f"Batch worktree has an unfinished index: {repo}")
            for child, sha in _gitlinks(repo, head).items():
                key = (relative / child).as_posix()
                if key in heads and heads[key] != sha:
                    raise RuntimeError(f"Batch submodule is out of sync: {relative / child}")
                if key not in heads and _repo_root(repo / child):
                    raise RuntimeError(f"Unexpected checkout of unselected submodule: {relative / child}")
        return heads

    def changes(self) -> dict[str, tuple[Path, str]]:
        paths = {}
        for relative in self.repos:
            repo = self.root / relative
            changed = _git(repo, "diff", "HEAD", "--name-only", "-z", "--no-renames", "--ignore-submodules=all")
            new = _git(repo, "ls-files", "-z", "--others", "--exclude-standard")
            inputs = [path for path in new.split("\0") if Path(path).name not in _SKIP_FILES
                      and not (_SKIP_COPY | _TEST_OUTPUT_DIRS).intersection(Path(path).parts[:-1])]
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
            file = io_path(self.root / item.path)
            if file.is_symlink() or not file.resolve().is_relative_to(io_path(self.root)):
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
                shutil.rmtree(io_path(path))
            else:
                path.unlink()

    def shell_extras(self) -> list[Path]:
        if Path(".") in self.repos:
            return []
        roots = {repo.parts[0] for repo in self.repos}
        return [path for path in self.root.iterdir() if path.name not in roots]

    def inventory(self) -> list[dict[str, Any]]:
        """每个源仓的 worktree 占用（只读），供报告输出。"""
        out: list[dict[str, Any]] = []
        for relative in self.repos:
            repo = self.source / relative
            text = _git(repo, "worktree", "list", "--porcelain", check=False)
            out.append({
                "repo": relative.as_posix(),
                "worktrees": [line for line in text.splitlines() if line.strip()],
            })
        return out

    def cleanup_commands(self) -> list[str]:
        """清理命令清单（只读提示）。平台不会自动清理：补丁还要 review。"""
        ordered = sorted(self.repos, key=lambda repo: len(repo.parts), reverse=True)
        return [
            f'git -C "{self.source / relative}" worktree remove "{self.root / relative}"'
            for relative in ordered
        ]
