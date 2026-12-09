"""正式流程接线（任务 29 核心）：分级真的在跑，且 off 模式不改任何产出。"""

from __future__ import annotations

from pathlib import Path

from bugfix_contracts import CodeKnowledge, DefectBatch
from bugfix_contracts.code_knowledge import RepoRoot


def _repo(tmp_path: Path) -> Path:
    from tests.platform.test_batch_worktree import init_repo

    work = tmp_path / "repo"
    init_repo(work, "src/previewUrl.ts", "export function buildPreviewUrl() {}\n")
    (work / "src").mkdir(parents=True, exist_ok=True)
    (work / "src" / "previewUrl.ts").write_text(
        "export function buildPreviewUrl(id: string) {\n  return `/p/${id}`;\n}\n",
        encoding="utf-8",
    )
    return work


def _batch() -> DefectBatch:
    return DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 2, "strict": 2},
        "clusters": [], "tickets": [
            {"defectId": "D1", "title": "previewUrl 拼接错误", "pool": "strict",
             "expectQuality": "explicit", "observed": "预览打不开", "expected": "能打开",
             "steps": "打开预览页"},
            {"defectId": "D2", "title": "无关问题", "pool": "strict",
             "expectQuality": "explicit", "observed": "a", "expected": "b"},
        ],
    })


def _knowledge(work: Path) -> CodeKnowledge:
    return CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z", "partial": False,
        "repoRoots": [RepoRoot(path=".", kind="same-repo")],
        "defectCodeMatches": [
            {"defectId": "D1", "confidence": "medium", "candidates": [
                {"path": "src/previewUrl.ts", "repoPath": ".", "source": "grep"}]},
            {"defectId": "D2", "confidence": "low", "candidates": []},
        ],
    })


def test_off_mode_is_a_no_op(tmp_path, monkeypatch):
    from bugfix_platform.agents.cartographer.shared import build_shared_baseline
    from bugfix_platform.workflow.routing import plan_routes

    monkeypatch.delenv("BUGFIX_ROUTING_MODE", raising=False)
    work = _repo(tmp_path)
    batch = _batch()
    shared = build_shared_baseline(work_dir=work, defect_batch=batch, cartography_profile="device_web")
    plan = plan_routes(shared=shared, knowledge=_knowledge(work), defect_batch=batch)
    assert plan.mode == "off"
    assert plan.routes == {} and plan.needs_agent2 == {} and plan.probe_evidence == {}
    assert plan.as_progress() == {}, "off 模式不许往产物里塞任何字段"


def test_shadow_decides_but_still_investigates_everything(tmp_path, monkeypatch):
    from bugfix_platform.agents.cartographer.shared import build_shared_baseline
    from bugfix_platform.workflow.routing import plan_routes

    monkeypatch.delenv("BUGFIX_ROUTING_MODE", raising=False)
    work = _repo(tmp_path)
    batch = _batch()
    shared = build_shared_baseline(work_dir=work, defect_batch=batch, cartography_profile="device_web")
    plan = plan_routes(
        shared=shared, knowledge=_knowledge(work), defect_batch=batch, mode="shadow",
    )
    assert plan.mode == "shadow"
    assert set(plan.routes) == {"D1", "D2"}
    assert all(plan.needs_agent2.values()), "shadow 只记录，不许真的跳过模型"
    progress = plan.as_progress()
    assert progress["mode"] == "shadow"
    assert progress["distribution"] == {"L2": 2} or sum(progress["distribution"].values()) == 2
    assert progress["delegated"] == []


def test_adaptive_hands_off_l1_without_model(tmp_path, monkeypatch):
    """L1 不发模型：needs_agent2=False + 交接证据齐；L3 才要求 Agent-2。"""
    from bugfix_platform.agents.cartographer.shared import build_shared_baseline
    from bugfix_platform.workflow.routing import plan_routes

    monkeypatch.delenv("BUGFIX_ROUTING_MODE", raising=False)
    work = _repo(tmp_path)
    batch = _batch()
    from bugfix_contracts.code_knowledge import Architecture, ArchModule

    knowledge = _knowledge(work)
    knowledge = knowledge.model_copy(update={"architecture": Architecture(modules=[ArchModule(id="src", path="src")])})
    shared = build_shared_baseline(work_dir=work, defect_batch=batch, cartography_profile="device_web")
    plan = plan_routes(
        shared=shared, knowledge=knowledge, defect_batch=batch, mode="adaptive",
    )
    assert plan.mode == "adaptive"
    assert set(plan.routes) == {"D1", "D2"}
    # D1 有代码级证据、单仓、模块已知无共享、票面有复现步骤 → L1 直交。
    assert plan.routes["D1"] == "L1"
    assert plan.needs_agent2["D1"] is False
    assert plan.probe_evidence["evidence"]["D1"]["located"] is True
    # D2 没有候选 → L2/L3，必须进模型。
    assert plan.needs_agent2["D2"] is True


def test_graph_records_route_decision_on_matches(tmp_path):
    """接进图之后：code-knowledge 里带 routeDecision，进度段带分布。"""
    from bugfix_platform.workflow.graph import _plan_and_route, _record_routing

    work = _repo(tmp_path)
    batch = _batch()
    plan, kwargs = _plan_and_route(
        batch, {"work_dir": str(work), "cartography_profile": "device_web"}, "adaptive",
    )
    assert kwargs["shared_baseline"].work_dir == str(work)
    assert kwargs["routes"], "分级结论必须真的传给 Agent-2"
    assert kwargs["needs_agent2"]
    recorded = _record_routing(_knowledge(work), plan)
    levels = {m.defectId: (m.routeDecision.level if m.routeDecision else None)
              for m in recorded.defectCodeMatches}
    # 决策必须逐票落到匹配记录上，且与分级计划一致（等级本身由证据决定，不在此复算）。
    assert levels == {match.defectId: plan.routes[match.defectId]
                      for match in recorded.defectCodeMatches}
    assert plan.decisions["D2"].level == "L2", "没定位到入口的票不该走快速路径"
    assert recorded.investigationProgress["routing"]["mode"] == "adaptive"
    assert recorded.investigationProgress["routing"]["distribution"] == plan.distribution


def test_shadow_does_not_drive_execution_routes_or_match_decisions(tmp_path):
    """R04：shadow 只旁观——不注入执行 routes，不写匹配上的 routeDecision。"""
    from bugfix_platform.workflow.graph import _plan_and_route, _record_routing

    work = _repo(tmp_path)
    batch = _batch()
    plan, kwargs = _plan_and_route(
        batch, {"work_dir": str(work), "cartography_profile": "device_web"}, "shadow",
    )
    assert plan.mode == "shadow"
    assert plan.routes and all(plan.needs_agent2.values())
    assert "routes" not in kwargs
    assert "needs_agent2" not in kwargs
    assert "probe_evidence" not in kwargs
    recorded = _record_routing(_knowledge(work), plan)
    assert all(m.routeDecision is None for m in recorded.defectCodeMatches)
    routing = recorded.investigationProgress["routing"]
    assert routing["mode"] == "shadow"
    assert routing["delegated"] == []
    assert set(routing["decisions"]) == set(plan.routes)


def test_l1_with_needs_agent2_true_is_still_investigated(tmp_path, monkeypatch):
    """即使等级是 L1，needs_agent2=True（shadow）也必须发模型，不能无条件跳过。"""
    from bugfix_contracts import CodeKnowledge, DefectBatch
    from bugfix_platform.agents.cartographer import investigation as inv
    from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResult

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = tmp_path / "repo"
    work.mkdir()
    batch = DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 2, "strict": 2},
        "clusters": [], "tickets": [
            {"defectId": i, "title": f"t{i}", "pool": "strict", "expectQuality": "explicit"}
            for i in ("D1", "D2")
        ],
    })
    knowledge = CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z",
        "defectCodeMatches": [
            {"defectId": i, "candidates": [], "confidence": "low"} for i in ("D1", "D2")
        ],
    })
    calls: list[list[str]] = []

    def runner(request):
        calls.append([t.defectId for t in request.defect_batch.tickets])
        return CartographyResult(True, request.baseline.model_copy(update={
            "partial": False,
            "defectCodeMatches": [
                m.model_copy(update={"investigationStatus": "complete"})
                for m in request.baseline.defectCodeMatches
            ],
        }), "sdk")

    inv.investigate_groups(
        CartographyRequest(str(work), batch, knowledge),
        runner,
        grouping="fixed",
        route_by_id={"D1": "L1", "D2": "L2"},
        needs_agent2={"D1": True, "D2": True},
        probe_evidence={"mode": "shadow", "evidence": {
            "D1": {"scopes": ["filename"], "located": True},
        }},
    )
    assert calls == [["D1", "D2"]], "shadow 调查集合必须与 off 相同"
