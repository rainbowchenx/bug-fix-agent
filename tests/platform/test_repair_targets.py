"""任务 12 下半：修复目标的仓根/仓内路径成对传递。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    仓根相对路径与仓内路径成对传递，旧裸路径仅兼容唯一归属。
    保留子模块挂载检查和多仓交付限制。
    覆盖两仓同名文件、反斜线、嵌套子模块和未挂载目标。
    歧义时零编辑，指定归属后只改预期仓。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bugfix_contracts.code_knowledge import DefectCodeMatch, MatchCandidate, RepoRoot
from bugfix_platform.agents.analyst.attempt import RepairTarget, _repair_targets


def _roots(*paths: str) -> list[RepoRoot]:
    return [RepoRoot(path=p) for p in paths]


def _entry(*, candidates=(), targets=()) -> dict:
    return {
        "localization": {"candidates": [dict(item) for item in candidates]},
        "proposedFix": {"targetFiles": list(targets)},
    }


def test_explicit_repo_path_keeps_pair_and_land_in_that_repo(tmp_path):
    entry = _entry(
        candidates=[{"repoPath": "second", "path": "route.ts"},
                    {"repoPath": "first", "path": "route.ts"}],
        targets=[{"repoPath": "second", "path": "route.ts"}],
    )
    targets = _repair_targets(entry, tmp_path, tmp_path, _roots("first", "second"))
    assert targets == (RepairTarget("second", "route.ts"),)
    assert targets[0].rel.as_posix() == "second/route.ts"
    # 归属明确落在第二个仓，不会连带改第一个仓的同名文件。
    assert targets[0].as_dict() == {"repoPath": "second", "path": "route.ts"}


def test_same_file_name_in_two_repos_is_ambiguous_and_blocks_editing(tmp_path):
    entry = _entry(
        candidates=[{"repoPath": "first", "path": "route.ts"},
                    {"repoPath": "second", "path": "route.ts"}],
        targets=["route.ts"],
    )
    with pytest.raises(ValueError) as err:
        _repair_targets(entry, tmp_path, tmp_path, _roots("first", "second"))
    assert "ambiguous" in str(err.value).lower()


def test_candidate_ownership_resolves_bare_path_of_single_repo(tmp_path):
    entry = _entry(candidates=[{"repoPath": "second", "path": "src/util.ts"}],
                   targets=["src/util.ts"])
    assert _repair_targets(entry, tmp_path, tmp_path, _roots("first", "second")) == (
        RepairTarget("second", "src/util.ts"),
    )


def test_workdir_relative_bare_path_is_not_prefixed_twice(tmp_path):
    """``second/route.ts`` 是 workDir 相对路径，不能变成 second/second/route.ts。"""
    targets = _repair_targets(
        _entry(targets=["second/route.ts", "first/route.ts"]),
        tmp_path, tmp_path, _roots("first", "second"),
    )
    assert [t.rel.as_posix() for t in targets] == ["second/route.ts", "first/route.ts"]
    assert [t.repo for t in targets] == ["second", "first"]
    assert [t.path for t in targets] == ["route.ts", "route.ts"]


def test_nested_submodule_ownership_wins_over_parent(tmp_path):
    roots = _roots(".", "sub/app", "sub/app/inner")
    entry = _entry(targets=[{"repoPath": "sub/app/inner", "path": "src/deep.ts"}])
    targets = _repair_targets(entry, tmp_path, tmp_path, roots)
    assert targets[0].repo == "sub/app/inner"
    assert targets[0].rel.as_posix() == "sub/app/inner/src/deep.ts"
    # 裸路径按最长前缀归到最内层子模块。
    bare = _repair_targets(_entry(targets=["sub/app/inner/src/deep.ts"]),
                           tmp_path, tmp_path, roots)
    assert bare[0].repo == "sub/app/inner"


def test_backslashes_are_normalized(tmp_path):
    entry = _entry(targets=[{"repoPath": "second", "path": "src\\view\\x.vue"}])
    targets = _repair_targets(entry, tmp_path, tmp_path, _roots("first", "second"))
    assert targets[0].rel.as_posix() == "second/src/view/x.vue"


@pytest.mark.parametrize("item", [
    {"repoPath": "second", "path": "../escape.ts"},
    {"repoPath": "..", "path": "escape.ts"},
    {"repoPath": "second", "path": "/etc/passwd"},
])
def test_escapes_are_rejected(tmp_path, item):
    entry = _entry(targets=[item])
    with pytest.raises(ValueError):
        _repair_targets(entry, tmp_path, tmp_path, _roots("first", "second"))


def test_no_proposal_falls_back_to_unique_candidates(tmp_path):
    entry = _entry(candidates=[
        {"repoPath": "first", "path": "a.ts"},
        {"repoPath": "second", "path": "b.ts"},
        {"repoPath": "second", "path": "b.ts"},
    ])
    targets = _repair_targets(entry, tmp_path, tmp_path, _roots("first", "second"))
    assert [(t.repo, t.path) for t in targets] == [("first", "a.ts"), ("second", "b.ts")]


def test_unmounted_repo_is_left_to_the_batch_mount_check(tmp_path):
    """归属解析不假装挂载：仓不在工作区时 rel 照常给出，由 batch 报"先初始化子模块"。"""
    entry = _entry(targets=[{"repoPath": "sub/app", "path": "src/x.ts"}])
    targets = _repair_targets(entry, tmp_path, tmp_path, _roots("."))
    # 归属照实记录；仓到底有没有初始化由 BatchWorktree 报"先初始化子模块"。
    assert targets[0].rel.as_posix() == "sub/app/src/x.ts"
    assert targets[0].repo == "sub/app"


def test_repair_target_rel_is_idempotent_for_workdir_repo(tmp_path):
    assert RepairTarget(".", "src/x.ts").rel == Path("src/x.ts")
    assert RepairTarget("", "src/x.ts").rel == Path("src/x.ts")
    assert RepairTarget(".", "src/x.ts").as_dict() == {"repoPath": ".", "path": "src/x.ts"}


def test_ambiguous_target_blocks_editing_end_to_end(tmp_path, monkeypatch):
    """两仓同名文件 + 裸路径 → 拒绝编辑，两个仓都不动一个字节。"""
    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import git, init_repo
    from tests.platform.test_repair_entry import _batch, _knowledge

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    body = "export const route = '/a';\n"
    source = tmp_path / "source"
    init_repo(source / "first", "route.ts", body)
    init_repo(source / "second", "route.ts", body)
    heads = {repo: git(source / repo, "rev-parse", "HEAD") for repo in ("first", "second")}

    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed,
            "outcome": "plan_only",
            "rootCause": {"summary": "route points at the wrong page"},
            # 裸文件名，两个仓都有：归属不明。
            "proposedFix": {"summary": "fix route", "targetFiles": ["route.ts"]},
            "localization": {"candidates": [
                {"repoPath": "first", "path": "route.ts", "snippet": body.strip()},
                {"repoPath": "second", "path": "route.ts", "snippet": body.strip()},
            ]},
        })

    def explode(req):
        raise AssertionError("ambiguous target must never reach the fixer")

    knowledge = _knowledge(source).model_copy(update={
        "cartographyProfile": "device_web",
        "repoRoots": [RepoRoot(path="first"), RepoRoot(path="second")],
        "defectCodeMatches": [
            DefectCodeMatch(defectId="D1", confidence="low", candidates=[
                MatchCandidate(repoPath="first", path="route.ts", why="token", source="heuristic"),
                MatchCandidate(repoPath="second", path="route.ts", why="token", source="heuristic"),
            ]),
        ],
    })
    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=knowledge,
        analyze_fn=analyze, fix_fn=explode, apply_fix=True, artifact_dir=tmp_path / "art",
    )
    ticket = report.tickets[0]
    print("OUTCOME", ticket.outcome, "ERR", ticket.deliveryError, "SHAS", ticket.repairShas)
    assert "ambiguous" in (ticket.deliveryError or "").lower()
    assert ticket.repairShas is None
    assert {repo: git(source / repo, "rev-parse", "HEAD") for repo in heads} == heads
    assert all((source / repo / "route.ts").read_text(encoding="utf-8") == body for repo in heads)
