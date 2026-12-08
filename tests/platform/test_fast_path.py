"""任务 16：L1 快速路径的上下文裁剪与升级守卫。"""

from __future__ import annotations

from bugfix_contracts.repair import Evidence
from bugfix_platform.agents.analyst.fast_path import (
    escalation_request, fast_path_usage, plan_fast_path,
)


def _evidence(idx: int, *, validity: str = "valid") -> Evidence:
    return Evidence(
        evidenceId=f"E{idx}", category="code_observation", summary=f"read {idx}",
        path=f"src/f{idx}.ts", validity=validity,
    )


def test_only_L1_is_trimmed():
    """非 L1 一律不裁剪：计划为空，调用方行为与接线前一致。"""
    for level in ("L2", "L3", "unknown", None):
        plan = plan_fast_path(route_level=level, target="预览打不开", evidence=[_evidence(1)])
        assert plan.enabled is False
        assert plan.as_dict() == {}


def test_fast_path_keeps_only_valid_evidence_and_scope():
    plan = plan_fast_path(
        route_level="L1",
        target="预览链接可打开",
        evidence=[_evidence(1), _evidence(2, validity="historical"), _evidence(3)],
        candidate_paths=["src/previewUrl.ts", "src/previewUrl.ts", ""],
        checks=["npm run test:unit -- previewUrl"],
    )
    assert plan.enabled is True
    assert plan.evidence_ids == ("E1", "E3"), "失效/历史证据不进快速路径"
    assert plan.scope == ("src/previewUrl.ts",), "同一路径不重复，空路径不进范围"
    assert plan.checks == ("npm run test:unit -- previewUrl",)
    assert plan.as_dict()["mode"] == "fast_path"


def test_fast_path_says_so_when_there_is_nothing_to_stand_on():
    plan = plan_fast_path(route_level="L1", target="", evidence=[], candidate_paths=[])
    assert plan.enabled is True
    assert plan.evidence_ids == ()
    assert any("cannot assert a root cause" in note for note in plan.notes), plan.notes
    assert any("stays empty rather than guessed" in note for note in plan.notes), plan.notes


def test_fast_path_does_not_invent_evidence():
    plan = plan_fast_path(route_level="L1", target="x", evidence=[], candidate_paths=["src/a.ts"])
    assert "scope" in plan.as_dict()
    assert "evidenceIds" not in plan.as_dict(), "没有证据就不写这一项"


def test_shared_consumer_stops_local_edit_and_asks_upgrade():
    request = escalation_request(
        route_level="L1", changed_paths=["src/previewUrl.ts"],
        shared_consumers=["src/shell/MicroApp.vue"], evidence="另一个子应用也引用同一构建函数",
    )
    assert request is not None
    assert request["requested"] == "L2"
    assert "shared_consumer_discovered" in request["reasons"]
    assert request["paths"] == ["src/previewUrl.ts"]


def test_cross_repo_stops_local_edit():
    request = escalation_request(
        route_level="L1", repos=[("src/a.ts", "hct"), ("src/b.ts", "transport")],
    )
    assert request is not None
    assert "cross_repo_discovered" in request["reasons"]
    assert request["repos"] == ["hct", "transport"]


def test_guard_is_silent_for_L2_and_clean_L1():
    assert escalation_request(route_level="L2", shared_consumers=["x"]) is None
    assert escalation_request(route_level="L1", repos=[("src/a.ts", "hct")]) is None


def test_usage_reports_what_was_skipped():
    plan = plan_fast_path(
        route_level="L1", target="t",
        evidence=[_evidence(1), _evidence(2)], candidate_paths=["src/a.ts"],
    )
    usage = fast_path_usage(plan, baseline_evidence=9)
    assert usage["evidencePassed"] == 2
    assert usage["evidenceAvailable"] == 9
    assert fast_path_usage(plan_fast_path(route_level="L3", target="t")) == {}


def test_L1_ticket_gets_trimmed_context_in_report(tmp_path, monkeypatch):
    """端到端：L1 票的报告带 fastPath 与范围；L2 票不带（行为不变）。"""
    import json

    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import init_repo
    from tests.platform.test_repair_entry import _batch, _knowledge

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "repo"
    init_repo(source, "src/previewUrl.ts", "export const build = () => 1;\n")
    out = tmp_path / "art"

    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "url 丢了 id"},
            "proposedFix": {"summary": "拼上 id", "targetFiles": ["src/previewUrl.ts"]},
            "localization": {"candidates": [{"path": "src/previewUrl.ts", "snippet": "build"}]},
        })

    knowledge = _knowledge(source)
    match = knowledge.defectCodeMatches[0]
    from bugfix_contracts.routing import RouteDecision

    decision = RouteDecision(
        defectId=match.defectId, policyVersion="adaptive-route/1", baselineFingerprint="fp",
        level="L1", nextAction="analyze", readiness="ready", reasonCodes=["entry_verified"],
    )
    knowledge = knowledge.model_copy(update={
        "defectCodeMatches": [match.model_copy(update={"routeDecision": decision})],
    })
    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=knowledge,
        analyze_fn=analyze, apply_fix=False, agent3_max_turns=24, artifact_dir=out,
    )
    entry = json.loads(
        (out / "defects" / "D1" / "attempts" / report.tickets[0].attemptId / "analysis.json")
        .read_text(encoding="utf-8")
    )["ticketReport"]
    assert entry["routeDecision"]["level"] == "L1"
    assert entry["fastPath"]["mode"] == "fast_path", "L1 必须走裁剪后的上下文"
    assert entry["fastPath"]["scope"], "范围要能看出来"
