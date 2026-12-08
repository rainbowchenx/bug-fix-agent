"""任务 06 验收：可解释分级（纯函数，无模型调用）。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    同一局部问题有无真机时调查路径一致、验证能力不同。
    相同票面在共享与私有消费者下路径不同。
    全局协议变化强制 L3。未知入口 L2。
    安全、重复、排除和未授权不因等级获得编辑资格。
    同输入稳定返回相同决策。
"""

from __future__ import annotations

import json

import pytest

from bugfix_contracts.code_knowledge import DefectCodeMatch
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_platform.agents.analyst.adaptive_route import (
    POLICY_VERSION,
    RouteInput,
    decide_route,
    observe_complexity,
)
def _ticket(**overrides) -> BatchTicket:
    payload = {
        "defectId": "D1", "title": "[回放] 缩略图不显示", "pool": "strict",
        "expectQuality": "explicit", "testModule": "回放", "titleTag": "回放",
        "observed": "缩略图空白", "expected": "应显示缩略图", "steps": "打开回放页",
    }
    payload.update(overrides)
    return BatchTicket.model_validate(payload)


def _located(path: str = "src/HCBVideo/TimelineHeader.vue", *, repos=(".",), stop="found"):
    return {"located": True, "localization_stop": stop,
            "candidate_paths": (path,), "candidate_repos": tuple(repos)}


def test_local_ticket_with_verified_entry_is_L1_and_needs_no_agent2():
    route = decide_route(RouteInput(ticket=_ticket(), **_located()))
    assert route.level == "L1"
    assert route.decision.nextAction == "analyze"
    assert route.needs_agent2 is False
    assert "entry_verified" in route.decision.reasonCodes


def test_same_ticket_with_or_without_device_keeps_path_but_changes_verification():
    """有无真机只影响验证能力，调查路径必须一致。"""
    without = decide_route(RouteInput(ticket=_ticket(), verification="unavailable", **_located()))
    with_device = decide_route(RouteInput(ticket=_ticket(), verification="available", **_located()))
    assert without.level == with_device.level == "L1"
    assert without.decision.nextAction == with_device.decision.nextAction
    assert without.decision.verification == "unavailable"
    assert with_device.decision.verification == "available"


def test_shared_consumer_changes_the_path_and_asks_a_question():
    private = decide_route(RouteInput(ticket=_ticket(), **_located()))
    shared = decide_route(RouteInput(
        ticket=_ticket(), shared_consumers=("HCBPortal", "HCBEvent"), **_located(),
    ))
    assert private.level == "L1"
    assert shared.level == "L2"
    assert shared.needs_agent2 is True
    assert "shared_consumers_unknown_scope" in shared.decision.reasonCodes
    assert shared.question


def test_confirmed_protocol_change_forces_L3():
    route = decide_route(RouteInput(
        ticket=_ticket(), protocol_change=True, cross_boundary=("ipc-domain",), **_located(),
    ))
    assert route.level == "L3"
    assert route.decision.changeRisk == "high"
    assert "protocol_change" in route.decision.reasonCodes


def test_cross_repo_evidence_forces_L3_but_repo_count_alone_does_not():
    cross = decide_route(RouteInput(
        ticket=_ticket(), candidate_paths=("hct/a.vue", "transport/b.vue"),
        candidate_repos=("hct", "transport"), located=True, localization_stop="found",
    ))
    assert cross.level == "L3"
    assert "cross_repo_evidence" in cross.decision.reasonCodes
    # 多仓存在但只有单一归属路径：不因"仓库数"升 L3。
    single = decide_route(RouteInput(ticket=_ticket(), **_located(repos=("hct",))))
    assert single.level == "L1"


def test_unknown_entry_is_L2_not_L3():
    route = decide_route(RouteInput(
        ticket=_ticket(), located=False, localization_stop="path_only",
        candidate_paths=("src/service/LED.ts",), candidate_repos=(".",),
    ))
    assert route.level == "L2"
    assert "entry_unknown" in route.decision.reasonCodes
    assert route.question


def test_security_duplicate_excluded_are_blocked_regardless_of_level():
    for kwargs, code in [
        ({"reasonCode": "security-risk"}, "security_hold"),
        ({"duplicate": True}, "duplicate_defect"),
        ({"pool": "excluded"}, "excluded_by_pool"),
    ]:
        route = decide_route(RouteInput(ticket=_ticket(**kwargs), **_located()))
        assert route.decision.nextAction == "stop", kwargs
        assert route.decision.readiness == "ineligible"
        assert code in route.decision.reasonCodes
        assert route.needs_agent2 is False


def test_readonly_keeps_investigation_but_never_grants_edit():
    route = decide_route(RouteInput(ticket=_ticket(), readonly=True, **_located()))
    assert route.decision.nextAction == "analyze"
    assert "readonly_no_edit" in route.decision.reasonCodes
    assert route.needs_agent2 is False


def test_unauthorized_ticket_asks_and_stops_investigation():
    route = decide_route(RouteInput(ticket=_ticket(), authorized=False, **_located()))
    assert route.decision.nextAction == "ask"
    assert route.decision.readiness == "ineligible"
    assert "not_authorized" in route.decision.reasonCodes


def test_missing_input_asks_for_the_specific_gap():
    route = decide_route(RouteInput(ticket=_ticket(pool="needs_info", observed="", expected="")))
    assert route.decision.readiness == "needs_information"
    assert route.decision.nextAction == "ask"
    assert "可判定的期望" in route.question
    assert "实际结果" in route.question


def test_decision_is_stable_for_the_same_input():
    data = RouteInput(ticket=_ticket(), shared_consumers=("a",), **_located())
    first = json.dumps(decide_route(data).decision.model_dump(), sort_keys=True, ensure_ascii=False)
    second = json.dumps(decide_route(data).decision.model_dump(), sort_keys=True, ensure_ascii=False)
    assert first == second
    assert decide_route(data).decision.policyVersion == POLICY_VERSION


def test_reason_codes_are_deduplicated_and_ordered():
    route = decide_route(RouteInput(ticket=_ticket(), shared_consumers=("a",), **_located()))
    codes = route.decision.reasonCodes
    assert codes == list(dict.fromkeys(codes))


def test_evidence_refs_point_at_candidates_and_facts():
    match = DefectCodeMatch(defectId="D1", confidence="low", candidates=[], facts=[])
    route = decide_route(RouteInput(ticket=_ticket(), match=match, **_located()))
    assert any(ref.startswith("candidate:") for ref in route.decision.evidenceRefs)


def test_complexity_observation_marks_missing_dimensions_unknown():
    dims = observe_complexity(RouteInput(ticket=_ticket(), **_located()))
    assert dims["localization"] == "0"
    assert dims["rootCause"] == "unknown"
    assert dims["external"] == "unknown"
    # 六维只做观察：不会因为缺项去补零或触发模型调用。
    assert set(dims) == {"localization", "callScope", "rootCause", "impact", "external", "verification"}


def test_remaining_analysis_turns_is_carried_through():
    route = decide_route(RouteInput(ticket=_ticket(), remaining_analysis_turns=9, **_located()))
    assert route.decision.remainingAnalysisTurns == 9


def test_route_can_be_attached_to_the_match_for_traceability():
    from bugfix_platform.agents.analyst.adaptive_route import attach_route

    match = DefectCodeMatch(defectId="D1", confidence="low")
    route = decide_route(RouteInput(ticket=_ticket(), match=match, **_located()))
    attached = attach_route(match, route)
    assert attached.routeDecision == route.decision
    # 张冠李戴会被契约拒绝。
    other = DefectCodeMatch(defectId="D2", confidence="low")
    with pytest.raises(ValueError):
        attach_route(other, route)


def test_same_repo_multiple_directories_is_not_cross_repo():
    """审阅反例：单仓 src/a 与 views/b 曾被判 L3。"""
    route = decide_route(RouteInput(
        ticket=_ticket(), located=True, localization_stop="found",
        candidate_paths=("src/a.vue", "views/b.vue"), candidate_repos=(".",),
    ))
    assert route.level != "L3"
    assert "cross_repo_evidence" not in route.decision.reasonCodes


def test_same_directory_competing_candidates_do_not_enter_L1():
    """审阅反例：同目录竞争候选曾被判 L1。"""
    route = decide_route(RouteInput(
        ticket=_ticket(), located=True, localization_stop="found",
        candidate_paths=("src/a.vue", "src/b.vue"), candidate_repos=(".",),
    ))
    assert route.level == "L2"
    assert route.question


def test_candidate_spread_across_repos_alone_is_L2():
    """审阅续：候选铺在两个真仓、但没有任何代码级证据，只是"入口不明"。"""
    route = decide_route(RouteInput(
        ticket=_ticket(), candidate_paths=("hct/a.vue", "transport/b.vue"),
        candidate_repos=("hct", "transport"), located=False,
        localization_stop="path_only",
    ))
    assert route.level == "L2", route.decision.reasonCodes
    assert "cross_repo_evidence" not in route.decision.reasonCodes
    assert route.needs_agent2 is True, "没证据就要补查"
