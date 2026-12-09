"""调用父级 LangGraph，并把终态映射为 ``ThreeAgentWorkflowResult``。

调用路径
--------
1. **快路径**（默认）：``default_three_agent_graph.invoke(initial)`` —
   无 checkpointer、不流式。
2. **可观测 / 可恢复路径**：传入 ``on_update``、``thread_id`` 或显式
   ``checkpointer`` 时，用 ``stream_mode="values"`` 流式输出，供 HTTP
   刷新 ``stage``，崩溃时也能带回部分产物。

预检（必须有 defect-batch、禁止单独 skip_agent2）在进图前完成，非法请求不会
创建 checkpoint 线程。Agent-1 不在本图内。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal, Optional, Sequence

from bugfix_contracts.defect_batch import DefectBatchInput, load_defect_batch
from bugfix_contracts import (
    AnalysisReport,
    CodeKnowledge,
    DefectBatch,
)
from bugfix_platform.sdk.fix import apply_fix_from_env
from bugfix_platform.workflow.gates import ArtifactValidationError
from bugfix_platform.workflow.graph import (
    AnalystFn,
    CartographerFn,
    create_three_agent_graph,
    default_three_agent_graph,
)
from bugfix_platform.workflow.persist import default_artifact_dir, persist_artifact
from bugfix_platform.workflow.state import ThreeAgentState

if TYPE_CHECKING:
    from bugfix_platform.workflow.resume import ResumeRound

WorkflowUpdateFn = Callable[[dict[str, Any]], None]
"""每帧流式 state 快照的回调（stream_mode=values）。"""



@dataclass
class WorkflowArtifacts:
    """跨 Agent JSON 产物的类型化副本（允许部分缺失）。"""

    defect_batch: Optional[DefectBatch] = None
    code_knowledge: Optional[CodeKnowledge] = None
    analysis_report: Optional[AnalysisReport] = None
    resume_round: Optional[ResumeRound] = None


@dataclass
class ThreeAgentWorkflowResult:
    """面向库 / CLI / HTTP 的运行结果。

    仅当 ``stage == "done"`` 且 state ``ok`` 为 True 时 ``ok`` 才为 True——
    成功的「只校验 defect-batch」双 skip 路径同样会把 ``stage`` 设为 ``done``。
    """

    ok: bool
    stage: Literal["agent2", "agent3", "done"]
    artifacts: WorkflowArtifacts = field(default_factory=WorkflowArtifacts)
    error: Optional[str] = None
    artifact_dir: Optional[str] = None




def run_three_agent_workflow(
    *,
    work_dir: str | Path,
    defect_batch: DefectBatchInput,
    product_line: str | None = None,
    posture: Literal["alpha", "beta"] | None = None,
    open_mr: bool = False,
    apply_fix: Optional[bool] = None,
    skip_agent2: bool = False,
    skip_agent3: bool = False,
    analyze_mode: Optional[Literal["heuristic", "sdk"]] = None,
    agent3_max_turns: int | None = None,
    cartography_mode: Optional[Literal["heuristic", "sdk"]] = None,
    routing_mode: Optional[Literal["off", "shadow", "adaptive"]] = None,
    followup_rounds: Optional[int] = None,
    cartography_profile: Optional[
        Literal["electron_node", "micro_frontend", "device_web", "unknown"]
    ] = None,
    extra_skill_dirs: Optional[Sequence[str | Path]] = None,
    agent3_mcp_tools: Sequence[str] = (),
    project_integrations: bool = False,
    repair_skill_path: str | Path | None = None,
    agent2: Optional[CartographerFn] = None,
    agent3: Optional[AnalystFn] = None,
    artifact_dir: Optional[str | Path] = None,
    resume_dir: Optional[str | Path] = None,
    ticket_ids: Optional[Sequence[str]] = None,
    thread_id: Optional[str] = None,
    checkpointer: Any = None,
    on_update: Optional[WorkflowUpdateFn] = None,
) -> ThreeAgentWorkflowResult:
    """父编排入口：校验 defect-batch → Agent-2 → Agent-3。

    - ``defect_batch``：图外 Agent-1 产物（路径 / dict / ``DefectBatch``）。
    - ``product_line`` / ``posture``：可选的批次一致性校验，分析使用批次里的值。
    - ``cartography_profile``：Agent-2 仓型（调用方给定，不探测）。
    - ``routing_mode``：按票分级（``off`` 默认；``shadow`` 只算只记；``adaptive``
      让 L1 不发模型、L2 只在有缺口时补查）。
    - ``followup_rounds``：分级补查往返次数上限（默认 0 = 不补查；1 表示按报告里
      的请求再问 Agent-2 一次）。
    - ``extra_skill_dirs``：Agent-2/3 额外 overlay skill 根目录（两边共用，overlay 优先）。
    - ``artifact_dir``：每个门禁成功后渐进写 JSON。
    - ``thread_id`` / ``checkpointer``：持久化执行（仅给 ``thread_id`` 时
      默认挂 ``InMemorySaver``）。
    - ``on_update``：每帧流式 state（供 HTTP 刷新 stage）。
    """
    # --- 预检（不过图，直接失败关闭） ---
    try:
        batch = load_defect_batch(defect_batch)
    except Exception as err:  # noqa: BLE001
        return ThreeAgentWorkflowResult(
            ok=False,
            stage="agent2",
            error=f"invalid defect-batch: {err}",
        )

    want_fix = apply_fix_from_env(apply_fix)
    if open_mr and not want_fix:
        persist_artifact(str(artifact_dir) if artifact_dir else None, "defect-batch.json", batch.model_dump())
        return ThreeAgentWorkflowResult(
            ok=False,
            stage="agent3",
            artifacts=WorkflowArtifacts(defect_batch=batch),
            error="open_mr requires apply_fix (--apply-fix / BUGFIX_APPLY_FIX)",
        )

    if skip_agent2 and not skip_agent3:
        persist_artifact(str(artifact_dir) if artifact_dir else None, "defect-batch.json", batch.model_dump())
        return ThreeAgentWorkflowResult(
            ok=False,
            stage="agent2",
            artifacts=WorkflowArtifacts(defect_batch=batch),
            error="skip_agent2 without skip_agent3 is unsupported (Agent-3 needs code-knowledge)",
        )

    # --- 组装初始 LangGraph state（保持 JSON 友好） ---
    initial: ThreeAgentState = {
        "work_dir": str(work_dir),
        "product_line": product_line,
        "posture": posture,
        "open_mr": open_mr,
        "apply_fix": want_fix,
        "skip_agent2": skip_agent2,
        "skip_agent3": skip_agent3,
        "defect_batch": batch.model_dump(),
        "project_integrations": project_integrations,
        "repair_skill_path": str(repair_skill_path) if repair_skill_path is not None else None,
        "ok": True,
        "stage": "agent2",
        "error": None,
    }
    if analyze_mode is not None:
        initial["analyze_mode"] = analyze_mode
    if agent3_max_turns is not None:
        initial["agent3_max_turns"] = agent3_max_turns
    if cartography_mode is not None:
        initial["cartography_mode"] = cartography_mode
    if cartography_profile is not None:
        initial["cartography_profile"] = cartography_profile
    if routing_mode is not None:
        initial["routing_mode"] = routing_mode
    if extra_skill_dirs:
        initial["extra_skill_dirs"] = [str(p) for p in extra_skill_dirs]
    if agent3_mcp_tools:
        initial["agent3_mcp_tools"] = list(agent3_mcp_tools)
    if artifact_dir is None:
        artifact_dir = default_artifact_dir(work_dir)
    initial["artifact_dir"] = str(artifact_dir)
    if resume_dir is not None:
        initial["resume_dir"] = str(resume_dir)
    if ticket_ids:
        initial["ticket_ids"] = [str(x) for x in ticket_ids]

    # 有桩 / checkpointer / thread_id 时需要重新 compile。
    needs_custom = (
        agent2 is not None
        or agent3 is not None
        or checkpointer is not None
        or thread_id is not None
    )
    resolved_checkpointer = checkpointer
    if thread_id is not None and resolved_checkpointer is None:
        from langgraph.checkpoint.memory import InMemorySaver

        resolved_checkpointer = InMemorySaver()
        needs_custom = True

    graph = (
        create_three_agent_graph(
            agent2=agent2,
            agent3=agent3,
            checkpointer=resolved_checkpointer,
        )
        if needs_custom
        else default_three_agent_graph
    )

    config: Optional[dict[str, Any]] = None
    if resolved_checkpointer is not None:
        # LangGraph 按 configurable.thread_id 隔离 checkpoint。
        config = {"configurable": {"thread_id": thread_id or "bugfix-default"}}

    last_state: Optional[ThreeAgentState] = None
    try:
        if on_update is not None or resolved_checkpointer is not None:
            # 每节点后流式累计 state，供 HTTP 更新 meta.stage。
            stream_kwargs: dict[str, Any] = {"stream_mode": "values"}
            if config is not None:
                for chunk in graph.stream(initial, config, **stream_kwargs):
                    last_state = chunk  # type: ignore[assignment]
                    if on_update is not None:
                        on_update(dict(chunk))
            else:
                for chunk in graph.stream(initial, **stream_kwargs):
                    last_state = chunk  # type: ignore[assignment]
                    if on_update is not None:
                        on_update(dict(chunk))
            final = last_state if last_state is not None else initial
        else:
            final = graph.invoke(initial, config) if config else graph.invoke(initial)
    except Exception as err:  # noqa: BLE001 — 统一收敛为工作流失败结果
        # 优先用最后一帧流式快照，让 stage/产物反映真实进度。
        stage = _stage_from_partial(last_state) if last_state else "agent2"
        artifacts = _artifacts_from_state(last_state) if last_state else WorkflowArtifacts(
            defect_batch=batch
        )
        if artifacts.defect_batch is None:
            artifacts.defect_batch = batch
        return ThreeAgentWorkflowResult(
            ok=False,
            stage=stage,
            artifacts=artifacts,
            error=str(err),
            artifact_dir=str(artifact_dir) if artifact_dir is not None else None,
        )

    result = _result_from_state(final)  # type: ignore[arg-type]
    rounds = 0 if followup_rounds is None else max(0, int(followup_rounds))
    if rounds and result.artifacts.analysis_report is not None:
        # 补查往返在编排层做：一次请求、一次返回，不动图里的节点契约。
        result = _apply_followup_round(
            result=result, rounds=rounds, work_dir=Path(work_dir), batch=batch,
            artifact_dir=Path(artifact_dir),
            cartography_mode=cartography_mode, cartography_profile=cartography_profile,
            extra_skill_dirs=extra_skill_dirs, ticket_ids=ticket_ids,
            analyze_mode=analyze_mode, agent3_max_turns=agent3_max_turns,
            apply_fix=want_fix, agent2=agent2, agent3=agent3,
            repair_skill_path=repair_skill_path, agent3_mcp_tools=agent3_mcp_tools,
        )
    return result


def _apply_followup_round(
    *,
    result: "ThreeAgentWorkflowResult",
    rounds: int,
    work_dir: Path,
    batch: DefectBatch,
    artifact_dir: Path,
    cartography_mode: Any,
    cartography_profile: Any,
    extra_skill_dirs: Any,
    ticket_ids: Optional[Sequence[str]],
    analyze_mode: Any,
    agent3_max_turns: Optional[int],
    apply_fix: bool,
    agent2: Optional[CartographerFn],
    agent3: Optional[AnalystFn],
    repair_skill_path: Any = None,
    agent3_mcp_tools: Sequence[str] = (),
) -> "ThreeAgentWorkflowResult":
    """按报告里的补查请求再问 Agent-2 一次，然后只重跑受影响的票。"""
    from bugfix_platform.agents.analyst.report_store import (
        load_or_rebuild_analysis_report, merge_analysis_report, publish_analysis_report,
    )
    from bugfix_platform.agents.analyst.attempt_store import store_lock
    from bugfix_platform.agents.cartographer import run_cartographer
    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.workflow.followup import run_followup_round

    knowledge = result.artifacts.code_knowledge
    report = result.artifacts.analysis_report
    if knowledge is None or report is None:
        return result
    cartographer = agent2 or run_cartographer
    outcome = run_followup_round(
        knowledge=knowledge,
        report=report,
        cartographer=cartographer,
        work_dir=str(work_dir),
        defect_batch=batch,
        cartography_mode=cartography_mode,
        cartography_profile=cartography_profile,
        extra_skill_dirs=extra_skill_dirs,
        artifact_dir=str(artifact_dir),
    )
    if not outcome.ran:
        return result
    analyst = agent3 or run_analyst
    try:
        with store_lock(artifact_dir):
            # S10：补查重跑必须继承首跑的 Skill / MCP，不能静默丢规则。
            refreshed = analyst(
                work_dir=work_dir,
                defect_batch=batch,
                code_knowledge=outcome.merged,
                analyze_mode=analyze_mode,
                agent3_max_turns=agent3_max_turns,
                artifact_dir=artifact_dir,
                ticket_ids=list(outcome.requested),
                apply_fix=apply_fix,
                already_locked=True,
                repair_skill_path=repair_skill_path,
                extra_skill_dirs=extra_skill_dirs,
                agent3_mcp_tools=agent3_mcp_tools,
            )
            previous = load_or_rebuild_analysis_report(artifact_dir)
            merged = merge_analysis_report(refreshed, previous, keep_previous_metadata=True)
            publish_analysis_report(artifact_dir, merged, already_locked=True)
    except Exception as err:  # noqa: BLE001 - 补查失败保留原结果
        result.artifacts.analysis_report = report
        return result
    result.artifacts.code_knowledge = outcome.merged
    result.artifacts.analysis_report = merged
    return result


def _stage_from_partial(
    state: ThreeAgentState,
) -> Literal["agent2", "agent3", "done"]:
    stage = state.get("stage") or "agent2"
    if stage in ("agent2", "agent3", "done"):
        return stage  # type: ignore[return-value]
    return "agent2"


def _artifacts_from_state(state: ThreeAgentState) -> WorkflowArtifacts:
    """尽力从 state dict 还原 Pydantic 模型（部分失败可接受）。"""
    artifacts = WorkflowArtifacts()
    if state.get("defect_batch") is not None:
        try:
            artifacts.defect_batch = DefectBatch.model_validate(state["defect_batch"])
        except Exception:  # noqa: BLE001
            artifacts.defect_batch = None
    if state.get("code_knowledge") is not None:
        try:
            artifacts.code_knowledge = CodeKnowledge.model_validate(state["code_knowledge"])
        except Exception:  # noqa: BLE001
            artifacts.code_knowledge = None
    if state.get("analysis_report") is not None:
        try:
            artifacts.analysis_report = AnalysisReport.model_validate(state["analysis_report"])
        except Exception:  # noqa: BLE001
            artifacts.analysis_report = None
    return artifacts


def _result_from_state(state: ThreeAgentState) -> ThreeAgentWorkflowResult:
    artifacts = _artifacts_from_state(state)
    stage = _stage_from_partial(state)
    return ThreeAgentWorkflowResult(
        ok=bool(state.get("ok")) and stage == "done",
        stage=stage,
        artifacts=artifacts,
        error=state.get("error"),
        artifact_dir=state.get("artifact_dir"),
    )


# 供需要类型标注注入钩子的调用方再导出。
__all__ = [
    "WorkflowArtifacts",
    "ThreeAgentWorkflowResult",
    "WorkflowUpdateFn",
    "run_three_agent_workflow",
    "load_defect_batch",
    "CartographerFn",
    "AnalystFn",
    "ArtifactValidationError",
]
