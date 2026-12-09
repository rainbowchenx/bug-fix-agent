"""按设计第 4 节做可解释分级：纯函数、可重放、不含编辑授权。

关口一先看能不能推进（排除 / 重复 / 安全 / 输入缺口 / 权限），关口二再按证据
决定调查范围（L3 / L1 / L2），最后一并给出要不要 Agent2 补查、以及要问的具体
问题。

约束：

* **纯函数**：同一输入永远得到同一决策，不含时间戳、不打乱顺序。
* **路由不含编辑资格**：``RouteDecision`` 只说下一步做什么；能不能写代码仍由
  `analyst/evidence.py` 的编辑条件判定。只读授权、根因未知都只记原因码。
* **六维只做观察**：``observe_complexity()`` 只回填已有证据，缺项记 ``unknown``，
  绝不为了填满维度额外调用模型。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

from bugfix_contracts import BatchTicket
from bugfix_contracts.code_knowledge import Architecture, DefectCodeMatch
from bugfix_contracts.routing import RouteDecision

POLICY_VERSION = "adaptive-route/1.2"
# 与 cartography 选票阈值对齐：跨票完全相同的候选集不能当唯一落点。
SHARED_SIGNATURE_MIN_TICKETS = 3

# 已确认的跨界信号：只有这些才算"必须换路径"，仓库数/IPC 名字本身不算。
CROSS_BOUNDARY_BOUNDARIES = frozenset({"external-node", "ipc-domain"})
PROTOCOL_CODES = frozenset({"protocol_change", "public_contract", "permission_change"})
HARD_BLOCK_POOLS = frozenset({"excluded"})


@dataclass(frozen=True)
class RouteInput:
    """分级所需的全部证据。缺什么就留空，函数不会去猜。"""

    ticket: BatchTicket
    match: Optional[DefectCodeMatch] = None
    architecture: Optional[Architecture] = None
    # 轻量定位结论（任务 08）：只有 content 级证据才算"入口已核实"。
    located: bool = False
    localization_stop: Optional[str] = None
    candidate_paths: tuple[str, ...] = ()
    candidate_repos: tuple[str, ...] = ()
    # 有代码级（非弱）命中的物理仓；跨仓 L3 只认两侧都有强证据。
    strong_repos: tuple[str, ...] = ()
    # 候选落在工作区外壳、未知仓根：归属不明，不能当单一归属。
    owner_unknown: bool = False
    # 已确认的跨界证据：必须来自真实引用，不能来自目录名。
    cross_boundary: tuple[str, ...] = ()
    shared_consumers: tuple[str, ...] = ()
    protocol_change: bool = False
    competing_timing: bool = False
    # 权限与验证能力：只影响能否编辑/验证，不改变调查等级。
    readonly: bool = False
    authorized: bool = True
    verification: str = "unknown"
    # 用户纠偏已经更新到有效票上时，带上修订标识，决策可追溯。
    revision_id: Optional[str] = None
    parent_decision_id: Optional[str] = None
    baseline_fingerprint: str = ""
    remaining_analysis_turns: Optional[int] = None
    unresolved_questions: tuple[str, ...] = ()
    # 具体检查命令/计划；空则不得宣称 low_cost_check_available。
    concrete_checks: tuple[str, ...] = ()
    # overlay Skill 约束：forbid_l1 只抬最低等级；must_investigate 必须进实际调查组。
    skill_force_l2: bool = False
    skill_must_investigate: bool = False


@dataclass(frozen=True)
class AdaptiveRoute:
    decision: RouteDecision
    needs_agent2: bool = False
    question: Optional[str] = None
    complexity: dict[str, str] = field(default_factory=dict)

    @property
    def level(self) -> str:
        return self.decision.level


def decide_route(data: RouteInput) -> AdaptiveRoute:
    """按关口顺序给出分级决策。"""
    reasons: list[str] = []
    unknowns: list[str] = list(data.unresolved_questions)

    blocked = _hard_block(data, reasons, unknowns)
    if blocked is not None:
        return blocked

    # ---- 关口二：按证据从上往下匹配 ----
    cross = _confirmed_cross_boundary(data)
    if cross:
        reasons.extend(cross)
        return _route(
            data, reasons, unknowns, level="L3", next_action="investigate",
            readiness="ready", needs_agent2=True,
            question=_boundary_question(data, cross),
            change_risk="high",
        )

    if _local_fast_check(data):
        reasons.extend(["entry_verified", "single_owner", "no_shared_consumer"])
        if _concrete_checks(data):
            reasons.append("low_cost_check_available")
        if data.readonly:
            reasons.append("readonly_no_edit")
        return _route(
            data, reasons, unknowns, level="L1", next_action="analyze",
            readiness="ready", needs_agent2=False, change_risk="low",
        )

    # 其余都归 L2：入口不明 / 多候选 / 影响范围未知 / Skill 强制调查。
    if data.skill_must_investigate:
        reasons.append("skill_requires_investigation")
        question = "业务 Skill 要求先调查，不能直接交接。"
    elif data.skill_force_l2:
        reasons.append("skill_forbids_l1")
        question = "业务 Skill 禁止局部 L1，按 L2 处理。"
    elif data.located and not _owner_known(data):
        reasons.append("owner_unknown")
        question = "候选所在的物理仓无法确定；请确认归属仓。"
    elif data.located and not _concrete_checks(data):
        reasons.append("check_unavailable")
        question = "入口已定位，但缺少可执行的具体检查；请补充验证命令或 Skill 检查项。"
    elif data.located and not _module_scope_known(data):
        reasons.append("shared_scope_unknown")
        question = "候选不在任何已知模块内，无法排除共享消费者；需要先确认影响范围。"
    elif data.located:
        reasons.append("multiple_candidates")
        question = "请确认哪个入口/归属仓是本次要修的目标（候选见 evidenceRefs）。"
    elif data.localization_stop == "shared_signature":
        reasons.append("shared_candidate_signature")
        question = "多张缺陷共享同一组候选，当前命中缺少票面区分度；需要补查真实落点。"
    elif data.localization_stop in {"empty", "path_only", "read_budget", "timeout"}:
        reasons.append("entry_unknown")
        question = "哪个页面/入口触发了这个问题？现有源码里没有可核实的入口。"
    else:
        reasons.append("source_unverified")
        question = "能否提供可复现的具体入口（页面或命令）？当前源码证据不足。"
    if data.shared_consumers:
        reasons.append("shared_consumers_unknown_scope")
        question = "这个能力被哪些子应用或宿主复用？需要先确认影响范围。"
    # 有缺口才补查：影响范围未知、跨物理仓，或压根没定位到入口（还要再去搜）。
    needs_agent2 = (
        data.skill_must_investigate
        or bool(data.shared_consumers)
        or len(_physical_repos(data)) > 1
        or not data.located
    )
    if needs_agent2:
        reasons.append("needs_agent2_followup")
    if data.architecture is not None and "profile-unknown" in (
        getattr(data.architecture, "gaps", None) or []
    ):
        reasons.append("profile_unknown")
        unknowns.append("cartographyProfile 未知，边界按通用规则核查")
    return _route(
        data, reasons, unknowns, level="L2", next_action="investigate",
        readiness="ready", needs_agent2=needs_agent2, question=question,
        change_risk="medium",
    )


def _hard_block(
    data: RouteInput, reasons: list[str], unknowns: list[str]
) -> Optional[AdaptiveRoute]:
    """关口一：先判断能推进什么。阻断与权限各自独立记录。"""
    ticket = data.ticket
    pool = str(ticket.pool)
    if pool in HARD_BLOCK_POOLS:
        reasons.append("excluded_by_pool")
        return _route(data, reasons, unknowns, level="unknown", next_action="stop",
                      readiness="ineligible", edit_hint=False)
    if ticket.duplicate is True:
        reasons.append("duplicate_defect")
        return _route(data, reasons, unknowns, level="unknown", next_action="stop",
                      readiness="ineligible", edit_hint=False)
    code = (ticket.reasonCode or "").lower()
    if "security" in code or "security" in (ticket.reasonDetail or "").lower():
        reasons.append("security_hold")
        return _route(data, reasons, unknowns, level="unknown", next_action="stop",
                      readiness="ineligible", edit_hint=False, change_risk="unknown")
    if not data.authorized:
        reasons.append("not_authorized")
        return _route(data, reasons, unknowns, level="unknown", next_action="ask",
                      readiness="ineligible", edit_hint=False,
                      question="当前授权范围不允许调查这张票，请确认授权。")
    missing = _input_gaps(ticket)
    if missing:
        reasons.append("input_missing")
        unknowns.extend(missing)
        return _route(data, reasons, unknowns, level="unknown", next_action="ask",
                      readiness="needs_information", question=_ask_for(missing))
    return None


def _input_gaps(ticket: BatchTicket) -> list[str]:
    gaps: list[str] = []
    if not (ticket.observed or "").strip():
        gaps.append("实际结果")
    if ticket.expectQuality in ("absent", "ambiguous") or not (ticket.expected or "").strip():
        gaps.append("可判定的期望")
    if not (ticket.steps or "").strip() and str(ticket.pool) == "needs_info":
        gaps.append("复现入口")
    return gaps


def _ask_for(gaps: Sequence[str]) -> str:
    return "请补充：" + "、".join(dict.fromkeys(gaps)) + "。"


def _confirmed_cross_boundary(data: RouteInput) -> list[str]:
    """只有真实引用构成的跨界证据才强制 L3。

    ``candidate_repos`` 必须是候选自带的 ``repoPath``（物理仓），不能拿路径首段
    当仓名——同一仓的 ``src/a`` 与 ``views/b`` 不是跨仓。
    """
    reasons: list[str] = []
    boundaries = {b for b in data.cross_boundary if b}
    if boundaries & CROSS_BOUNDARY_BOUNDARIES:
        reasons.append("cross_process_evidence")
    # 候选散落在多个物理仓只是"可能跨仓"：一侧强命中加异仓软候选不升 L3。
    # 只有两侧都有代码级证据，或多仓同时伴随协议/跨界信号才算已确认跨仓。
    strong = {("." if r in {"", "."} else r) for r in (str(x).strip().strip("/") for x in data.strong_repos)}
    if len(strong) > 1 or (len(_physical_repos(data)) > 1 and (data.protocol_change or boundaries)):
        reasons.append("cross_repo_evidence")
    if data.protocol_change:
        reasons.append("protocol_change")
    if data.competing_timing:
        reasons.append("competing_timing")
    if reasons:
        return reasons
    # 共享消费者单独出现时还只是"影响未知"，不构成强制 L3。
    return []


def _concrete_checks(data: RouteInput) -> tuple[str, ...]:
    """显式检查优先；否则只认票面可执行的人工复现（有步骤且有预期）。

    文件名不能说明验证动作、观察值和环境：不再用已定位入口自动拼检查。
    """
    if data.concrete_checks:
        return tuple(data.concrete_checks)
    ticket = data.ticket
    if (ticket.steps or "").strip() and (ticket.expected or "").strip():
        return (f"ticket-repro:{ticket.defectId}",)
    return ()


def _owner_known(data: RouteInput) -> bool:
    return bool(data.candidate_repos) and not data.owner_unknown


def _module_scope_known(data: RouteInput) -> bool:
    """每个候选都落在已知模块内，才谈得上"无共享消费者"。"""
    modules = getattr(data.architecture, "modules", None) or () if data.architecture is not None else ()
    if not modules or not data.candidate_paths:
        return False
    for path in data.candidate_paths:
        norm = str(path).replace("\\", "/").lstrip("./")
        if not any(_module_covers(module, norm) for module in modules):
            return False
    return True


def _module_covers(module: Any, norm: str) -> bool:
    mod_path = str(getattr(module, "path", "") or ".").replace("\\", "/").strip("/")
    return mod_path in {"", "."} or norm == mod_path or norm.startswith(mod_path + "/")


def _local_fast_check(data: RouteInput) -> bool:
    """L1 条件：入口已由源码对应、归属已知且单一、模块范围已知且无共享、有具体检查。"""
    if data.skill_force_l2 or data.skill_must_investigate:
        return False
    if not data.located:
        return False
    if not _owner_known(data) or len(_physical_repos(data)) > 1:
        return False
    if not _module_scope_known(data):
        return False
    if data.shared_consumers:
        return False
    if not data.candidate_paths:
        return False
    # 多个候选（哪怕同目录）意味着还有竞争入口，不满足"入口已由源码对应"。
    if len(set(data.candidate_paths)) > 1:
        return False
    if data.localization_stop not in {None, "found"}:
        return False
    if not _concrete_checks(data):
        return False
    if data.architecture is not None:
        gaps = set(getattr(data.architecture, "gaps", None) or ())
        if gaps & {"profile-unknown", "boundaries-unverified"}:
            return False
    return True


def _physical_repos(data: RouteInput) -> set[str]:
    """物理仓集合：只认显式 ``repo`` / 候选 ``repoPath``，缺省视为单仓。"""
    repos = {str(r).strip().strip("/") for r in (data.candidate_repos or ()) if str(r).strip()}
    if not repos:
        return {"."}
    return {("." if r in {"", "."} else r) for r in repos}


def _boundary_question(data: RouteInput, reasons: Sequence[str]) -> Optional[str]:
    if "protocol_change" in reasons:
        return "这次改动涉及协议/公共契约变化，需要两侧一起改吗？边界在哪一层？"
    if "cross_repo_evidence" in reasons:
        repos = "、".join(sorted(set(data.candidate_repos)))
        return f"改动跨了 {repos} 多个仓，请确认哪些仓在本次交付范围内。"
    if "competing_timing" in reasons:
        return "是否存在并发/时序竞争？需要确认触发顺序和设备侧行为。"
    return None


def _route(
    data: RouteInput,
    reasons: list[str],
    unknowns: Iterable[str],
    *,
    level: str,
    next_action: str,
    readiness: str,
    needs_agent2: bool = False,
    question: Optional[str] = None,
    change_risk: str = "unknown",
    edit_hint: bool = True,
) -> AdaptiveRoute:
    ticket = data.ticket
    decision = RouteDecision(
        defectId=ticket.defectId,
        revisionId=data.revision_id or ticket.revisionId,
        parentDecisionId=data.parent_decision_id,
        policyVersion=POLICY_VERSION,
        baselineFingerprint=data.baseline_fingerprint or "unrecorded",
        level=level,  # type: ignore[arg-type]
        nextAction=next_action,  # type: ignore[arg-type]
        readiness=readiness,  # type: ignore[arg-type]
        changeRisk=change_risk,  # type: ignore[arg-type]
        verification=_verification(data.verification),
        reasonCodes=list(dict.fromkeys(reasons)),
        evidenceRefs=list(dict.fromkeys(_evidence_refs(data))),
        unknowns=list(dict.fromkeys(unknowns)),
        remainingAnalysisTurns=data.remaining_analysis_turns,
    )
    return AdaptiveRoute(
        decision=decision,
        needs_agent2=needs_agent2 and not data.readonly,
        question=question,
        complexity=observe_complexity(data),
    )


def _verification(value: str) -> str:
    return value if value in {"available", "partial", "unavailable", "unknown"} else "unknown"


def _evidence_refs(data: RouteInput) -> list[str]:
    """引用要能落到可定位对象上；候选路径本身就是引用。"""
    refs: list[str] = []
    for path in data.candidate_paths:
        refs.append(f"candidate:{path}")
    match = data.match
    if match is not None:
        for index, fact in enumerate(match.facts or ()):
            refs.append(f"{match.defectId}:fact[{index}]")
        for candidate in match.candidates or ():
            where = f"{candidate.repoPath or '.'}/{candidate.path}".strip("/")
            refs.append(f"{match.defectId}:candidate:{where}")
        for question in match.openQuestions or ():
            refs.append(f"{match.defectId}:question:{question[:80]}")
    return refs


def observe_complexity(data: RouteInput) -> dict[str, str]:
    """设计 §4.2 的六维观察值。缺失记 ``unknown``，不补零、不调模型。"""
    dims: dict[str, str] = {}
    # 定位
    if data.located and len(set(data.candidate_paths)) == 1:
        dims["localization"] = "0"
    elif data.located:
        dims["localization"] = "1"
    elif data.candidate_paths:
        dims["localization"] = "2"
    elif data.localization_stop in {"empty", "read_budget", "timeout"}:
        dims["localization"] = "3"
    else:
        dims["localization"] = "unknown"
    dims["callScope"] = "unknown"
    if data.cross_boundary or data.competing_timing or data.protocol_change:
        dims["callScope"] = "3"
    elif data.shared_consumers:
        dims["callScope"] = "2"
    dims["rootCause"] = "unknown"
    if data.protocol_change or data.competing_timing:
        dims["rootCause"] = "3"
    elif len(set(data.candidate_paths)) > 1:
        dims["rootCause"] = "2"
    dims["impact"] = "unknown"
    if data.protocol_change:
        dims["impact"] = "3"
    elif data.shared_consumers:
        dims["impact"] = "2"
    dims["external"] = "unknown"
    dims["verification"] = {
        "available": "0", "partial": "1", "unavailable": "3",
    }.get(data.verification, "unknown")
    return dims


def attach_route(match: Any, route: AdaptiveRoute) -> Any:
    """把决策写回 ``DefectCodeMatch.routeDecision``，供交接与报告追溯。

    走一次 ``model_validate``：契约里的"决策必须属于同一张票"校验必须真的跑，
    ``model_copy`` 不触发校验，会把张冠李戴的决策静默塞进去。
    """
    from bugfix_contracts.code_knowledge import DefectCodeMatch

    return DefectCodeMatch.model_validate({
        **match.model_dump(), "routeDecision": route.decision.model_dump(),
    })


def route_from_knowledge(
    *,
    ticket: BatchTicket,
    knowledge: Any,
    localization: Any = None,
    shared_signatures: Optional[set[tuple[str, ...]]] = None,
    known_repos: Sequence[str] = (),
    **kwargs: Any,
) -> AdaptiveRoute:
    """从已有产物组装输入：``code-knowledge`` + 轻量定位结果。

    路径、物理仓、强证据仓来自同一组逐票候选：有定位命中就全用定位命中，
    否则全用软匹配，不再路径取一套、仓取另一套。
    """
    match = next(
        (m for m in getattr(knowledge, "defectCodeMatches", ()) if m.defectId == ticket.defectId),
        None,
    )
    architecture = getattr(knowledge, "architecture", None)
    hits = [hit for hit in getattr(localization, "candidates", ()) or () if getattr(hit, "rel", "")]
    if hits:
        candidate_paths: tuple[str, ...] = tuple(hit.rel for hit in hits)
        candidate_repos = tuple(dict.fromkeys(_repo_id(getattr(hit, "repo", ".")) for hit in hits))
        strong_repos = tuple(dict.fromkeys(
            _repo_id(getattr(hit, "repo", ".")) for hit in hits
            if getattr(hit, "snippet", None) and not getattr(hit, "weak", False)
        ))
    else:
        soft = [c for c in (getattr(match, "candidates", ()) or ()) if _match_candidate_rel(c)]
        candidate_paths = tuple(_match_candidate_rel(c) for c in soft)
        candidate_repos = tuple(dict.fromkeys(_repo_id(getattr(c, "repoPath", ".")) for c in soft))
        strong_repos = ()
    known = {_repo_id(r) for r in known_repos}
    owner_unknown = len(known) > 1 and any(repo not in known for repo in candidate_repos)
    located = bool(getattr(localization, "located", False)) if localization is not None else False
    localization_stop = (
        getattr(localization, "stop_reason", None) if localization is not None else None
    )
    # 跨票同签名候选：降为未定位，避免噪声当唯一落点（可达性诊断 R1）。
    if shared_signatures is None:
        shared_signatures = _shared_candidate_signatures(getattr(knowledge, "defectCodeMatches", ()) or ())
    if candidate_paths and _path_signature(candidate_paths) in shared_signatures:
        located = False
        localization_stop = "shared_signature"
    shared, cross, protocol = _scope_from_architecture(architecture, candidate_paths)
    # 调用方可显式覆盖；否则用架构推导的共享/跨界信号填上（改动 10）。
    kwargs.setdefault("shared_consumers", shared)
    kwargs.setdefault("cross_boundary", cross)
    kwargs.setdefault("protocol_change", protocol)
    return decide_route(RouteInput(
        ticket=ticket,
        match=match,
        architecture=architecture,
        located=located,
        localization_stop=localization_stop,
        candidate_paths=candidate_paths,
        candidate_repos=candidate_repos,
        strong_repos=strong_repos,
        owner_unknown=owner_unknown,
        baseline_fingerprint=getattr(knowledge, "investigationProgress", {})
            .get("sharedBaseline", {}).get("fingerprint", "") if isinstance(
                getattr(knowledge, "investigationProgress", {}), dict) else "",
        **kwargs,
    ))


def _repo_id(value: Any) -> str:
    return str(value or ".").replace("\\", "/").strip().strip("/") or "."


def shared_signatures_from_localizations(results: Iterable[Any]) -> set[tuple[str, ...]]:
    """在定位命中集合上统计同签名（与 ``route_from_knowledge`` 判定用的是同一组候选）。"""
    counts: dict[tuple[str, ...], int] = {}
    for result in results:
        sig = _path_signature([
            getattr(hit, "rel", "") for hit in getattr(result, "candidates", ()) or ()
        ])
        if sig:
            counts[sig] = counts.get(sig, 0) + 1
    return {sig for sig, n in counts.items() if n >= SHARED_SIGNATURE_MIN_TICKETS}


def _match_candidate_rel(candidate: Any) -> str:
    path = str(getattr(candidate, "path", "") or "").replace("\\", "/").lstrip("./")
    repo = str(getattr(candidate, "repoPath", "") or ".").strip().strip("/") or "."
    if not path:
        return ""
    if repo in {"", "."}:
        return path
    return f"{repo}/{path}"


def _path_signature(paths: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted({
        str(path).replace("\\", "/").lstrip("./") for path in paths if path
    }))


def _shared_candidate_signatures(matches: Sequence[Any]) -> set[tuple[str, ...]]:
    """被至少 ``SHARED_SIGNATURE_MIN_TICKETS`` 张票共用的候选集指纹（含单候选）。"""
    counts: dict[tuple[str, ...], int] = {}
    for match in matches:
        paths = [
            _match_candidate_rel(c)
            for c in (getattr(match, "candidates", None) or ())
        ]
        sig = _path_signature(paths)
        if not sig:
            continue
        counts[sig] = counts.get(sig, 0) + 1
    return {sig for sig, n in counts.items() if n >= SHARED_SIGNATURE_MIN_TICKETS}


def _scope_from_architecture(
    architecture: Any, candidate_paths: Sequence[str]
) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    """从 architecture.modules 推导共享模块与跨界边界（只认命中候选的模块）。

    ``consumer`` 是归属/路由信息（宿主、preload），**不是**「这段代码被多方复用」。
    共享只认模块自身 ``shared`` / ``boundary==shared`` / ``role∈{shared_kernel,mixin}``。
    """
    if architecture is None or not candidate_paths:
        return (), (), False
    shared: list[str] = []
    cross: list[str] = []
    protocol = False
    modules = getattr(architecture, "modules", None) or ()
    for path in candidate_paths:
        norm = str(path).replace("\\", "/").lstrip("./")
        for module in modules:
            mod_path = str(getattr(module, "path", "") or ".").replace("\\", "/").strip("/")
            if mod_path not in {"", "."}:
                if not (norm == mod_path or norm.startswith(mod_path.rstrip("/") + "/")):
                    continue
            boundary = getattr(module, "boundary", None) or ""
            role = getattr(module, "role", None) or ""
            mod_id = str(getattr(module, "id", "") or mod_path or role or "module")
            if getattr(module, "shared", None) or boundary == "shared" or role in {
                "shared_kernel", "mixin",
            }:
                shared.append(mod_id)
            if boundary in CROSS_BOUNDARY_BOUNDARIES or role in {
                "ipc_domain", "external_node", "external-node",
            }:
                cross.append(str(boundary or role))
            if role in PROTOCOL_CODES or boundary in PROTOCOL_CODES:
                protocol = True
    return (
        tuple(dict.fromkeys(shared)),
        tuple(dict.fromkeys(cross)),
        protocol,
    )
