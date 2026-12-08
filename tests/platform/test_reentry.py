"""任务 17：L2/L3 动态重入——结构化补查请求、一次往返、保留证据、禁止振荡。"""

from __future__ import annotations

import pytest
from bugfix_contracts import CodeKnowledge


def _knowledge(*matches: dict) -> CodeKnowledge:
    return CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": ".",
        "generatedAt": "2026-01-01T00:00:00Z", "partial": False,
        "defectCodeMatches": list(matches),
    })


def test_L1_never_asks_for_followup():
    from bugfix_platform.agents.analyst.reentry import build_followup

    assert build_followup(
        defect_id="D1", parent_attempt_id="a1", route_level="L1",
        reason_codes=["entry_verified"], question="再多查点？",
    ) is None


def test_followup_request_carries_question_scope_budget_and_parent():
    from bugfix_platform.agents.analyst.reentry import build_followup

    request = build_followup(
        defect_id="D1", parent_attempt_id="a1", route_level="L2",
        reason_codes=["entry_unknown", "needs_agent2_followup"],
        question="哪个页面触发了预览失败？",
        scopes=["src/Preview"], trigger_refs=["E1"], focus_paths=["src/Preview/a.ts"],
        remaining_turns=3,
    )
    payload = request.as_dict()
    assert payload["parentAttemptId"] == "a1"
    assert payload["budget"] == {"maxTurns": 3, "maxReads": 20}
    assert payload["question"] and payload["scopes"] == ["src/Preview"]
    assert payload["triggerRefs"] == ["E1"]


def test_budget_exhausted_does_not_ask():
    from bugfix_platform.agents.analyst.reentry import build_followup

    assert build_followup(
        defect_id="D1", parent_attempt_id="a1", route_level="L3",
        reason_codes=["cross_repo_evidence"], remaining_turns=0,
    ) is None


def test_same_evidence_same_question_is_blocked():
    """同一证据上重复问同一件事：直接拒绝，不消耗预算。"""
    from bugfix_platform.agents.analyst.reentry import OscillationBlocked, build_followup

    kwargs = dict(
        defect_id="D1", parent_attempt_id="a1", route_level="L2",
        reason_codes=["entry_unknown"], question="哪个入口？", scopes=["src"],
    )
    first = build_followup(**kwargs)
    assert first is not None
    from bugfix_platform.agents.analyst.reentry import _signature  # noqa: PLC0415

    signature = _signature(first.reason_codes, first.question, first.scopes, first.trigger_refs)
    with pytest.raises(OscillationBlocked):
        build_followup(**kwargs, already_asked=[signature])


def test_merge_keeps_old_references_and_adds_new_ones():
    from bugfix_platform.agents.analyst.reentry import build_followup, merge_followup

    old = _knowledge({"defectId": "D1", "confidence": "low",
                      "candidates": [{"repoPath": ".", "path": "src/old.ts", "source": "grep"}],
                      "ruledOut": ["src/nope.ts"], "investigationStatus": "partial",
                      "searchedScopes": ["src/old"]})
    fresh = _knowledge({"defectId": "D1", "confidence": "medium",
                        "candidates": [{"repoPath": ".", "path": "src/new.ts", "source": "grep"}],
                        "ruledOut": ["src/other.ts"], "investigationStatus": "complete",
                        "searchedScopes": ["src/new"]})
    request = build_followup(
        defect_id="D1", parent_attempt_id="a1", route_level="L2",
        reason_codes=["entry_unknown"], question="哪个入口？",
    )
    merged = merge_followup(old, request=request, followup=fresh)
    match = merged.defectCodeMatches[0]
    assert {c.path for c in match.candidates} == {"src/old.ts", "src/new.ts"}, "旧候选不能丢"
    assert set(match.ruledOut) == {"src/nope.ts", "src/other.ts"}
    assert set(match.searchedScopes) == {"src/old", "src/new"}
    assert merged.investigationProgress["reentry"][0]["parentAttemptId"] == "a1"
    # 往返只一次：历史可追溯，重复合并会追加而不是覆盖
    twice = merge_followup(merged, request=request, followup=fresh,
                           history=merged.investigationProgress["reentry"])
    assert len(twice.investigationProgress["reentry"]) == 2


def test_other_tickets_survive_a_followup_for_one_ticket():
    from bugfix_platform.agents.analyst.reentry import build_followup, merge_followup

    old = _knowledge(
        {"defectId": "D1", "confidence": "low", "candidates": []},
        {"defectId": "D2", "confidence": "high",
         "candidates": [{"repoPath": ".", "path": "src/d2.ts", "source": "grep"}]},
    )
    fresh = _knowledge({"defectId": "D1", "confidence": "medium",
                        "candidates": [{"repoPath": ".", "path": "src/d1.ts", "source": "grep"}]})
    request = build_followup(
        defect_id="D1", parent_attempt_id="a1", route_level="L2",
        reason_codes=["entry_unknown"], question="入口？",
    )
    merged = merge_followup(old, request=request, followup=fresh)
    by_id = {m.defectId: m for m in merged.defectCodeMatches}
    assert set(by_id) == {"D1", "D2"}, "单票补查不能影响其他票"
    assert [c.path for c in by_id["D2"].candidates] == ["src/d2.ts"]


def test_downgrade_requires_new_evidence():
    from bugfix_platform.agents.analyst.reentry import downgrade_allowed

    ok, code = downgrade_allowed(
        from_level="L3", mandatory_reasons=["cross_repo_evidence"],
        new_evidence={"cross_repo_evidence": "both sides touched in one commit"},
    )
    assert ok and code == "evidence_cleared"

    blocked, code = downgrade_allowed(
        from_level="L3", mandatory_reasons=["cross_repo_evidence", "protocol_change"],
        new_evidence={"cross_repo_evidence": "x"},
    )
    assert not blocked and code == "mandatory_reasons_remain"

    assert downgrade_allowed(
        from_level="L2", mandatory_reasons=[], new_evidence={},
    ) == (False, "no_new_location_evidence")
    assert downgrade_allowed(
        from_level="L2", mandatory_reasons=[], new_evidence={"located": True},
    ) == (True, "evidence_cleared")
    assert downgrade_allowed(
        from_level="L1", mandatory_reasons=[], new_evidence={"located": True},
    ) == (False, "already_lowest")


def test_l2_ticket_writes_structured_followup_request(tmp_path, monkeypatch):
    """端到端：L2 票的报告带补查请求；L1 票不带。"""
    import json

    from bugfix_contracts.routing import RouteDecision
    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import init_repo
    from tests.platform.test_repair_entry import _batch, _knowledge

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "repo"
    init_repo(source, "src/a.ts", "export const state = 0;\n")
    out = tmp_path / "art"

    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "state 初值不对", "openQuestions": ["哪个页面触发？"]},
            "proposedFix": {"summary": "改回默认值", "targetFiles": ["src/a.ts"]},
            "localization": {"candidates": [{"path": "src/a.ts", "snippet": "state = 0"}]},
        })

    knowledge = _knowledge(source)
    match = knowledge.defectCodeMatches[0]
    decision = RouteDecision(
        defectId=match.defectId, policyVersion="adaptive-route/1", baselineFingerprint="fp",
        level="L2", nextAction="investigate", readiness="ready",
        reasonCodes=["entry_unknown", "needs_agent2_followup"],
    )
    knowledge = knowledge.model_copy(update={
        "defectCodeMatches": [match.model_copy(update={
            "routeDecision": decision, "searchedScopes": ["src"],
        })],
    })
    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=knowledge,
        analyze_fn=analyze, apply_fix=False, agent3_max_turns=24, artifact_dir=out,
    )
    entry = json.loads(
        (out / "defects" / "D1" / "attempts" / report.tickets[0].attemptId / "analysis.json")
        .read_text(encoding="utf-8")
    )["ticketReport"]
    request = entry["followupRequest"]
    assert request["defectId"] == "D1"
    assert request["parentAttemptId"] == entry["attemptId"]
    assert request["budget"]["maxTurns"] >= 1
    assert request["reasonCodes"] == ["entry_unknown", "needs_agent2_followup"]
    assert request["question"] == "哪个页面触发？"
