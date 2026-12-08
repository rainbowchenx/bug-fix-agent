from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from bugfix_contracts import CodeKnowledge, DefectBatch, validate_code_knowledge
from bugfix_platform.agents.cartographer.handoff import create_cartography_runner
from bugfix_platform.agents.cartographer.shared import (
    SharedBaseline,
    baseline_knowledge,
    bind_injected_skills,
    build_shared_baseline,
    match_selected,
    select_tickets,
)
from bugfix_platform.sdk.project_mcp import load_project_mcp
from bugfix_platform.sdk.cartography import (
    CartographyRequest,
    CartographyRunner,
    cartography_mode_from_env,
)

__all__ = [
    "SharedBaseline",
    "baseline_knowledge",
    "build_shared_baseline",
    "match_selected",
    "run_cartographer",
    "select_tickets",
]


def run_cartographer(
    *,
    work_dir: str | Path,
    defect_batch: DefectBatch,
    cartography_mode: Optional[str] = None,
    extra_skill_dirs: Optional[Sequence[str | Path]] = None,
    cartography_fn: Optional[CartographyRunner] = None,
    cartography_profile: Optional[str] = None,
    artifact_dir: Optional[str | Path] = None,
    resume_dir: Optional[str | Path] = None,
    project_integrations: bool = False,
    ticket_ids: Optional[Sequence[str]] = None,
    routes: Optional[Mapping[str, str]] = None,
    probe_evidence: Optional[Mapping[str, Any]] = None,
    needs_agent2: Optional[Mapping[str, bool]] = None,
    shared_baseline: Optional[Any] = None,
) -> CodeKnowledge:
    """Agent-2 公开入口：产出供 Agent-3 消费的 ``code-knowledge``。

    管线（禁止跨 Agent import）::

        共享基线（发现仓根 → 采用调用方 cartographyProfile → 按类型读清单建图）
            → 选票 → 只对选中的票做路径匹配 →（可选）Claude SDK 加厚
            → validate_code_knowledge

    前两步在 :func:`build_shared_baseline` / :func:`select_tickets` 里，可按
    批次做一次；本函数把它们和调查组合起来，行为与拆分前一致。

    软匹配只是起点提示；Agent-3 可改写定位结论。仓型**不探测**：由
    ``cartography_profile`` 输入；缺省为 ``unknown``。

    Args:
        work_dir: 目标代码根（其下可有多个仓）。
        defect_batch: 已通过 ``validate_defect_batch`` 的批次。
        cartography_mode: ``heuristic`` / ``sdk``；``None`` 时看环境变量。
        extra_skill_dirs: 用户注入的 overlay skill 根目录。与仓内
            ``.claude/skills``、``workDir/.bugfix/skills``、
            ``BUGFIX_SKILLS_DIR`` 合并；同名后者覆盖。加载
            ``cartography`` / ``bugfix``，以及 ``.bugfix`` / 显式目录里未写
            profiles 的 skill。
        cartography_fn: 可注入的 ``CartographyRunner``（测试用）。
        routes: ``defectId -> L1/L2/L3``。给了就按等级分流：L1 不发模型调查
            （探测证据随 ``probe_evidence`` 交接），L2/L3 照常进组。缺省保持
            旧行为——全部进模型调查。
        probe_evidence: L1 的探测证据，形如
            ``{"policyVersion": ..., "evidence": {defectId: {"scopes": [...],
            "candidates": [...]}}}``。
        cartography_profile: 调用方给定的仓型
            ``electron_node`` / ``micro_frontend`` / ``device_web`` /
            ``unknown``。不传则 ``unknown``，不猜测。

    Returns:
        通过 ``validate_code_knowledge`` 的 ``CodeKnowledge``。
    """
    # 调用方（workflow 分级）可能已经建过共享基线：整批只建一次，别重复走盘。
    shared = shared_baseline or build_shared_baseline(
        work_dir=work_dir,
        defect_batch=defect_batch,
        cartography_profile=cartography_profile,
        extra_skill_dirs=extra_skill_dirs,
    )
    if shared.cg_status.detail:
        print(f"[agent2] codegraph={shared.cg_status.detail[:240]}", file=sys.stderr)

    # 选票前移：只对要调查的票做软定位，其余票保留合法交接记录。
    selected = select_tickets(defect_batch, ticket_ids)
    defect_code_matches = match_selected(shared, selected)
    baseline = baseline_knowledge(shared, matches=defect_code_matches)

    # 可选 LLM 加厚（无 key / SDK 失败时回退 heuristic）；SDK 挂 CodeGraph MCP。
    runner = cartography_fn or create_cartography_runner(
        cartography_mode_from_env(cartography_mode)
    )
    persist_root = Path(artifact_dir) if artifact_dir else None
    if persist_root is None and cartography_fn is None and cartography_mode_from_env(cartography_mode) == "sdk":
        persist_root = Path(work_dir) / ".bugfix-runs" / "agent2"
        try:
            persist_root.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            raise RuntimeError(f"Agent-2 artifact directory is not writable: {persist_root}: {err}") from err
    request = CartographyRequest(
        work_dir=work_dir,
        defect_batch=defect_batch,
        baseline=baseline,
        injected_skills=shared.injected,
        codegraph=shared.cg_status,
        artifact_dir=persist_root,
        project_mcp=load_project_mcp(
            work_dir, shared.repo_roots, full_access=project_integrations
        ),
    )
    import os
    sdk_seconds: float | None = None
    if cartography_fn is None and cartography_mode_from_env(cartography_mode) == "sdk":
        from bugfix_platform.agents.cartographer.investigation import investigate_groups
        grouping = os.environ.get("BUGFIX_INVESTIGATION_GROUPING", "cluster")
        concurrency = int(os.environ.get("BUGFIX_INVESTIGATION_CONCURRENCY", "2" if grouping == "cluster" else "1"))
        sdk_started = time.monotonic()
        result = investigate_groups(
            request,
            runner,
            group_size=int(os.environ.get("BUGFIX_INVESTIGATION_GROUP_SIZE", "8")),
            max_groups=int(os.environ["BUGFIX_INVESTIGATION_MAX_GROUPS"]) if os.environ.get("BUGFIX_INVESTIGATION_MAX_GROUPS") else None,
            cache_dir=None if project_integrations else os.environ.get("BUGFIX_INVESTIGATION_CACHE_DIR"),
            artifact_dir=persist_root,
            resume_dir=None if project_integrations and grouping == "fixed" else resume_dir or persist_root,
            ticket_ids=list(ticket_ids) if ticket_ids is not None else None,
            grouping=grouping,
            concurrency=concurrency,
            route_by_id=routes,
            probe_evidence=probe_evidence,
            needs_agent2=needs_agent2,
        )
        sdk_seconds = time.monotonic() - sdk_started
    else:
        sdk_seconds = None
        result = runner(request)
    timings = dict(shared.timings)
    if sdk_seconds is not None:
        timings["sdk"] = round(sdk_seconds, 3)
    knowledge_progress = {
        **dict(result.knowledge.investigationProgress),
        "sharedBaseline": {
            "fingerprint": shared.fingerprint,
            "repoRoots": len(shared.repo_roots),
            "timings": dict(shared.timings),
        },
        "timings": timings,
    }
    # 有没真的调用 LLM，必须能从产物读出来：否则 heuristic 与
    # sdk_fallback（缺 key / 缺 SDK / 输出不可解析）在 JSON 上完全同形。
    print(_enrich_line(result.source, result.detail), file=sys.stderr)
    from bugfix_platform.sdk.runtime_profile import runtime_profile, skill_discovery
    knowledge = result.knowledge.model_copy(update={
        "investigationProgress": knowledge_progress,
        "runtimeProfile": runtime_profile().model_dump(),
        "skillDiscovery": skill_discovery(
            work_dir, result.knowledge.repoRoots, shared.injected,
            result.skill_reads, profile="cartography",
        ),
    })
    return _with_enrich_hint(knowledge, result.source, result.detail)


def _one_line(text: object) -> str:
    return " ".join(str(text or "").split())


def _enrich_line(source: str, detail: str | None) -> str:
    """一行诊断，走 stderr——stdout 要留给 CLI 的 JSON 结果。"""
    reason = _one_line(detail)
    return f"[agent2] enrich={source}" + (f"; {reason[:200]}" if reason else "")


def _with_enrich_hint(
    knowledge: CodeKnowledge, source: str, detail: str | None
) -> CodeKnowledge:
    """把增强来源写进 ``secondaryHints``（重复调用只保留最新一条）。"""
    note = f"enrich={source}"
    reason = _one_line(detail)
    if reason:
        note = f"{note}; {reason[:200]}"
    data = knowledge.model_dump()
    hints = [
        h for h in (data.get("secondaryHints") or []) if not str(h).startswith("enrich=")
    ]
    hints.append(note)
    data["secondaryHints"] = hints
    return validate_code_knowledge(data)
