"""F·29 验收：三个中断点 × 两种 checkpointer 配置，重启后不重复写、不丢票。

三个点：调查后（agent2 完成、agent3 未跑）／写后提交前（快照落盘但汇总没发布）／
提交后发布前（attempt 与 latest 已写，报告还是旧的）。
两种配置：无 checkpointer、InMemorySaver。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _batch_file(tmp_path: Path) -> Path:
    path = tmp_path / "batch.json"
    path.write_text(json.dumps({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "beta",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 1, "strict": 1},
        "clusters": [],
        "tickets": [{"defectId": "D1", "title": "预览打不开", "pool": "strict",
                     "expectQuality": "explicit", "observed": "空白", "expected": "能打开"}],
    }, ensure_ascii=False), encoding="utf-8")
    return path


def _repo(tmp_path: Path) -> Path:
    from tests.platform.test_batch_worktree import init_repo

    return init_repo(tmp_path / "repo", "src/a.ts", "export const a = 1;\n")


def _known(source: Path):
    from bugfix_contracts import validate_code_knowledge

    return validate_code_knowledge({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(source),
        "generatedAt": "2026-01-01T00:00:00Z", "partial": False,
        "defectCodeMatches": [{"defectId": "D1", "confidence": "medium",
                               "candidates": [{"repoPath": ".", "path": "src/a.ts", "source": "grep"}]}],
    })


def _analysis(source: Path):
    from bugfix_contracts import validate_analysis_report

    return validate_analysis_report({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(source),
        "generatedAt": "2026-01-01T00:00:00Z", "openMr": False, "applyFix": False,
        "integrateMode": "none", "summary": {"total": 1, "byOutcome": {"plan_only": 1}},
        "tickets": [{
            "defectId": "D1", "attemptId": "a1", "outcome": "plan_only",
            "ticket": {"title": "预览打不开", "observed": "空白", "expected": "能打开"},
            "rootCause": {"summary": "x"}, "proposedFix": {"summary": "y", "targetFiles": ["src/a.ts"]},
            "actionability": {"allowed": False, "reasons": ["plan only"]},
        }],
    })


def _run(source: Path, batch: Path, out: Path, *, checkpointer=None, thread_id=None,
         agent2_fail=False, agent3=None):
    from bugfix_platform.workflow.run import run_three_agent_workflow

    def fake_agent2(**kwargs):
        if agent2_fail:
            raise RuntimeError("interrupted after investigation")
        return _known(source)

    def fake_agent3(**kwargs):
        return _analysis(source)

    return run_three_agent_workflow(
        work_dir=source, defect_batch=str(batch), artifact_dir=out,
        cartography_mode="heuristic", analyze_mode="heuristic",
        agent2=fake_agent2, agent3=agent3 or fake_agent3,
        checkpointer=checkpointer, thread_id=thread_id,
    )


@pytest.mark.parametrize("config", ["no-checkpointer", "in-memory"])
def test_interrupt_after_investigation_restarts_without_losing_tickets(tmp_path, config):
    """调查后中断：知识已落盘，重启后仍能出报告，票没丢。"""
    source, batch, out = _repo(tmp_path), _batch_file(tmp_path), tmp_path / "out"
    checkpointer = thread_id = None
    if config == "in-memory":
        from langgraph.checkpoint.memory import InMemorySaver

        checkpointer, thread_id = InMemorySaver(), "t-1"

    first = _run(source, batch, out, checkpointer=checkpointer, thread_id=thread_id, agent2_fail=True)
    assert not first.ok, "第一次必须失败（模拟中断）"
    assert (out / "defect-batch.json").is_file()

    second = _run(source, batch, out, checkpointer=checkpointer, thread_id=thread_id)
    assert second.ok, second.error
    assert second.artifacts.analysis_report is not None
    assert [t.defectId for t in second.artifacts.analysis_report.tickets] == ["D1"]


@pytest.mark.parametrize("config", ["no-checkpointer", "in-memory"])
def test_interrupt_before_publish_is_reconciled_then_resumed(tmp_path, config):
    """写后提交前中断：快照/attempt 在、latest 缺失，对账不阻断，续跑能补齐。"""
    from bugfix_platform.agents.analyst.attempt_store import save_attempt
    from bugfix_platform.agents.analyst.analysis_store import (
        build_snapshot_from_entry, save_analysis_snapshot,
    )
    from bugfix_contracts.repair import (
        REPAIR_SCHEMA_VERSION, AttemptRecord, InputRevision, WorkspaceSnapshot,
    )
    from bugfix_platform.workflow.reconcile import reconcile

    source, out = _repo(tmp_path), tmp_path / "out"
    attempt = AttemptRecord(schemaVersion=REPAIR_SCHEMA_VERSION, defectId="D1",
                            attemptId="a1", execution="completed")
    save_attempt(out, attempt)
    snapshot = build_snapshot_from_entry(
        {"defectId": "D1", "attemptId": "a1", "outcome": "plan_only",
         "ticket": {"title": "t", "observed": "a", "expected": "b"},
         "rootCause": {"summary": "x"}, "proposedFix": {"summary": "y", "targetFiles": ["src/a.ts"]}},
        revision=InputRevision(revisionId="D1:v0", defectId="D1", expected="b"),
        workspace=WorkspaceSnapshot(repoId=str(source)),
    )
    save_analysis_snapshot(out, attempt, snapshot)
    (out / "defects" / "D1" / "latest.json").unlink(missing_ok=True)

    check = reconcile(out)
    assert check.ok, "只缺 latest 指针不该阻断续跑"

    result = _run(source, _batch_file(tmp_path), out,
                  checkpointer=None if config == "no-checkpointer" else __import__(
                      "langgraph.checkpoint.memory", fromlist=["InMemorySaver"]).InMemorySaver(),
                  thread_id=None if config == "no-checkpointer" else "t-2")
    assert result.ok
    assert (out / "analysis-report.json").is_file()


def test_inconsistent_state_refuses_to_write_again(tmp_path):
    """"已执行但状态不明"：续跑必须拒绝，而不是再写一遍。"""
    import pytest as _pytest

    from bugfix_platform.workflow.resume import ResumeRequestError, resume_defects

    out = tmp_path / "out"
    attempt = out / "defects" / "D1" / "attempts" / "a1"
    attempt.mkdir(parents=True)
    attempt.joinpath("attempt.json").write_text(
        json.dumps({"attemptId": "a1", "resolution": "analysis_only",
                    "analysisRef": {"attemptId": "a1"}}), encoding="utf-8")
    attempt.parent.parent.joinpath("latest.json").write_text(
        json.dumps({"attemptId": "a1"}), encoding="utf-8")
    with _pytest.raises(ResumeRequestError) as err:
        resume_defects(out, ["D1"], analyze_mode="heuristic", execute=False)
    assert "refusing to write again" in str(err.value)


def test_shadow_mode_records_but_does_not_skip_investigation(tmp_path):
    """旁观模式：记录拟选动作，但不真的跳过调查（结果与 off 一致）。"""
    from bugfix_platform.agents.cartographer.shared import build_shared_baseline
    from bugfix_platform.workflow.routing import plan_routes
    from tests.platform.test_batch_worktree import init_repo

    source = tmp_path / "repo"
    init_repo(source, "src/previewUrl.ts", "export const build = () => 1;\n")
    from tests.platform.test_repair_entry import _batch

    batch = _batch()
    shared = build_shared_baseline(work_dir=source, defect_batch=batch,
                                   cartography_profile="device_web")
    from bugfix_contracts import CodeKnowledge

    knowledge = CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(source),
        "generatedAt": "2026-01-01T00:00:00Z", "partial": False,
        "defectCodeMatches": [{"defectId": "D1", "confidence": "medium",
                               "candidates": [{"repoPath": ".", "path": "src/previewUrl.ts",
                                               "source": "grep"}]}],
    })
    shadow = plan_routes(shared=shared, knowledge=knowledge,
                         defect_batch=batch, mode="shadow")
    assert all(shadow.needs_agent2.values()), "旁观不改变执行"
    assert shadow.as_progress()["delegated"] == []
    assert shadow.decisions, "但必须记下拟选动作"
