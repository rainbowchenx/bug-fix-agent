"""批次 worktree 的路径与清理安全性（真实 git）。

清理是危险操作：``worktree remove --force`` + ``branch -D`` 能删掉别人的 worktree
和别人的分支（含上一批的 repair commit）。这里的用例全部围绕一条不变量：

    **只撤销本次调用造成的变化。** add 之前就存在的目录或分支，一律不碰。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_platform.agents.analyst import batch_worktree as bw


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return proc.stdout.decode("utf-8").strip()


def init_repo(repo: Path, name: str = "a.ts") -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text("export const a = 1;\n", encoding="utf-8")
    git(repo, "init")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.test")
    git(repo, "add", "--all")
    git(repo, "commit", "-m", "baseline")
    return repo


def roots(*names: str) -> list[RepoRoot]:
    return [RepoRoot(path=name, kind="git") for name in names]


def worktrees(repo: Path) -> list[str]:
    return [line for line in git(repo, "worktree", "list", "--porcelain").splitlines() if line.startswith("worktree ")]


def branch_exists(repo: Path, branch: str) -> bool:
    proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", f"refs/heads/{branch}"],
                          capture_output=True, check=False)
    return proc.returncode == 0


def branches(repo: Path) -> list[str]:
    return sorted(git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines())


# --- 路径：短根 ------------------------------------------------------------------


DEEP = "nginx/html/WebConfigCtrl/PackagesZX/R0101/webs_5.0_isapi/doc/Common/vue/libs/jsWebControl/playctrl/PlayCtrlWasm/hasWorker"


def test_default_root_is_short_enough_for_windows_directories(monkeypatch):
    monkeypatch.delenv("BUGFIX_WORKTREE_ROOT", raising=False)
    root = bw._checkout_root(Path("D:/src"), None, "3ce73656d83f4ce08af9f3063a2ac29a")
    assert root.name == "worktree"
    assert root.parent.name == "3ce73656"          # 只取前 8 位
    assert root.parent.parent.name == "bt"          # 不再是 bugfix-batches/<32 位 hex>
    # Windows 目录上限 248（MAX_PATH 260 − 12）：旧路径正好顶格。
    assert len(str(root / "hitoolsdelivery_electron" / DEEP)) < 248


def test_root_override_must_be_absolute(monkeypatch, tmp_path):
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    assert bw._checkout_root(Path("D:/src"), None, "abcdef1234567890").parent.parent == tmp_path / "bt"
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", "relative/bt")
    fallback = bw._checkout_root(Path("D:/src"), None, "abcdef1234567890")
    assert fallback.is_absolute() and fallback.parent.parent.name == "bt"


def test_manifest_outside_source_keeps_batches_next_to_it(tmp_path):
    manifest = tmp_path / "out" / ".bugfix" / "batch-worktree.json"
    root = bw._checkout_root(tmp_path / "src", manifest, "abcdef1234567890")
    assert root == tmp_path / "out" / ".bugfix" / "batches" / "abcdef12" / "worktree"


def test_git_calls_do_not_mutate_repo_config(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source)
    before = git(source, "config", "--local", "--list")
    batch = bw.BatchWorktree.open(source, None, roots("."), create=True, resume=False, branch_name="bugfix/t")
    assert batch is not None
    assert git(source, "config", "--local", "--list") == before
    assert "core.longpaths" not in git(source, "config", "--local", "--list")


# --- 危险操作：只撤销本次造成的变化 ----------------------------------------------


def test_preexisting_branch_is_refused_and_never_deleted(tmp_path, monkeypatch):
    """别的仓里已有同名分支（残留或用户自己的）→ 报错，且分支与提交都还在。"""
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source / "a")
    init_repo(source / "b", "b.ts")

    batch = bw.BatchWorktree.open(source, None, roots("a", "b"), create=True, resume=False,
                                  branch_name="bugfix/t", targets=(Path("a"),))
    assert batch is not None
    branch = batch.branch

    # b 仓里已经有一个同名分支，并且带一个额外提交（模拟残留 / 用户分支）。
    git(source / "b", "branch", branch)
    git(source / "b", "checkout", branch)
    (source / "b" / "extra.ts").write_text("export const extra = 1;\n", encoding="utf-8")
    git(source / "b", "add", "--all")
    git(source / "b", "commit", "-m", "someone else's work")
    foreign_sha = git(source / "b", "rev-parse", "HEAD")
    git(source / "b", "checkout", "-")

    with pytest.raises(bw.BatchStateError) as err:
        bw.BatchWorktree.open(source, None, roots("a", "b"), create=True, resume=False,
                              branch_name="bugfix/t", targets=(Path("b"),), existing=batch)

    assert "already exists" in str(err.value)
    # 关键断言：别人的分支和提交都还在。
    assert branch_exists(source / "b", branch)
    assert git(source / "b", "rev-parse", f"refs/heads/{branch}") == foreign_sha
    # b 仓没有多出 worktree；a 仓的批次 worktree 仍然健康。
    assert len(worktrees(source / "b")) == 1
    assert batch.check_ready()


def test_failure_cleans_only_what_this_call_created(tmp_path, monkeypatch):
    """第二个仓 add 中途失败 → 第一个仓的 worktree/分支被撤销，源仓 HEAD 不变。"""
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source / "a")
    init_repo(source / "b", "b.ts")
    heads = {name: git(source / name, "rev-parse", "HEAD") for name in ("a", "b")}
    branches_before = {name: branches(source / name) for name in ("a", "b")}

    real_git = bw._git

    def flaky(path: Path, *args: str, check: bool = True, stdin: bytes | None = None) -> str:
        # 模拟 ``worktree add`` 已经建好分支、然后 checkout 失败（electron 的 Filename too long）。
        if args[:2] == ("worktree", "add") and Path(path).name == "b":
            real_git(path, "branch", args[args.index("-b") + 1], "HEAD", check=False)
            raise RuntimeError("fatal: cannot create directory at 'x': Filename too long")
        return real_git(path, *args, check=check, stdin=stdin)

    monkeypatch.setattr(bw, "_git", flaky)

    with pytest.raises(RuntimeError):
        bw.BatchWorktree.open(source, None, roots("a", "b"), create=True, resume=False, branch_name="bugfix/t")

    monkeypatch.undo()
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    for name in ("a", "b"):
        assert git(source / name, "rev-parse", "HEAD") == heads[name], name
        assert worktrees(source / name) == [f"worktree {source / name}".replace("\\", "/")] or len(
            worktrees(source / name)) == 1, f"{name} 留下了 worktree 注册"
        assert branches(source / name) == branches_before[name], f"{name} 留下了分支"
    # 目标目录与空的父目录都被清掉。
    assert not (tmp_path / "bt").exists() or not any((tmp_path / "bt").iterdir())


def test_existing_destination_is_refused_and_kept(tmp_path, monkeypatch):
    """目标目录已存在（可能是别的批次的 worktree）→ 报错且不删。"""
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source)
    before = branches(source)
    batch_id = "abcdef1234567890"
    monkeypatch.setattr(bw, "uuid4", lambda: SimpleNamespace(hex=batch_id))
    occupied = bw._checkout_root(source, None, batch_id)
    occupied.mkdir(parents=True, exist_ok=True)
    (occupied / "precious.txt").write_text("do not delete", encoding="utf-8")

    with pytest.raises(bw.BatchStateError) as err:
        bw.BatchWorktree.open(source, None, roots("."), create=True, resume=False, branch_name="bugfix/t")

    assert "not empty" in str(err.value)
    assert (occupied / "precious.txt").read_text(encoding="utf-8") == "do not delete"
    assert branches(source) == before
    assert len(worktrees(source)) == 1


def test_registered_worktree_at_destination_is_refused_and_kept(tmp_path, monkeypatch):
    """目标路径上已经有一个真实注册的 worktree（batchId 撞车）→ 报错且不删。"""
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source)
    batch_id = "abcdef1234567890"
    monkeypatch.setattr(bw, "uuid4", lambda: SimpleNamespace(hex=batch_id))
    destination = bw._checkout_root(source, None, batch_id)
    destination.parent.mkdir(parents=True, exist_ok=True)
    git(source, "worktree", "add", "--no-track", "-b", "someone/else", str(destination), "HEAD")
    (destination / "precious.txt").write_text("do not delete", encoding="utf-8")

    with pytest.raises(bw.BatchStateError):
        bw.BatchWorktree.open(source, None, roots("."), create=True, resume=False, branch_name="bugfix/t")

    assert (destination / "precious.txt").read_text(encoding="utf-8") == "do not delete"
    assert any(Path(line.split(" ", 1)[1]).resolve() == destination.resolve()
               for line in worktrees(source))
    assert branch_exists(source, "someone/else")


def test_new_repo_joining_a_batch_keeps_the_batch_branch(tmp_path, monkeypatch):
    """已有批次加新仓时不能重新分配分支名：heads() 用同一个分支名校验每个仓。"""
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source / "a")
    init_repo(source / "b", "b.ts")

    batch = bw.BatchWorktree.open(source, None, roots("a", "b"), create=True, resume=False,
                                  branch_name="bugfix/t", targets=(Path("a"),))
    assert batch is not None
    branch = batch.branch

    joined = bw.BatchWorktree.open(source, None, roots("a", "b"), create=True, resume=False,
                                   branch_name="bugfix/t", targets=(Path("b"),), existing=batch)
    assert joined is not None
    assert joined.branch == branch, "新仓不能拿到 -2 之类的另一个分支名"
    assert joined.check_ready()          # 两个仓都在同一个分支上
    assert set(joined.repos) == {Path("a"), Path("b")}


def test_branch_name_carries_the_short_batch_id(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source)
    batch = bw.BatchWorktree.open(source, None, roots("."), create=True, resume=False, branch_name="bugfix/t")
    assert batch is not None
    assert batch.branch.startswith("bugfix/t-")
    assert batch.branch.rsplit("-", 1)[1] == batch.root.parent.name     # 与目录名同源
    assert len(batch.branch.rsplit("-", 1)[1]) == 8


# --- 报告：worktree 占用与清理命令 ----------------------------------------------


def test_inventory_and_cleanup_commands_are_read_only(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source)
    batch = bw.BatchWorktree.open(source, None, roots("."), create=True, resume=False, branch_name="bugfix/t")
    assert batch is not None

    inventory = batch.inventory()
    assert inventory and inventory[0]["repo"] == "."
    listed = [Path(line.split(" ", 1)[1]) for line in inventory[0]["worktrees"] if line.startswith("worktree ")]
    # git 用正斜杠输出，batch.root 是反斜杠：按解析后的路径比。
    assert any(path.resolve() == batch.root.resolve() for path in listed)

    commands = batch.cleanup_commands()
    assert any("worktree remove --force" in command for command in commands)
    assert any("worktree prune" in command for command in commands)
    assert any(f"branch -D {batch.branch}" in command for command in commands)

    # 只读：执行 inventory / cleanup_commands 之后什么都没变。
    assert batch.check_ready()
    assert branch_exists(source, batch.branch)


# --- resume：新旧落点都要能接上 --------------------------------------------------


def test_manifest_records_the_root_and_resume_uses_it(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source)
    art = tmp_path / "art"
    batch = bw.BatchWorktree.open(source, art, roots("."), create=True, resume=False, branch_name="bugfix/t")
    assert batch is not None

    manifest = art / ".bugfix" / "batch-worktree.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["root"] == str(batch.root)

    resumed = bw.BatchWorktree.open(source, art, roots("."), create=False, resume=True)
    assert resumed is not None
    assert resumed.root == batch.root
    assert resumed.branch == batch.branch


def test_resume_root_prefers_recorded_then_new_then_legacy(tmp_path, monkeypatch):
    """升级前建的批次（长路径、无 root 字段）仍然能找到落点。"""
    # 旧路径落在共享 temp 里，必须隔离，否则并行/重跑会互相看到对方的目录。
    monkeypatch.setattr(bw, "gettempdir", lambda: str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    source.mkdir()
    batch_id = "abcdef1234567890"
    recorded = tmp_path / "recorded"
    computed = bw._checkout_root(source, None, batch_id)
    legacy = bw._legacy_checkout_root(source, None, batch_id)
    assert legacy.is_relative_to(tmp_path)

    # 三个都不存在 → 回退到第一个候选，交给 check_ready() 报真实错误。
    assert bw._resume_root(source, None, batch_id, str(recorded)) == recorded
    assert bw._resume_root(source, None, batch_id, None) == computed

    # 只有旧路径存在 → 用旧路径。
    legacy.mkdir(parents=True)
    assert bw._resume_root(source, None, batch_id, None) == legacy

    # 新路径也在了 → 新路径优先于旧路径。
    computed.mkdir(parents=True)
    assert bw._resume_root(source, None, batch_id, None) == computed

    # manifest 记下的 root 最优先。
    recorded.mkdir(parents=True)
    assert bw._resume_root(source, None, batch_id, str(recorded)) == recorded


def test_resume_rejects_a_relative_recorded_root(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    init_repo(source)
    art = tmp_path / "art"
    batch = bw.BatchWorktree.open(source, art, roots("."), create=True, resume=False, branch_name="bugfix/t")
    assert batch is not None
    manifest = art / ".bugfix" / "batch-worktree.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["root"] = "relative/path"
    manifest.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ValueError):
        bw.BatchWorktree.open(source, art, roots("."), create=False, resume=True)
