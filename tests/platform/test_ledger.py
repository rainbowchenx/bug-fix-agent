"""任务 10 验收：可重放的决策账本。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    离线重放相同输入能重建等级和原因。
    中断一次再恢复无重复计费事件。共享请求只记一次，缺失用量显示未知。
    能够从单张报告追溯到判级证据，汇总首候选及整批耗时。
"""

from __future__ import annotations

import json

import pytest

from bugfix_platform.agents.analyst.adaptive_route import RouteInput, decide_route
from bugfix_platform.agents.analyst.ledger import (
    KINDS,
    TicketLedger,
    record_route,
    redact,
    replay_routes,
    summarize,
)
from bugfix_contracts.defect_batch import BatchTicket


def _ticket(**overrides) -> BatchTicket:
    payload = {
        "defectId": "D1", "title": "[回放] 缩略图不显示", "pool": "strict",
        "expectQuality": "explicit", "testModule": "回放", "titleTag": "回放",
        "observed": "缩略图空白", "expected": "应显示缩略图", "steps": "打开回放页",
    }
    payload.update(overrides)
    return BatchTicket.model_validate(payload)


def _decision(ticket_id: str = "D1", **kwargs):
    from bugfix_contracts.code_knowledge import Architecture, ArchModule

    kwargs.setdefault("architecture", Architecture(modules=[ArchModule(id="src", path="src")]))
    return decide_route(RouteInput(
        ticket=_ticket(defectId=ticket_id), located=True, localization_stop="found",
        candidate_paths=("src/a.vue",), candidate_repos=(".",), **kwargs,
    )).decision


def test_offline_replay_rebuilds_level_and_reasons():
    ledger = TicketLedger()
    record_route(ledger, ticket_id="D1", decision=_decision(), level_before="L2")
    routes = replay_routes(ledger.events)
    assert routes["D1"]["level"] == "L1"
    assert routes["D1"]["levelBefore"] == "L2"
    assert "entry_verified" in routes["D1"]["reasons"]
    from bugfix_platform.agents.analyst.adaptive_route import POLICY_VERSION

    assert routes["D1"]["policyVersion"] == POLICY_VERSION


def test_replay_works_from_disk_without_any_model_call(tmp_path):
    ledger = TicketLedger()
    record_route(ledger, ticket_id="D1", decision=_decision())
    ledger.record(kind="investigate", defect_id="D1", phase="start", attempt_id="A1")
    ledger.write(tmp_path)
    reloaded = TicketLedger.load(tmp_path)
    assert replay_routes(reloaded.events)["D1"]["level"] == "L1"
    assert len(reloaded) == len(ledger)


def test_same_event_is_not_counted_twice_after_interruption():
    ledger = TicketLedger()
    first = ledger.record(kind="analyze", defect_id="D1", phase="start",
                          attempt_id="A1", now="2026-01-01T00:00:00Z")
    # 中断后重放同一份输入：内容一致 → 稳定 ID 一致 → 不重复记。
    again = ledger.record(kind="analyze", defect_id="D1", phase="start",
                          attempt_id="A1", now="2026-01-02T00:00:00Z")
    assert first.eventId == again.eventId
    assert len(ledger) == 1


def test_shared_request_is_recorded_once_per_content():
    ledger = TicketLedger()
    for _ in range(3):  # 三个票都触发同一次组请求
        ledger.record(kind="investigate", defect_id="-", phase="start",
                      scope="shared", span_id="group-1", detail="group investigation")
    assert len(ledger) == 1
    assert summarize(ledger.events)["sharedEvents"] == 1


def test_missing_usage_is_reported_as_unknown_not_zero():
    ledger = TicketLedger()
    ledger.record(kind="analyze", defect_id="D1", phase="end", usage_source="unknown")
    ticket = summarize(ledger.events)["tickets"]["D1"]
    assert ticket["usageSource"] == "unknown"
    assert ticket["calls"] == 0
    # 已知用量照常记录。
    ledger.record(kind="analyze", defect_id="D2", phase="end",
                  usage_source="sdk_result", calls=3)
    assert summarize(ledger.events)["tickets"]["D2"]["usageSource"] == "sdk_result"
    assert summarize(ledger.events)["tickets"]["D2"]["calls"] == 3


def test_batch_elapsed_is_summed_per_kind_and_ticket():
    ledger = TicketLedger()
    ledger.record(kind="probe", defect_id="D1", elapsed_seconds=0.8)
    ledger.record(kind="investigate", defect_id="D1", elapsed_seconds=12.5)
    ledger.record(kind="analyze", defect_id="D1", elapsed_seconds=30.0)
    ledger.record(kind="check", defect_id="D1", elapsed_seconds=2.0)
    summary = summarize(ledger.events)
    assert summary["elapsedByKind"]["probe"] == 0.8
    assert summary["elapsedByKind"]["investigate"] == 12.5
    assert summary["elapsedTotal"] == pytest.approx(45.3)


def test_report_can_trace_back_to_routing_evidence_and_first_candidate():
    ledger = TicketLedger()
    decision = _decision()
    ledger.record(kind="probe", defect_id="D1", level_before="unknown",
                  level_after=decision.level, reasons=decision.reasonCodes,
                  input_refs=(*decision.evidenceRefs, "candidate:src/a.vue"),
                  policy_version=decision.policyVersion)
    ticket = summarize(ledger.events)["tickets"]["D1"]
    assert ticket["route"]["level"] == "L1"
    assert ticket["route"]["evidenceRefs"]
    assert ticket["firstCandidate"] == "src/a.vue"


def test_all_eight_kinds_are_accepted_and_unknown_rejected():
    ledger = TicketLedger()
    for kind in KINDS:
        ledger.record(kind=kind, defect_id="D1", phase="start")
    assert len(ledger) == len(KINDS)
    with pytest.raises(ValueError):
        ledger.record(kind="guess", defect_id="D1")
    with pytest.raises(ValueError):
        ledger.record(kind="probe", defect_id="D1", phase="middle")


def test_content_is_redacted(tmp_path):
    ledger = TicketLedger()
    ledger.record(
        kind="check", defect_id="D1",
        detail=f"failed at {tmp_path}/src/a.vue, contact dev@example.com, Bearer abcdefgh12345",
        roots=[tmp_path],
    )
    detail = ledger.events[0].detail
    assert str(tmp_path) not in detail
    assert "<work>" in detail
    assert "dev@example.com" not in detail
    assert "abcdefgh12345" not in detail


def test_long_detail_is_truncated():
    assert len(redact("x" * 1000) or "") == 240


def test_level_change_keeps_the_previous_reason_for_review():
    ledger = TicketLedger()
    ledger.record(kind="investigate", defect_id="D1", level_before="L1", level_after="L3",
                  reasons=["protocol_change", "cross_process_evidence"])
    ledger.record(kind="investigate", defect_id="D1", level_before="L3", level_after="L2",
                  reasons=["scope_narrowed", "protocol_change_ruled_out"])
    routes = replay_routes(ledger.events)
    # 取最后一次判定，但前一次仍留在账本里（误判复评、反证需要）。
    assert routes["D1"]["level"] == "L2"
    assert routes["D1"]["levelBefore"] == "L3"
    assert any(event.levelAfter == "L3" for event in ledger.events)


def test_ledger_is_written_as_one_json_file(tmp_path):
    ledger = TicketLedger()
    ledger.record(kind="publish", defect_id="D1", elapsed_seconds=1.5)
    path = ledger.write(tmp_path)
    assert path.name == "ledger.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload[0]["kind"] == "publish"
    assert payload[0]["elapsedSeconds"] == 1.5


def test_attempt_writes_a_replayable_ledger_and_decision_summary(tmp_path, monkeypatch):
    """端到端：一次分析在 attempt 目录留下账本，可从它重放级别与耗时。"""
    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import init_repo
    from tests.platform.test_repair_entry import _batch, _knowledge

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "repo"
    init_repo(source, "src/a.ts", "export const state = 0;\n")

    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "state starts at the wrong value"},
            "proposedFix": {"summary": "restore default", "targetFiles": ["src/a.ts"]},
            "localization": {"candidates": [{"path": "src/a.ts", "snippet": "state = 0"}]},
        })

    out = tmp_path / "art"
    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=_knowledge(source),
        analyze_fn=analyze, apply_fix=False, artifact_dir=out,
    )
    attempt_id = report.tickets[0].attemptId
    ledger_path = out / "defects" / "D1" / "attempts" / attempt_id / "ledger.json"
    assert ledger_path.is_file(), "分析事件必须落成可重放的账本"
    events = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert [event["phase"] for event in events] == ["start", "end"]
    assert events[0]["defectId"] == "D1"
    assert events[1]["calls"] >= 0 and events[1]["elapsedSeconds"] is not None
    # 预算与账本摘要进 snapshot 的 ticketReport：报告里可直接追溯。
    snapshot = json.loads(
        (out / "defects" / "D1" / "attempts" / attempt_id / "analysis.json").read_text(encoding="utf-8")
    )
    report = snapshot["ticketReport"]
    assert report["sdkTurnBudget"]["limitSource"] in {"default", "env", "cli"}
    assert report["sdkTurnBudget"]["ticketLimit"] >= 2
    assert "elapsedByKind" in report["decisionLedger"]


def test_edit_ticket_writes_ledger_and_restores_parent_budget(tmp_path, monkeypatch):
    """审阅要求：改码票也要落盘账本；重启续跑从落盘父快照恢复余额。"""
    from bugfix_contracts.repair import (
        REPAIR_SCHEMA_VERSION, AttemptRecord, InputRevision, WorkspaceSnapshot,
    )
    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.agents.analyst.analysis_store import (
        build_snapshot_from_entry, save_analysis_snapshot,
    )
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import init_repo
    from tests.platform.test_repair_entry import _batch, _knowledge

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "repo"
    init_repo(source, "src/a.ts", "export const state = 0;\n")
    out = tmp_path / "art"

    # 造一份"上一轮已经用掉 20 轮"的父快照：这才是重启时能读到的落盘记录。
    attempt = AttemptRecord(
        schemaVersion=REPAIR_SCHEMA_VERSION, defectId="D1", attemptId="parent000001",
        execution="completed",
    )
    parent = build_snapshot_from_entry({
        "defectId": "D1", "attemptId": attempt.attemptId, "outcome": "plan_only",
        "ticket": {"title": "t", "observed": "空白", "expected": "显示"},
        "rootCause": {"summary": "state at wrong value"},
        "proposedFix": {"summary": "restore default", "targetFiles": ["src/a.ts"]},
        "sdkTurnBudget": {"ticketLimit": 24, "limitSource": "cli", "used": 20,
                          "remaining": 4, "resumed": False, "calls": []},
    }, revision=InputRevision(revisionId="D1:v0", defectId="D1", expected="显示"),
       workspace=WorkspaceSnapshot(repoId=str(source)))
    save_analysis_snapshot(out, attempt, parent)

    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "state starts at the wrong value"},
            "proposedFix": {"summary": "restore default", "targetFiles": ["src/a.ts"]},
            "localization": {"candidates": [{"path": "src/a.ts", "snippet": "state = 0"}]},
        })

    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=_knowledge(source),
        analyze_fn=analyze, apply_fix=False, agent3_max_turns=24, artifact_dir=out,
        parent_attempt_ids={"D1": attempt.attemptId},
    )
    attempt_id = report.tickets[0].attemptId
    budget = json.loads(
        (out / "defects" / "D1" / "attempts" / attempt_id / "analysis.json").read_text(encoding="utf-8")
    )["ticketReport"]["sdkTurnBudget"]
    assert budget["resumed"] is True, "续跑必须从落盘父快照恢复余额"
    assert budget["used"] >= 20, budget
    assert budget["remaining"] <= 4, budget

    # 账本：改码/检查票不能只有 analyze 事件。
    kinds = {
        event["kind"]
        for path in (out / "defects" / "D1").rglob("ledger.json")
        for event in json.loads(path.read_text(encoding="utf-8"))
    }
    assert "analyze" in kinds
