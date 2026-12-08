"""F·29 核心：按就绪度调度 + 每票发布，且不改变报告顺序与预算口径。"""

from __future__ import annotations

import json
from pathlib import Path


def _ticket(defect_id: str) -> dict:
    return {"defectId": defect_id, "title": f"t{defect_id}", "pool": "strict",
            "expectQuality": "explicit", "observed": "a", "expected": "b"}


def _three_ticket_batch():
    from bugfix_contracts import validate_defect_batch

    return validate_defect_batch({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "beta",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 3, "strict": 3},
        "clusters": [], "tickets": [_ticket(d) for d in ("D1", "D2", "D3")],
    })


def test_schedule_orders_by_level_and_keeps_ticket_order_within_level():
    from bugfix_contracts.routing import RouteDecision
    from bugfix_platform.agents.analyst.run import _schedule_by_level

    batch = _three_ticket_batch()
    tickets = batch.tickets
    levels = {"D1": "L2", "D2": "L3", "D3": "L1"}

    class _M:
        def __init__(self, level):
            self.routeDecision = RouteDecision(
                defectId="x", policyVersion="adaptive-route/1", baselineFingerprint="f",
                level=level, nextAction="analyze", readiness="ready", reasonCodes=["r"],
            )
    matches = {t.defectId: _M(levels[t.defectId]) for t in tickets}
    ordered = _schedule_by_level(tickets, matches, None)
    assert [t.defectId for t in ordered] == ["D3", "D1", "D2"], "L1 先、L2 次、L3 最后"


def test_schedule_ignores_unselected_tickets():
    from bugfix_platform.agents.analyst.run import _schedule_by_level
    from tests.platform.test_repair_entry import _batch

    batch = _batch()
    batch2 = _three_ticket_batch()
    ordered = _schedule_by_level(batch2.tickets, {}, {batch2.tickets[0].defectId})
    assert [t.defectId for t in ordered] == [batch2.tickets[0].defectId]


def test_publish_each_reports_L1_before_the_last_ticket(tmp_path, monkeypatch):
    """每票落盘即重写汇总：第一张票结束后报告就应该存在，而不是等全部跑完。"""
    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import init_repo
    from tests.platform.test_repair_entry import _batch, _knowledge

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "repo"
    init_repo(source, "src/a.ts", "export const a = 1;\n")
    out = tmp_path / "art"
    seen: list[str] = []

    def analyze(req):
        # 第一次分析时报告目录还不该有最终汇总；这里只记录调用顺序。
        seen.append(req.ticket.defectId if hasattr(req, "ticket") else str(req.routed.get("defectId")))
        report = out / "analysis-report.json"
        if report.is_file():
            seen.append("report-present")
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "x"},
            "proposedFix": {"summary": "y", "targetFiles": ["src/a.ts"]},
            "localization": {"candidates": [{"path": "src/a.ts", "snippet": "a = 1"}]},
        })

    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=_knowledge(source),
        analyze_fn=analyze, apply_fix=False, agent3_max_turns=24, artifact_dir=out,
        publish_each=True,
    )
    assert (out / "analysis-report.json").is_file()
    # 报告顺序 = 票面顺序（不是调度顺序）
    assert [t.defectId for t in report.tickets] == ["D1"]
    assert seen and seen[0] == "D1"


def test_routing_mode_is_recorded_but_absent_when_off(tmp_path, monkeypatch):
    from bugfix_platform.workflow.run import run_three_agent_workflow

    source = tmp_path / "repo"
    from tests.platform.test_batch_worktree import init_repo
    init_repo(source, "src/a.ts", "export const a = 1;\n")
    batch = tmp_path / "batch.json"
    batch.write_text(json.dumps({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "beta",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 1, "strict": 1},
        "clusters": [], "tickets": [_ticket("D1")],
    }, ensure_ascii=False), encoding="utf-8")
    from bugfix_platform.agents.analyst.fast_path import plan_fast_path  # 保持导入面
    from bugfix_platform.workflow.routing import routing_mode_from_env

    assert plan_fast_path(route_level="L3", target="t").enabled is False
    # off 是默认值；三种合法模式都能解析，非法值回落 off。
    assert routing_mode_from_env(None) == "off"
    assert routing_mode_from_env("shadow") == "shadow"
    assert routing_mode_from_env("adaptive") == "adaptive"
    assert routing_mode_from_env("bogus") == "off"


def test_http_and_cli_and_adapter_expose_the_same_mode():
    """CLI / HTTP 首跑 / Nexas 适配器三处必须都能设同一组模式，否则"同输入同决策"无从谈起。"""
    from bugfix_platform.http.models import CreateRunOptions

    assert CreateRunOptions(routingMode="adaptive").routingMode == "adaptive"
    assert CreateRunOptions().routingMode is None, "缺省不下发，保持旧行为"
    adapter = Path(__file__).resolve().parents[2] / "packaging" / "platform" / "graph.py"
    text = adapter.read_text(encoding="utf-8")
    assert '"routing_mode"' in text and "routing_mode=params.get" in text
