"""LangGraph 父图：Agent-2 → Agent-3 + 显式校验门禁。

Agent-1（defect-batch 准备）在图外：由 ``prepare-batch`` / ``defect-batch-prepare``
skill + Claude Code 产出，调用方必须把已校验的 ``defect_batch`` 写入初始 state。

拓扑（静态边 + validate_* 节点用 Command 路由）::

    START
      │
      ▼
    validate_batch  ──Command──►  agent2 | END
                                     │
                                     ▼
                               validate_knowledge ──► agent3 | END
                                                         │
                                                         ▼
                                                   validate_report ──► END

职责分工
--------
- ``validate_batch``：入口硬门禁（要求已有 defect-batch），再进 Agent-2。
- ``agent2`` / ``agent3``：调用各段 ``run_*``，把产物 dict 写入 state。
- ``validate_*``：Pydantic 硬门禁、可选落盘，用 ``Command(goto=...)`` 决定下一跳。
- Agent 节点挂 ``RetryPolicy``：仅重试瞬时 I/O / SDK 失败；schema 与
  ``ValueError`` / ``TypeError`` 不重试。

可注入的 ``agent2`` / ``agent3`` 在 compile 时闭包捕获，避免把不可序列化
callable 放进 checkpoint state。
"""

from __future__ import annotations

from typing import Any, Callable, Literal, Optional, Sequence

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, RetryPolicy

from pathlib import Path

from bugfix_platform.agents.analyst.attempt_store import store_lock
from bugfix_platform.agents.analyst.report_store import publish_analysis_report
from bugfix_platform.agents.analyst import run_analyst
from bugfix_platform.agents.cartographer import run_cartographer
from bugfix_platform.workflow.routing import plan_routes, routing_mode_from_env
from bugfix_contracts import CodeKnowledge
from bugfix_platform.workflow.gates import (
    ArtifactValidationError,
    require_analysis_report,
    require_code_knowledge,
    require_defect_batch,
)
from bugfix_platform.workflow.persist import default_artifact_dir, persist_artifact
from bugfix_platform.workflow.state import ThreeAgentState

CartographerFn = Callable[..., CodeKnowledge]
AnalystFn = Callable[..., Any]

# 瞬时失败（I/O、SDK 子进程）短重试；schema / 业务错误绝不空转。
_AGENT_RETRY = RetryPolicy(
    max_attempts=2,
    initial_interval=0.5,
    backoff_factor=2.0,
    retry_on=lambda exc: not isinstance(exc, (ArtifactValidationError, ValueError, TypeError)),
)


def create_three_agent_graph(
    *,
    agent2: Optional[CartographerFn] = None,
    agent3: Optional[AnalystFn] = None,
    checkpointer: Any = None,
    retry_policy: Optional[RetryPolicy | Sequence[RetryPolicy]] = _AGENT_RETRY,
):
    """编译父级 StateGraph（仅 Agent-2 / Agent-3）。

    Parameters
    ----------
    agent2 / agent3:
        单测可注入的桩；默认走真实 cartographer / analyst。
    checkpointer:
        如 ``InMemorySaver()``，用于按 thread 持久化。LangGraph Server 部署时
        不要挂本地 saver（见 ``langgraph_app.py``）。
    retry_policy:
        挂在 agent2/3 上；validate_* 门禁不做重试。
    """
    cartographer = agent2 or run_cartographer
    analyst = agent3 or run_analyst

    # ----- 入口门禁：要求图外 Agent-1 已产出 defect-batch -----
    def validate_batch(
        state: ThreeAgentState,
    ) -> Command[Literal["agent2", "__end__"]]:
        if not state.get("ok", True):
            return Command(goto=END)
        try:
            batch = require_defect_batch(state.get("defect_batch"))
        except ArtifactValidationError as err:
            return Command(
                update={"ok": False, "stage": "agent2", "error": _err_message(err)},
                goto=END,
            )

        dumped = batch.model_dump()
        artifact_dir = state.get("artifact_dir") or str(default_artifact_dir(state["work_dir"]))
        persist_artifact(artifact_dir, "defect-batch.json", dumped)

        mismatches = [
            f"{name}={supplied!r} does not match defect-batch {field}={expected!r}"
            for name, field, supplied, expected in (
                ("product_line", "productLine", state.get("product_line"), batch.productLine),
                ("posture", "posture", state.get("posture"), batch.posture),
            )
            if supplied is not None and supplied != expected
        ]
        if mismatches:
            return Command(
                update={
                    "defect_batch": dumped,
                    "artifact_dir": artifact_dir,
                    "ok": False,
                    "stage": "agent2",
                    "error": ". ".join(mismatches),
                },
                goto=END,
            )

        both_skip = bool(state.get("skip_agent2")) and bool(state.get("skip_agent3"))
        if both_skip:
            # 调试路径：只校验 ingress batch，不跑 2/3。
            return Command(
                update={
                    "defect_batch": dumped,
                    "artifact_dir": artifact_dir,
                    "ok": True,
                    "stage": "done",
                    "error": None,
                },
                goto=END,
            )
        # 单独 skip_agent2 已在 run_three_agent_workflow 拒绝；此处 END 为兜底。
        if state.get("skip_agent2"):
            return Command(
                update={
                    "defect_batch": dumped,
                    "artifact_dir": artifact_dir,
                    "ok": False,
                    "stage": "agent2",
                    "error": (
                        "skip_agent2 without skip_agent3 is unsupported "
                        "(Agent-3 needs code-knowledge)"
                    ),
                },
                goto=END,
            )
        return Command(
            update={
                "defect_batch": dumped,
                "artifact_dir": artifact_dir,
                "ok": True,
                "stage": "agent2",
                "error": None,
            },
            goto="agent2",
        )

    # ----- Agent-2：仓型探测 + 软路径匹配 → code-knowledge -----
    def agent2_node(state: ThreeAgentState) -> dict[str, Any]:
        try:
            batch = require_defect_batch(state["defect_batch"])
        except ArtifactValidationError as err:
            return {"ok": False, "stage": "agent2", "error": _err_message(err)}
        call_kwargs: dict[str, Any] = {
            "work_dir": state["work_dir"],
            "defect_batch": batch,
        }
        if state.get("cartography_mode"):
            call_kwargs["cartography_mode"] = state["cartography_mode"]
        if state.get("extra_skill_dirs"):
            call_kwargs["extra_skill_dirs"] = state["extra_skill_dirs"]
        if state.get("cartography_profile"):
            call_kwargs["cartography_profile"] = state["cartography_profile"]
        if state.get("project_integrations"):
            call_kwargs["project_integrations"] = True
        if state.get("artifact_dir"):
            call_kwargs["artifact_dir"] = state["artifact_dir"]
        if state.get("resume_dir"):
            call_kwargs["resume_dir"] = state["resume_dir"]
        if state.get("ticket_ids"):
            call_kwargs["ticket_ids"] = state["ticket_ids"]
        plan = None
        mode = routing_mode_from_env(state.get("routing_mode"))
        if mode != "off":
            plan, call_kwargs = _plan_and_route(batch, call_kwargs, mode)
        knowledge = cartographer(**call_kwargs)
        if plan is not None:
            knowledge = _record_routing(knowledge, plan)
        # 未预期异常向上抛，交给 RetryPolicy；出口 schema 由 validate_knowledge 把关。
        raw = knowledge.model_dump() if hasattr(knowledge, "model_dump") else knowledge
        return {
            "code_knowledge": raw,
            "ok": True,
            "stage": "agent2",
            "error": None,
        }

    # ----- 门禁：code-knowledge schema，并路由到 Agent-3 或 END -----
    def validate_knowledge(
        state: ThreeAgentState,
    ) -> Command[Literal["agent3", "__end__"]]:
        if not state.get("ok", True):
            return Command(goto=END)
        try:
            validated = require_code_knowledge(state.get("code_knowledge"))
        except ArtifactValidationError as err:
            return Command(
                update={"ok": False, "stage": "agent2", "error": _err_message(err)},
                goto=END,
            )

        dumped = validated.model_dump()
        from bugfix_contracts.routing import stamp_reader_version

        # 嵌套 defectCodeMatches[].routeDecision 也要抬最低读取版本。
        stamp_reader_version(dumped)
        persist_artifact(state.get("artifact_dir"), "code-knowledge.json", dumped)

        if state.get("skip_agent3"):
            return Command(
                update={
                    "code_knowledge": dumped,
                    "ok": True,
                    "stage": "done",
                    "error": None,
                },
                goto=END,
            )
        return Command(
            update={
                "code_knowledge": dumped,
                "ok": True,
                "stage": "agent2",
                "error": None,
            },
            goto="agent3",
        )

    # ----- Agent-3：按票路由 + 可选 analyze → analysis-report -----
    def agent3_node(state: ThreeAgentState) -> dict[str, Any]:
        knowledge_raw = state.get("code_knowledge")
        if knowledge_raw is None:
            return {
                "ok": False,
                "stage": "agent3",
                "error": "code-knowledge required for Agent-3",
            }
        try:
            batch = require_defect_batch(state["defect_batch"])
            knowledge = require_code_knowledge(knowledge_raw)
        except ArtifactValidationError as err:
            return {"ok": False, "stage": "agent3", "error": _err_message(err)}
        call_kwargs: dict[str, Any] = {
            "work_dir": state["work_dir"],
            "defect_batch": batch,
            "code_knowledge": knowledge,
            "open_mr": bool(state.get("open_mr")),
            "apply_fix": bool(state.get("apply_fix")),
        }
        if state.get("analyze_mode"):
            call_kwargs["analyze_mode"] = state["analyze_mode"]
        if "agent3_max_turns" in state:
            call_kwargs["agent3_max_turns"] = state["agent3_max_turns"]
        if state.get("agent3_mcp_tools"):
            call_kwargs["agent3_mcp_tools"] = state["agent3_mcp_tools"]
        if state.get("project_integrations"):
            call_kwargs["project_integrations"] = True
        if state.get("repair_skill_path"):
            call_kwargs["repair_skill_path"] = state["repair_skill_path"]
        if state.get("extra_skill_dirs"):
            call_kwargs["extra_skill_dirs"] = state["extra_skill_dirs"]
        if state.get("artifact_dir"):
            call_kwargs["artifact_dir"] = state["artifact_dir"]
        if state.get("ticket_ids"):
            call_kwargs["ticket_ids"] = state["ticket_ids"]
        if routing_mode_from_env(state.get("routing_mode")) != "off":
            # 新模式下每票落盘即发布汇总：L1 的结果不必等 L3 长调查结束。
            call_kwargs["publish_each"] = True
        artifact_dir = state.get("artifact_dir")
        if artifact_dir and agent3 is None:
            root = Path(artifact_dir)
            with store_lock(root):
                report = analyst(**call_kwargs, already_locked=True)
                publish_analysis_report(root, report, already_locked=True)
        else:
            report = analyst(**call_kwargs)
        # 未预期异常向上抛，交给 RetryPolicy。
        raw = report.model_dump() if hasattr(report, "model_dump") else report
        update: dict[str, Any] = {
            "analysis_report": raw,
            "ok": True,
            "stage": "agent3",
            "error": None,
        }
        mode = routing_mode_from_env(state.get("routing_mode"))
        if mode != "off":
            # 记录实际用的模式与策略版本：事后能认出这批是哪种调度跑出来的。
            update["routing_mode"] = mode
        return update

    # ----- 门禁：analysis-report schema，并标记 stage=done -----
    def validate_report(
        state: ThreeAgentState,
    ) -> Command[Literal["__end__"]]:
        if not state.get("ok", True):
            return Command(goto=END)
        try:
            validated = require_analysis_report(state.get("analysis_report"))
        except ArtifactValidationError as err:
            return Command(
                update={"ok": False, "stage": "agent3", "error": _err_message(err)},
                goto=END,
            )
        dumped = validated.model_dump()
        if agent3 is not None and (artifact_dir := state.get("artifact_dir")):
            publish_analysis_report(Path(artifact_dir), validated)
        return Command(
            update={
                "analysis_report": dumped,
                "ok": True,
                "stage": "done",
                "error": None,
            },
            goto=END,
        )

    builder = StateGraph(ThreeAgentState)
    builder.add_node("validate_batch", validate_batch)
    builder.add_node("agent2", agent2_node, retry_policy=retry_policy)
    builder.add_node("validate_knowledge", validate_knowledge)
    builder.add_node("agent3", agent3_node, retry_policy=retry_policy)
    builder.add_node("validate_report", validate_report)

    # 入口直接校验已有 defect-batch；validate_* 用 Command 选择下一跳。
    builder.add_edge(START, "validate_batch")
    builder.add_edge("agent2", "validate_knowledge")
    builder.add_edge("agent3", "validate_report")
    return builder.compile(checkpointer=checkpointer)


def _plan_and_route(
    batch: Any, call_kwargs: dict[str, Any], mode: str
) -> tuple[Any, dict[str, Any]]:
    """先建共享基线 → 逐票分级 → 把结论交给 Agent-2；整批只建一次基线。"""
    from bugfix_platform.agents.cartographer.run import build_shared_baseline, baseline_knowledge
    from bugfix_platform.agents.cartographer.shared import match_selected, select_tickets

    shared = build_shared_baseline(
        work_dir=call_kwargs["work_dir"],
        defect_batch=batch,
        cartography_profile=call_kwargs.get("cartography_profile"),
        extra_skill_dirs=call_kwargs.get("extra_skill_dirs"),
        init_codegraph=False,
    )
    selected = select_tickets(batch, call_kwargs.get("ticket_ids"))
    baseline = baseline_knowledge(shared, matches=match_selected(shared, selected))
    plan = plan_routes(
        shared=shared, knowledge=baseline, defect_batch=batch, mode=mode,
        ticket_ids=call_kwargs.get("ticket_ids"),
    )
    shared = _ensure_codegraph_for_investigation(shared, plan)
    routed = dict(call_kwargs)
    routed["shared_baseline"] = shared
    # 只有 adaptive 才把等级注入执行参数。shadow 只旁观：调查集合与 off 相同。
    if plan.routes and plan.mode == "adaptive":
        routed["routes"] = plan.routes
        routed["probe_evidence"] = plan.probe_evidence
        routed["needs_agent2"] = plan.needs_agent2
    return plan, routed


def _ensure_codegraph_for_investigation(shared: Any, plan: Any) -> Any:
    """分级只消费已就绪索引；确有票要进调查时才允许冷初始化。"""
    import time
    from dataclasses import replace

    from bugfix_platform.sdk.codegraph import ensure_codegraph

    if shared.cg_status.ready or shared.cg_status.disabled:
        return shared
    if plan.mode == "adaptive" and plan.needs_agent2 and not any(plan.needs_agent2.values()):
        return shared
    started = time.monotonic()
    status = ensure_codegraph(shared.work_dir, shared.repo_roots)
    timings = dict(shared.timings)
    timings["codegraphColdStart"] = round(time.monotonic() - started, 3)
    return replace(shared, cg_status=status, timings=timings)


def _record_routing(knowledge: Any, plan: Any) -> Any:
    """把分级结论写回进度段；adaptive 才写匹配上的 routeDecision 并交接。

    shadow 的拟议等级只进 ``investigationProgress.routing``，不驱动调度、
    快速路径或跳过调查，保证与同版本 off 的实际动作等价。
    """
    payload = plan.as_progress()
    if not payload:
        return knowledge
    from bugfix_platform.agents.analyst.adaptive_route import attach_route
    from bugfix_platform.agents.cartographer.investigation import mark_handoff

    matches = list(getattr(knowledge, "defectCodeMatches", ()) or ())
    if plan.mode == "adaptive":
        delegated = [key for key, needed in plan.needs_agent2.items() if not needed]
        if delegated:
            knowledge = mark_handoff(
                knowledge, delegated=delegated, evidence=plan.probe_evidence,
            )
            matches = list(getattr(knowledge, "defectCodeMatches", ()) or ())
        updated = []
        for match in matches:
            decision = plan.decisions.get(match.defectId)
            updated.append(
                attach_route(match, _RouteLike(decision)) if decision is not None else match
            )
        matches = updated
    progress = dict(getattr(knowledge, "investigationProgress", {}) or {})
    payload["localizeSeconds"] = plan.timings.get("localize", 0.0)
    progress["routing"] = payload
    return knowledge.model_copy(update={
        "defectCodeMatches": matches, "investigationProgress": progress,
    })


class _RouteLike:
    """``attach_route`` 只用到 ``.decision``；分级已定，不需要再包一层。"""

    __slots__ = ("decision",)

    def __init__(self, decision: Any) -> None:
        self.decision = decision


def _err_message(err: BaseException) -> str:
    if isinstance(err, ArtifactValidationError):
        return str(err)
    return str(err)


# 默认编译图（无注入桩 / 无 checkpointer）。
# 一次性 CLI/库调用优先用它；需要 checkpointer 或 agent 桩时再 rebuild。
default_three_agent_graph = create_three_agent_graph()
