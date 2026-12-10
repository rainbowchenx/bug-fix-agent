"""按票分级：先看证据，再决定要不要发模型。

三件事在同一层组合（跨 Agent 组合只允许发生在 ``workflow``）：

1. Agent-2 的共享基线（建图 / 文件表 / 匹配）——只做一次；
2. Agent-2 的轻量定位（任务 08）——零模型、零建图，只读文件；
3. Agent-3 的分级决策（任务 06）——只给调查等级，不给编辑授权。

模式：

* ``off``：整段不跑，行为与接线前逐字节一致。
* ``shadow``：算出来、记下来，但**仍然全部进模型调查**。用来在真实仓上比对
  "分级说不用查"和"模型查出来的"是否一致，不改变任何产出。
* ``adaptive``：L1 不发模型（带交接证据），L2 证据充分时直接交接、有缺口才补查，
  L3 照常进组。

分级结果只影响"要不要调查"，不影响能否编辑：编辑资格仍由
``analyst/evidence.py`` 判。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

ROUTING_MODES = ("off", "shadow", "adaptive")
DEFAULT_ROUTING_MODE = "off"


@dataclass(frozen=True)
class RoutingPlan:
    """一次批次的分级结果。空即不写：``off`` 时全部为空。"""

    mode: str = DEFAULT_ROUTING_MODE
    routes: dict[str, str] = field(default_factory=dict)
    needs_agent2: dict[str, bool] = field(default_factory=dict)
    probe_evidence: dict[str, Any] = field(default_factory=dict)
    decisions: dict[str, Any] = field(default_factory=dict)
    """``defectId -> RouteDecision``（契约模型，可直接写回匹配记录）。"""
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def distribution(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for level in self.routes.values():
            counts[level] = counts.get(level, 0) + 1
        return counts

    def as_progress(self) -> dict[str, Any]:
        """写进 ``investigationProgress.routing`` 的形态（空即不写）。"""
        if self.mode == "off" or not self.routes:
            return {}
        return {
            "mode": self.mode,
            "policyVersion": next(
                (d.policyVersion for d in self.decisions.values()), ""
            ),
            "distribution": self.distribution,
            "delegated": sorted(k for k, v in self.needs_agent2.items() if not v),
            "decisions": {
                key: {
                    "level": decision.level,
                    "nextAction": decision.nextAction,
                    "readiness": decision.readiness,
                    "reasonCodes": list(decision.reasonCodes),
                }
                for key, decision in self.decisions.items()
            },
        }


def routing_mode_from_env(mode: Optional[str] = None) -> str:
    """显式入参 > 环境变量 > ``off``。"""
    import os

    value = (mode or os.environ.get("BUGFIX_ROUTING_MODE") or "").strip().lower()
    return value if value in ROUTING_MODES else DEFAULT_ROUTING_MODE


def plan_routes(
    *,
    shared: Any,
    knowledge: Any,
    defect_batch: Any,
    mode: Optional[str] = None,
    ticket_ids: Optional[Sequence[str]] = None,
) -> RoutingPlan:
    """对选中的票逐票分级。

    Args:
        shared: ``SharedBaseline``（复用文件表，不再走盘）。
        knowledge: 共享基线产出的 ``CodeKnowledge``（已含软匹配与架构）。
        defect_batch: 批次。
        mode: ``off`` / ``shadow`` / ``adaptive``；``None`` 时看环境变量。
        ticket_ids: 只对给定票分级；缺省为批次全部。

    Returns:
        ``RoutingPlan``；``off`` 时返回空计划，调用方行为不变。
    """
    import time

    from bugfix_platform.agents.analyst.adaptive_route import (
        POLICY_VERSION,
        route_from_knowledge,
        shared_signatures_from_localizations,
    )
    from bugfix_platform.agents.cartographer.localize import localize_ticket
    from bugfix_platform.sdk.skill_inject import (
        discover_analyze_skills,
        parse_skill_route_constraints,
    )

    resolved = routing_mode_from_env(mode)
    if resolved == "off":
        return RoutingPlan(mode=resolved)

    wanted = list(ticket_ids or [])
    tickets = [
        ticket for ticket in defect_batch.tickets
        if not wanted or ticket.defectId in wanted
    ]
    rooted = getattr(shared, "repo_roots", ()) or ()
    known_repos = tuple(str(getattr(root, "path", root) or ".") for root in rooted)
    skills = discover_analyze_skills(
        getattr(shared, "work_dir", ""),
        repo_roots=rooted,
        extra_dirs=getattr(shared, "extra_skill_dirs", None) or None,
    )
    started = time.monotonic()
    routes: dict[str, str] = {}
    needs: dict[str, bool] = {}
    evidence: dict[str, Any] = {}
    decisions: dict[str, Any] = {}
    hits = {
        ticket.defectId: localize_ticket(
            ticket,
            work_dir=getattr(shared, "work_dir", ""),
            repo_roots=rooted,
            files_by_root=getattr(shared, "files_by_root", None),
            architecture=getattr(knowledge, "architecture", None),
        )
        for ticket in tickets
    }
    # 同签名在实际用于判定的定位集合上一次算好，不按软匹配、也不逐票重扫全批。
    signatures = shared_signatures_from_localizations(hits.values())
    for ticket in tickets:
        hit = hits[ticket.defectId]
        ticket_repos = tuple(dict.fromkeys(
            (candidate.repo.strip("/") or ".") for candidate in hit.candidates
        ))
        constraints = parse_skill_route_constraints(skills, repos=ticket_repos)
        route = route_from_knowledge(
            ticket=ticket,
            knowledge=knowledge,
            localization=hit,
            shared_signatures=signatures,
            known_repos=known_repos,
            skill_force_l2=bool(constraints.get("skill_force_l2")),
            skill_must_investigate=bool(constraints.get("skill_must_investigate")),
            concrete_checks=tuple(constraints.get("concrete_checks") or ()),
        )
        level = route.level
        routes[ticket.defectId] = level
        # shadow：结论照记，但仍然全部交给模型复核。
        needs[ticket.defectId] = True if resolved == "shadow" else bool(route.needs_agent2)
        evidence[ticket.defectId] = {
            "scopes": list(hit.scopes),
            "stop": hit.stop_reason,
            "located": hit.located,
            "reads": hit.reads,
            "candidates": [candidate.as_candidate() for candidate in hit.candidates[:5]],
            "alternatives": list(hit.alternatives),
            "skillConstraints": {
                "applied": list(constraints.get("applied") or ()),
                "forbidL1": bool(constraints.get("skill_force_l2")),
                "mustInvestigate": bool(constraints.get("skill_must_investigate")),
                "checks": list(constraints.get("concrete_checks") or ()),
                "pendingOwner": list(constraints.get("pending_owner") or ()),
            },
        }
        decisions[ticket.defectId] = route.decision
    elapsed = time.monotonic() - started
    return RoutingPlan(
        mode=resolved,
        routes=routes,
        needs_agent2=needs,
        probe_evidence={
            "policyVersion": POLICY_VERSION,
            "mode": resolved,
            "evidence": evidence,
        },
        decisions=decisions,
        timings={"localize": round(elapsed, 3)},
    )
