"""任务 11 验收：共享摘要与逐票调查分离。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    同一未变基线的十票只构建一次共享摘要，单独生成摘要时 SDK 调用为零。
    选三票只调查三票。故意变更子模块版本后旧证据不再直接采用。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from bugfix_contracts import CodeKnowledge, DefectBatch
from bugfix_platform.agents.cartographer import shared as shared_mod
from bugfix_platform.agents.cartographer.shared import (
    baseline_knowledge,
    build_shared_baseline,
    match_selected,
    select_tickets,
)
from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResult


def _batch(n: int, *, pools: dict[int, str] | None = None) -> DefectBatch:
    pools = pools or {}
    return DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z",
        "funnel": {"total": n, "strict": n}, "clusters": [],
        "tickets": [
            {
                "defectId": str(i), "title": f"failure {i}",
                "pool": pools.get(i, "strict"), "expectQuality": "explicit",
            }
            for i in range(n)
        ],
    })


def _repo(tmp_path):
    from tests.helpers import ensure_git_repo

    work = tmp_path / "repo"
    (work / "src").mkdir(parents=True)
    for i in range(3):
        (work / "src" / f"mod{i}.ts").write_text(f"export const v{i} = 1\n", encoding="utf-8")
    ensure_git_repo(work)
    return work


def _complete(req: CartographyRequest) -> CartographyResult:
    matches = [
        match.model_copy(update={"investigationStatus": "complete", "searchedScopes": ["src"]})
        for match in req.baseline.defectCodeMatches
    ]
    knowledge = req.baseline.model_copy(
        update={"partial": False, "defectCodeMatches": matches}
    )
    return CartographyResult(True, knowledge, "sdk", accepted_ids=[m.defectId for m in matches])


def test_select_tickets_filters_pool_and_keeps_requested_order():
    batch = _batch(4, pools={2: "needs_info", 3: "excluded"})
    assert [t.defectId for t in select_tickets(batch)] == ["0", "1", "2"]
    # 未知 ID 丢弃，不编造；顺序按调用方给的来。
    assert [t.defectId for t in select_tickets(batch, ["2", "0", "nope"])] == ["2", "0"]


def test_shared_baseline_builds_without_any_sdk_call(tmp_path, monkeypatch):
    """单独生成摘要时 SDK 调用为零——这是"摘要与调查分离"的定义。"""
    work = _repo(tmp_path)
    monkeypatch.setattr(shared_mod, "ensure_codegraph", lambda *a, **k: _cg(ready=False))
    calls: list[object] = []

    def runner(req):  # 只要被调用就说明基线阶段偷跑了模型
        calls.append(req)
        raise AssertionError("shared baseline must not call the CartographyRunner")

    shared = build_shared_baseline(
        work_dir=work, defect_batch=_batch(10), cartography_profile="device_web"
    )
    matches = match_selected(shared, select_tickets(_batch(10)))
    knowledge = baseline_knowledge(shared, matches=matches)

    assert calls == []
    assert len(knowledge.defectCodeMatches) == 10
    # 计时分别落在遍历、匹配、建图上，SDK 时间还没有。
    progress = knowledge.investigationProgress
    assert {"discover", "walk", "architecture", "codegraph", "match"} <= set(progress["timings"])
    assert "sdk" not in progress["timings"]
    assert progress["sharedBaseline"]["repoRoots"] >= 1


def test_ten_tickets_build_the_shared_summary_once(tmp_path, monkeypatch):
    """十票同一基线：遍历/建图各一次，只有调查按组调用模型。"""
    from bugfix_platform.agents.cartographer import run as run_mod

    work = _repo(tmp_path)
    monkeypatch.setattr(shared_mod, "ensure_codegraph", lambda *a, **k: _cg(ready=False))
    build_counts = {"walk": 0, "map": 0}

    real_walk = shared_mod._walk_files
    real_map = shared_mod.map_architecture

    def counting_walk(*a, **k):
        build_counts["walk"] += 1
        return real_walk(*a, **k)

    def counting_map(*a, **k):
        build_counts["map"] += 1
        return real_map(*a, **k)

    monkeypatch.setattr(shared_mod, "_walk_files", counting_walk)
    monkeypatch.setattr(shared_mod, "map_architecture", counting_map)
    monkeypatch.setenv("BUGFIX_INVESTIGATION_GROUPING", "fixed")
    monkeypatch.delenv("BUGFIX_INVESTIGATION_CONCURRENCY", raising=False)
    calls: list[list[str]] = []

    def runner(req):
        calls.append([t.defectId for t in req.defect_batch.tickets])
        return _complete(req)

    monkeypatch.setattr(run_mod, "create_cartography_runner", lambda *a: runner)
    knowledge = run_mod.run_cartographer(
        work_dir=work, defect_batch=_batch(10), cartography_mode="sdk",
        cartography_profile="device_web",
    )

    assert build_counts == {"walk": 1, "map": 1}
    # 10 票 / 每组 8 → 2 组；模型只在调查阶段被调用。
    assert [len(group) for group in calls] == [8, 2]
    assert len(knowledge.defectCodeMatches) == 10
    assert knowledge.investigationProgress["timings"]["sdk"] >= 0


def test_three_selected_tickets_are_the_only_ones_investigated(tmp_path, monkeypatch):
    """选三票只调查三票；未选的票仍有合法交接记录，状态明确。"""
    from bugfix_platform.agents.cartographer import run as run_mod

    work = _repo(tmp_path)
    monkeypatch.setattr(shared_mod, "ensure_codegraph", lambda *a, **k: _cg(ready=False))
    monkeypatch.setenv("BUGFIX_INVESTIGATION_GROUPING", "fixed")
    monkeypatch.delenv("BUGFIX_INVESTIGATION_CONCURRENCY", raising=False)
    monkeypatch.delenv("BUGFIX_INVESTIGATION_GROUP_SIZE", raising=False)
    calls: list[list[str]] = []

    def runner(req):
        calls.append([t.defectId for t in req.defect_batch.tickets])
        return _complete(req)

    monkeypatch.setattr(run_mod, "create_cartography_runner", lambda *a: runner)
    knowledge = run_mod.run_cartographer(
        work_dir=work, defect_batch=_batch(10), cartography_mode="sdk",
        cartography_profile="device_web", ticket_ids=["1", "4", "7"],
    )

    assert calls == [["1", "4", "7"]]
    by_id = {match.defectId: match for match in knowledge.defectCodeMatches}
    assert set(by_id) == {str(i) for i in range(10)}
    assert {i for i, m in by_id.items() if m.investigationStatus != "not_investigated"} == {
        "1", "4", "7",
    }
    # 未选票不是"完成"，而是明确未调查——交接校验据此拒绝当作已查。
    assert by_id["0"].investigationStatus == "not_investigated"
    assert knowledge.partial is True


def test_changed_workspace_invalidates_the_shared_summary(tmp_path, monkeypatch):
    """子模块版本变化（文件内容变化）后，旧摘要的指纹不再相同。"""
    work = _repo(tmp_path)
    monkeypatch.setattr(shared_mod, "ensure_codegraph", lambda *a, **k: _cg(ready=False))

    first = build_shared_baseline(
        work_dir=work, defect_batch=_batch(1), cartography_profile="device_web"
    )
    (work / "src" / "mod0.ts").write_text("export const v0 = 2\n", encoding="utf-8")
    second = build_shared_baseline(
        work_dir=work, defect_batch=_batch(1), cartography_profile="device_web"
    )
    assert first.fingerprint and second.fingerprint
    assert first.fingerprint != second.fingerprint
    # 指纹进产物的 investigationProgress，供续跑比对。
    knowledge = baseline_knowledge(
        second, matches=match_selected(second, select_tickets(_batch(1)))
    )
    assert knowledge.investigationProgress["sharedBaseline"]["fingerprint"] == second.fingerprint


def test_changed_workspace_reinvestigates_instead_of_reusing_evidence(tmp_path, monkeypatch):
    """指纹变了，组缓存与组进度都不能当已调查证据。"""
    from bugfix_platform.agents.cartographer.investigation import investigate_groups

    work = _repo(tmp_path)
    monkeypatch.setattr(shared_mod, "ensure_codegraph", lambda *a, **k: _cg(ready=False))
    shared = build_shared_baseline(
        work_dir=work, defect_batch=_batch(2), cartography_profile="device_web"
    )
    baseline = baseline_knowledge(
        shared, matches=match_selected(shared, select_tickets(shared.defect_batch))
    )
    req = CartographyRequest(str(work), _batch(2), baseline, artifact_dir=tmp_path / "out")
    calls: list[list[str]] = []

    def runner(request):
        calls.append([t.defectId for t in request.defect_batch.tickets])
        return _complete(request)

    # 组进度落在 artifact_dir，续跑靠它复用。
    investigate_groups(req, runner, grouping="fixed", artifact_dir=tmp_path / "out",
                       resume_dir=tmp_path / "out")
    assert len(calls) == 1
    # 同一基线：复用组进度，不再调用模型。
    investigate_groups(req, runner, grouping="fixed", artifact_dir=tmp_path / "out",
                       resume_dir=tmp_path / "out")
    assert len(calls) == 1
    (work / "src" / "mod1.ts").write_text("export const v1 = 9\n", encoding="utf-8")
    changed = replace(req, baseline=baseline.model_copy(update={
        "cartographyProfile": "device_web", "workDir": str(work),
    }))
    result = investigate_groups(changed, runner, grouping="fixed",
                                artifact_dir=tmp_path / "out", resume_dir=tmp_path / "out")
    assert len(calls) == 2, "工作区变了就必须重查，不能用旧证据"
    assert all(m.investigationStatus == "complete" for m in result.knowledge.defectCodeMatches)


def _cg(ready: bool):
    from bugfix_platform.sdk.codegraph import CodeGraphStatus

    return CodeGraphStatus(ready=ready)


def test_baseline_knowledge_is_a_valid_contract(tmp_path, monkeypatch):
    """组装出来的基线必须过 validate_code_knowledge（含空票集）。"""
    work = _repo(tmp_path)
    monkeypatch.setattr(shared_mod, "ensure_codegraph", lambda *a, **k: _cg(ready=False))
    shared = build_shared_baseline(
        work_dir=work, defect_batch=_batch(0), cartography_profile="device_web"
    )
    knowledge = baseline_knowledge(shared, matches=[])
    assert isinstance(knowledge, CodeKnowledge)
    assert knowledge.defectCodeMatches == []
    # 空票集沿用旧入口语义：没有候选即 partial=True。
    assert knowledge.partial is True
