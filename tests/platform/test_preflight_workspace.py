"""前置检查：脏工作区必须在第一个模型调用之前中止。

Agent-3 的交付闸门（``batch_worktree.py``）到交付阶段才检查工作区，脏工作区会把
整轮 Agent-2/Agent-3 的模型开销白花掉。这里锁住打包入口的前置检查行为：只在
``apply_fix`` 授权改码时拦，纯分析不该比闸门更严。
"""

import json
import runpy
from pathlib import Path

import pytest

from tests.platform.test_batch_worktree import git, init_repo

GRAPH = Path(__file__).resolve().parents[2] / "packaging" / "platform" / "graph.py"


@pytest.fixture(scope="module")
def graph_ns():
    return runpy.run_path(str(GRAPH))


def _dirty_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    init_repo(repo, "src/app.ts", "export const app = 1;\n")
    (repo / "src" / "app.ts").write_text("export const app = 2;\n", encoding="utf-8")
    return repo


def _with_submodule(tmp_path: Path) -> Path:
    remote = tmp_path / "remote"
    init_repo(remote, "player.ts", "export const x = 1;\n")
    source = tmp_path / "source"
    init_repo(source, "src/app.ts", "export const app = 1;\n")
    git(source, "-c", "protocol.file.allow=always", "submodule", "add", str(remote), "player")
    git(source, "commit", "-am", "Add player submodule")
    return source


def test_dirty_tracked_file_aborts_before_any_model_call(tmp_path, monkeypatch, graph_ns):
    repo = _dirty_repo(tmp_path)
    batch = tmp_path / "defect-batch.json"
    batch.write_text("{}", encoding="utf-8")

    def boom(**_kwargs):
        raise AssertionError("模型工作流不该被调用")

    monkeypatch.setattr("bugfix_platform.workflow.run_three_agent_workflow", boom)

    out = graph_ns["run_workflow"]({"input": json.dumps({
        "action": "run", "work_dir": str(repo), "defect_batch": str(batch), "apply_fix": True,
    })})

    assert out["ok"] is False
    assert "工作区不干净" in out["summary"]
    assert "未调用任何模型" in out["summary"]
    assert "src/app.ts" in out["result"]


def test_analysis_only_run_is_not_blocked(tmp_path, monkeypatch, graph_ns):
    """不授权改码就不开 worktree，脏工作区挡不住任何东西，前置检查也不该拦。"""
    repo = _dirty_repo(tmp_path)
    batch = tmp_path / "defect-batch.json"
    batch.write_text("{}", encoding="utf-8")

    def reached(**_kwargs):
        raise RuntimeError("reached-workflow")

    monkeypatch.setattr("bugfix_platform.workflow.run_three_agent_workflow", reached)

    out = graph_ns["run_workflow"]({"input": json.dumps({
        "action": "run", "work_dir": str(repo), "defect_batch": str(batch),
    })})

    assert out["ok"] is False
    assert "工作区不干净" not in out["summary"]
    assert "reached-workflow" in out["summary"]


@pytest.mark.parametrize("apply_fix", [None, False])
def test_dirty_workspace_is_ignored_without_apply_fix(tmp_path, graph_ns, apply_fix):
    repo = _dirty_repo(tmp_path)
    params = {"action": "run", "work_dir": str(repo)}
    if apply_fix is not None:
        params["apply_fix"] = apply_fix
    assert graph_ns["_preflight_workspace"](params) == []


def test_clean_repo_passes(tmp_path, graph_ns):
    repo = tmp_path / "repo"
    init_repo(repo, "src/app.ts", "export const app = 1;\n")
    assert graph_ns["_preflight_workspace"](
        {"action": "run", "work_dir": str(repo), "apply_fix": True}
    ) == []


def test_untracked_artifacts_do_not_block(tmp_path, graph_ns):
    """``.bugfix-runs/``、``defect-batch.json`` 是正常运行产物，不能自己拦自己。"""
    repo = tmp_path / "repo"
    init_repo(repo, "src/app.ts", "export const app = 1;\n")
    (repo / "defect-batch.json").write_text("{}", encoding="utf-8")
    (repo / "review.json").write_text("{}", encoding="utf-8")
    runs = repo / ".bugfix-runs" / "20260101T000000Z-abcd"
    runs.mkdir(parents=True)
    (runs / "analysis-report.json").write_text("{}", encoding="utf-8")

    assert graph_ns["_preflight_workspace"](
        {"action": "run", "work_dir": str(repo), "apply_fix": True}
    ) == []


def test_dirty_submodule_blocks_even_when_parent_is_clean(tmp_path, graph_ns):
    source = _with_submodule(tmp_path)
    (source / "player" / "player.ts").write_text("export const x = 2;\n", encoding="utf-8")

    problems = graph_ns["_preflight_workspace"](
        {"action": "run", "work_dir": str(source), "apply_fix": True}
    )

    assert len(problems) == 1, problems
    assert "player" in problems[0]
    assert "player.ts" in problems[0]


def test_uninitialized_submodule_blocks(tmp_path, graph_ns):
    source = _with_submodule(tmp_path)
    git(source, "submodule", "deinit", "--force", "player")

    problems = graph_ns["_preflight_workspace"](
        {"action": "run", "work_dir": str(source), "apply_fix": True}
    )

    assert any("子模块未初始化" in p and "player" in p for p in problems), problems


def test_child_repo_dirty_blocks_when_work_dir_is_not_a_repo(tmp_path, graph_ns):
    work = tmp_path / "shell"
    repo = work / "service"
    init_repo(repo, "src/app.ts", "export const app = 1;\n")
    (repo / "src" / "app.ts").write_text("export const app = 2;\n", encoding="utf-8")

    problems = graph_ns["_preflight_workspace"](
        {"action": "run", "work_dir": str(work), "apply_fix": True}
    )

    assert any("service" in p and "src/app.ts" in p for p in problems), problems


def test_non_git_work_dir_is_not_blocked(tmp_path, graph_ns):
    """没有 git 仓时 Agent-2 自己会报，前置检查不该换一种失败方式。"""
    work = tmp_path / "shell"
    work.mkdir()
    (work / "file.txt").write_text("x", encoding="utf-8")
    assert graph_ns["_preflight_workspace"](
        {"action": "run", "work_dir": str(work), "apply_fix": True}
    ) == []


def test_missing_work_dir_is_not_blocked(tmp_path, graph_ns):
    assert graph_ns["_preflight_workspace"](
        {"action": "run", "work_dir": str(tmp_path / "nope"), "apply_fix": True}
    ) == []


def test_resume_falls_back_to_report_work_dir(tmp_path, graph_ns):
    repo = _dirty_repo(tmp_path)
    root = tmp_path / "run"
    (root / "defects").mkdir(parents=True)
    (root / "analysis-report.json").write_text(
        json.dumps({"workDir": str(repo)}), encoding="utf-8"
    )

    problems = graph_ns["_preflight_workspace"](
        {"action": "resume", "artifact_dir": str(root), "apply_fix": True}
    )

    assert any("src/app.ts" in p for p in problems), problems


def test_resume_without_apply_fix_is_not_blocked(tmp_path, graph_ns):
    repo = _dirty_repo(tmp_path)
    root = tmp_path / "run"
    (root / "defects").mkdir(parents=True)
    (root / "analysis-report.json").write_text(
        json.dumps({"workDir": str(repo)}), encoding="utf-8"
    )

    assert graph_ns["_preflight_workspace"](
        {"action": "resume", "artifact_dir": str(root)}
    ) == []


def test_resume_without_report_is_not_blocked(tmp_path, graph_ns):
    root = tmp_path / "run"
    root.mkdir()
    assert graph_ns["_preflight_workspace"](
        {"action": "resume", "artifact_dir": str(root), "apply_fix": True}
    ) == []
