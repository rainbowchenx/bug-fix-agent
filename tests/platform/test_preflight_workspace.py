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


def test_package_forwards_fix_branch_only_on_initial_run(tmp_path, monkeypatch, graph_ns):
    from bugfix_platform.workflow import ThreeAgentWorkflowResult

    batch = tmp_path / "defect-batch.json"
    batch.write_text("{}", encoding="utf-8")
    params = {"work_dir": str(tmp_path), "defect_batch": str(batch), "fix_branch": "release/B"}
    captured = {}

    def capture(**kwargs):
        captured.update(kwargs)
        return ThreeAgentWorkflowResult(ok=True, stage="done")

    monkeypatch.setattr("bugfix_platform.workflow.run_three_agent_workflow", capture)
    graph_ns["_validate"](params)
    graph_ns["_execute"](params)
    assert captured["fix_branch"] == "release/B"
    with pytest.raises(ValueError, match="fix_branch"):
        graph_ns["_validate"]({"action": "resume", "artifact_dir": str(tmp_path), "fix_branch": "A"})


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


def test_submodule_checked_out_at_another_commit_blocks(tmp_path, graph_ns):
    """子模块内容干净但检出在另一个提交上：worktree 会按父仓 gitlink 检出，分析结论落不了地。"""
    source = _with_submodule(tmp_path)
    (source / "player" / "player.ts").write_text("export const x = 2;\n", encoding="utf-8")
    git(source / "player", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "commit", "-am", "drift")

    problems = graph_ns["_preflight_workspace"](
        {"action": "run", "work_dir": str(source), "apply_fix": True}
    )

    assert len(problems) == 1, problems
    assert "player" in problems[0]
    assert "不一致" in problems[0]


def _package_repo(tmp_path: Path, name: str = "client") -> Path:
    repo = tmp_path / name
    (repo / "web" / "src").mkdir(parents=True)
    (repo / "web" / "package.json").write_text(json.dumps({
        "name": "web", "scripts": {"type-check": "vue-tsc --noEmit"},
        "devDependencies": {"vue-tsc": "^2"},
    }), encoding="utf-8")
    (repo / "web" / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
    init_repo(repo, "README.md", "client\n")
    return repo


def test_missing_dependencies_block_before_any_model_call(tmp_path, monkeypatch, graph_ns):
    """依赖没装时，建图试跑和交付检查都会受阻；别等跑完模型才发现。"""
    repo = _package_repo(tmp_path)
    batch = tmp_path / "defect-batch.json"
    batch.write_text("{}", encoding="utf-8")

    def boom(**_kwargs):
        raise AssertionError("模型工作流不该被调用")

    monkeypatch.setattr("bugfix_platform.workflow.run_three_agent_workflow", boom)

    out = graph_ns["run_workflow"]({"input": json.dumps({
        "action": "run", "work_dir": str(repo), "defect_batch": str(batch), "apply_fix": True,
    })})

    assert out["ok"] is False
    assert "检查环境不完整" in out["summary"]
    assert "未调用任何模型" in out["summary"]
    assert "vue-tsc" in out["result"] and "安装依赖" in out["result"]


def test_installed_tool_passes(tmp_path, graph_ns):
    repo = _package_repo(tmp_path)
    binary = repo / "web" / "node_modules" / ".bin"
    binary.mkdir(parents=True)
    (binary / "vue-tsc.cmd").write_text("@echo off\n", encoding="utf-8")

    assert graph_ns["_preflight_dependencies"](
        {"action": "run", "work_dir": str(repo), "apply_fix": True}
    ) == []


def test_package_without_check_commands_is_not_a_problem(tmp_path, graph_ns):
    """只声明依赖、没有任何检查命令的包不算环境问题（nexas 用例就是这种仓）。"""
    repo = tmp_path / "plain"
    init_repo(repo, "src/app.ts", "export const app = 1;\n")
    (repo / "package.json").write_text(json.dumps({
        "name": "x", "dependencies": {"electron": "1"},
    }), encoding="utf-8")

    assert graph_ns["_preflight_dependencies"](
        {"action": "run", "work_dir": str(repo), "apply_fix": True}
    ) == []


def test_missing_dependencies_are_ignored_without_apply_fix(tmp_path, graph_ns):
    repo = _package_repo(tmp_path)

    assert graph_ns["_preflight_dependencies"]({"action": "run", "work_dir": str(repo)}) == []


def test_repo_without_manifest_is_not_a_dependency_problem(tmp_path, graph_ns):
    repo = tmp_path / "plain"
    init_repo(repo, "src/app.ts", "export const app = 1;\n")

    assert graph_ns["_preflight_dependencies"](
        {"action": "run", "work_dir": str(repo), "apply_fix": True}
    ) == []
