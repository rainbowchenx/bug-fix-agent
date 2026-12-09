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
    from bugfix_contracts.code_knowledge import Architecture, ArchModule

    module = ArchModule(id="video", path=path.rsplit("/", 1)[0])
    return {"located": True, "localization_stop": stop,
            "candidate_paths": (path,), "candidate_repos": tuple(repos),
            "architecture": Architecture(modules=[module])}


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
        candidate_repos=("hct", "transport"), strong_repos=("hct", "transport"),
        located=True, localization_stop="found",
    ))
    assert cross.level == "L3"
    assert "cross_repo_evidence" in cross.decision.reasonCodes
    # 一侧强命中加异仓软候选：不升 L3，留 L2 补查。
    noisy = decide_route(RouteInput(
        ticket=_ticket(), candidate_paths=("hct/a.vue", "transport/b.vue"),
        candidate_repos=("hct", "transport"), strong_repos=("hct",),
        located=True, localization_stop="found",
    ))
    assert noisy.level == "L2" and noisy.needs_agent2 is True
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


def test_skill_must_investigate_enters_actual_investigation():
    """F7：Skill 硬性要求调查时，已定位的单路径票也必须进调查组。"""
    route = decide_route(RouteInput(ticket=_ticket(), skill_force_l2=True, skill_must_investigate=True,
                                    **_located()))
    assert route.level == "L2"
    assert "skill_requires_investigation" in route.decision.reasonCodes
    assert route.needs_agent2 is True
    # 只禁止 L1：最低等级抬到 L2，但证据充分时可以交接。
    floor = decide_route(RouteInput(ticket=_ticket(), skill_force_l2=True, **_located()))
    assert floor.level == "L2" and "skill_forbids_l1" in floor.decision.reasonCodes


def test_l1_needs_explicit_check_known_owner_and_module_scope():
    """F8：省略 steps、检查、架构和仓归属时不能得到 L1。"""
    bare = decide_route(RouteInput(
        ticket=_ticket(steps=None), located=True, localization_stop="found",
        candidate_paths=("src/HCBVideo/TimelineHeader.vue",),
    ))
    assert bare.level == "L2"
    assert "low_cost_check_available" not in bare.decision.reasonCodes
    no_steps = decide_route(RouteInput(ticket=_ticket(steps=None), **_located()))
    assert no_steps.level == "L2" and "check_unavailable" in no_steps.decision.reasonCodes
    no_module = _located()
    no_module["architecture"] = None
    unscoped = decide_route(RouteInput(ticket=_ticket(), **no_module))
    assert unscoped.level == "L2" and "shared_scope_unknown" in unscoped.decision.reasonCodes
    shell = decide_route(RouteInput(ticket=_ticket(), owner_unknown=True, **_located()))
    assert shell.level == "L2" and "owner_unknown" in shell.decision.reasonCodes


def _hit(rel: str, repo: str = ".", *, snippet: str | None = "code", weak: bool = False):
    from bugfix_platform.agents.cartographer.localize import LocalizationHit

    path = rel if repo == "." else rel.removeprefix(repo + "/")
    return LocalizationHit(repo=repo, path=path, why="t", snippet=snippet, weak=weak)


def _loc(*hits):
    from bugfix_platform.agents.cartographer.localize import LocalizationResult

    return LocalizationResult(candidates=list(hits), stop_reason="found")


def _knowledge(matches=()):
    from bugfix_contracts.code_knowledge import Architecture, ArchModule

    return type("K", (), {
        "defectCodeMatches": tuple(matches), "investigationProgress": {},
        "architecture": Architecture(modules=[ArchModule(id="src", path="src")]),
    })()


def test_shared_signature_is_computed_on_localization_sets():
    """F8：三票同定位、不同软匹配，同签名防护按定位集合判。"""
    from bugfix_platform.agents.analyst.adaptive_route import (
        route_from_knowledge,
        shared_signatures_from_localizations,
    )

    results = [_loc(_hit("src/common.vue")) for _ in range(3)]
    signatures = shared_signatures_from_localizations(results)
    assert ("src/common.vue",) in signatures
    soft = [DefectCodeMatch(defectId=f"D{i}", confidence="low",
                            candidates=[{"path": f"src/own{i}.vue", "source": "grep"}]) for i in range(3)]
    route = route_from_knowledge(ticket=_ticket(), knowledge=_knowledge(soft), localization=results[0],
                                 shared_signatures=signatures)
    assert route.level == "L2" and "shared_candidate_signature" in route.decision.reasonCodes


def test_paths_and_repos_come_from_the_same_candidates():
    """F8：同名异仓、单侧强证据加异仓噪声、双侧强证据。"""
    from bugfix_platform.agents.analyst.adaptive_route import route_from_knowledge

    noisy = _loc(_hit("a/src/x.vue", "a"), _hit("b/src/x.vue", "b", snippet=None, weak=True))
    route = route_from_knowledge(ticket=_ticket(), knowledge=_knowledge(), localization=noisy,
                                 shared_signatures=set(), known_repos=("a", "b"))
    assert route.level == "L2" and "cross_repo_evidence" not in route.decision.reasonCodes
    both = _loc(_hit("a/src/x.vue", "a"), _hit("b/src/y.vue", "b"))
    route = route_from_knowledge(ticket=_ticket(), knowledge=_knowledge(), localization=both,
                                 shared_signatures=set(), known_repos=("a", "b"))
    assert route.level == "L3" and "cross_repo_evidence" in route.decision.reasonCodes
    shell = _loc(_hit("src/x.vue"))
    route = route_from_knowledge(ticket=_ticket(), knowledge=_knowledge(), localization=shell,
                                 shared_signatures=set(), known_repos=("a", "b"))
    assert route.level == "L2" and "owner_unknown" in route.decision.reasonCodes


def test_codegraph_cold_init_waits_until_investigation_is_needed(monkeypatch):
    """F9：分级只消费已就绪索引；全部直交时不做冷初始化。"""
    from types import SimpleNamespace

    from bugfix_platform.sdk import codegraph
    from bugfix_platform.sdk.codegraph import CodeGraphStatus
    from bugfix_platform.workflow.graph import _ensure_codegraph_for_investigation
    from bugfix_platform.agents.cartographer.shared import SharedBaseline

    calls = []
    monkeypatch.setattr(codegraph, "ensure_codegraph", lambda *a, **k: calls.append(k) or CodeGraphStatus(ready=True))
    fields = {name: None for name in SharedBaseline.__dataclass_fields__}
    fields.update(work_dir=".", repo_roots=[], cg_status=CodeGraphStatus(ready=False), timings={})
    shared = SharedBaseline(**fields)
    all_l1 = SimpleNamespace(mode="adaptive", needs_agent2={"D1": False})
    assert _ensure_codegraph_for_investigation(shared, all_l1) is shared and calls == []
    some_l2 = SimpleNamespace(mode="adaptive", needs_agent2={"D1": False, "D2": True})
    updated = _ensure_codegraph_for_investigation(shared, some_l2)
    assert updated.cg_status.ready and len(calls) == 1
    assert "codegraphColdStart" in updated.timings
