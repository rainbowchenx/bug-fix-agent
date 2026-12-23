from __future__ import annotations

import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Sequence

from bugfix_platform.module_hints import load_module_bindings
from bugfix_platform.project_guidance import find_claude_documents, render_claude_guidance
from bugfix_platform.agents.cartographer.architecture import (
    attach_spec_pointers,
    map_architecture,
)
from bugfix_platform.agents.cartographer.detect import (
    detect_cartography_profile,
    discover_repo_roots,
    normalize_cartography_profile,
    read_conventions,
)
from bugfix_platform.agents.cartographer.match import (
    _walk_files,
    filter_existing_candidates,
    match_tickets,
    ticket_variant,
)
from bugfix_contracts import (
    CODE_KNOWLEDGE_SCHEMA_VERSION,
    CodeKnowledge,
    DefectBatch,
    is_match_pool,
    validate_code_knowledge,
)
from bugfix_contracts.code_knowledge import Architecture, CartographyProfile, SpecAtlas, SpecEntry
from bugfix_platform.agents.cartographer.handoff import create_cartography_runner
from bugfix_platform.agents.cartographer.verify import detect_verify_commands, trial_run
from bugfix_platform.sdk.project_mcp import load_project_mcp
from bugfix_platform.sdk.cartography import (
    CartographyRequest,
    CartographyRunner,
    cartography_mode_from_env,
)
from bugfix_platform.sdk.codegraph import ensure_codegraph
from bugfix_platform.sdk.skill_inject import InjectedSkill, discover_cartography_skills
from bugfix_platform.run_artifacts import ensure_runs_root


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
    integration_source: str | Path | None = None,
    ticket_ids: Optional[Sequence[str]] = None,
    repo_paths: Optional[Sequence[str]] = None,
) -> CodeKnowledge:
    """Agent-2 公开入口：产出供 Agent-3 消费的 ``code-knowledge``。

    管线（禁止跨 Agent import）::

        发现仓根 → 采用调用方 cartographyProfile → 按类型读清单建图
            → 吃图的路径匹配 →（可选）Claude SDK 加厚
            → validate_code_knowledge

    软匹配只是起点提示；Agent-3 可改写定位结论。仓型**不探测**：由
    ``cartography_profile`` 输入；缺省为 ``unknown``。

    Args:
        work_dir: 目标代码根（其下可有多个仓）。
        defect_batch: 已通过 ``validate_defect_batch`` 的批次。
        cartography_mode: 默认 SDK，离线评测可显式指定 heuristic。
        extra_skill_dirs: 用户注入的 overlay skill 根目录。与仓内
            ``.claude/skills``、``workDir/.bugfix/skills``、
            ``BUGFIX_SKILLS_DIR`` 合并；同名后者覆盖。加载
            ``cartography`` / ``bugfix``，以及 ``.bugfix`` / 显式目录里未写
            profiles 的 skill。
        cartography_fn: 可注入的 ``CartographyRunner``（测试用）。
        cartography_profile: 调用方给定的仓型
            ``electron_node`` / ``micro_frontend`` / ``device_web`` /
            ``unknown``。不传则 ``unknown``，不猜测。

    Returns:
        通过 ``validate_code_knowledge`` 的 ``CodeKnowledge``。
    """
    started = time.monotonic()
    work_dir = str(work_dir)
    profile: CartographyProfile = normalize_cartography_profile(cartography_profile)
    # 1) 扫描目标 workDir 结构（支持多根 monorepo / electron_node 显式多仓）。
    repo_roots = discover_repo_roots(work_dir, selected=repo_paths)
    claude_documents = find_claude_documents(work_dir, repo_roots)
    claude_guidance = render_claude_guidance(claude_documents, repo_roots)
    # 文件表只建一次：detect（判 TS）与 match（打分）共用，慢盘上少走一趟盘。
    files_by_root = {
        rr.path: _walk_files(Path(work_dir) / rr.path) for rr in repo_roots
    }
    _ignored, hints, tech = detect_cartography_profile(
        work_dir, repo_roots, files_by_root
    )
    if profile != "unknown":
        hints = [f"caller:{profile}", *hints]
        tech = dict(tech)
        tech["notes"] = f"profile={profile} (caller-supplied)"
    conventions = read_conventions(work_dir, repo_roots, documents=claude_documents,
                                   native_skills=project_integrations)
    project = load_project_mcp(
        work_dir, repo_roots, full_access=project_integrations, source_dir=integration_source,
    )
    injected = discover_cartography_skills(
        work_dir, repo_roots, extra_skill_dirs, inherited=project.inherited_skills(work_dir, overlays_only=True),
        native=project.full_access,
    )
    bound_skills, atlas_entries = _bind_injected_skills(
        work_dir, conventions, injected
    )
    mapped = map_architecture(work_dir, repo_roots, profile)
    attach_spec_pointers(mapped.modules, conventions.get("entries") or [])
    architecture = Architecture(
        summary=mapped.summary,
        entryPoints=mapped.entry_points,
        modules=mapped.modules,
    )

    # 2) CodeGraph：有本地索引就用；没有就 init；供 capabilities + SDK MCP。
    cg_status = ensure_codegraph(work_dir, repo_roots)
    if cg_status.detail:
        print(f"[agent2] codegraph={cg_status.detail[:240]}", file=sys.stderr)

    # 3) 对匹配池票做软定位（strict / locatable_only / needs_info）。
    match_list = [t for t in defect_batch.tickets if is_match_pool(t.pool)]
    code_graph = bool(conventions["codeGraph"]) or cg_status.ready
    defect_code_matches = filter_existing_candidates(
        work_dir,
        match_tickets(
            work_dir,
            repo_roots,
            match_list,
            code_graph=code_graph,
            profile=profile,
            architecture=architecture,
            bindings=mapped.bindings,
        ),
        code_graph=code_graph,
        profile=profile,
        architecture=architecture,
        variant_by_id={t.defectId: ticket_variant(t) for t in match_list},
    )

    partial = profile == "unknown" or all(len(m.candidates) == 0 for m in defect_code_matches)

    atlas = SpecAtlas(
        frameworkId=conventions["frameworkId"],
        entries=atlas_entries,
        bindings=[*mapped.bindings, *load_module_bindings(work_dir, profile)],
    )
    arch_summary = (
        mapped.summary
        if profile == "unknown"
        else f"{mapped.summary} across {len(repo_roots)} repo root(s)"
    )
    # 改码后必须通过的检查命令：程序先发现并在源仓上试跑一次，结果随地图交给模型校准。
    repo_dirs = [Path(work_dir) / rr.path for rr in repo_roots]
    trial_started = time.monotonic()
    micro = profile == "micro_frontend"
    commands = trial_run(
        work_dir, detect_verify_commands(work_dir, repo_dirs, micro_frontend=micro),
        micro_frontend=micro,
    )
    trial_seconds = time.monotonic() - trial_started
    baseline = validate_code_knowledge(
        {
            "schemaVersion": CODE_KNOWLEDGE_SCHEMA_VERSION,
            "productLine": defect_batch.productLine,
            "workDir": work_dir,
            "partial": partial,
            "generatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "repoRoots": [r.model_dump() for r in repo_roots],
            "cartographyProfile": profile,
            "secondaryHints": hints,
            "techStack": tech,
            "architecture": {
                "summary": arch_summary,
                "entryPoints": architecture.entryPoints,
                "modules": [m.model_dump() for m in architecture.modules],
            },
            "conventions": {
                "fromClaudeMd": conventions["fromClaudeMd"][:30],
                "fromRules": conventions["fromRules"],
            },
            "boundSkills": bound_skills,
            "specAtlas": atlas.model_dump(),
            "capabilities": {
                "codeGraph": code_graph,
                "runtimeVerify": False,
            },
            "verifyCommands": [c.model_dump() for c in commands],
            "defectCodeMatches": [m.model_dump() for m in defect_code_matches],
        }
    )

    # 4) SDK 调查。测试和离线评测可以显式注入本地实现。
    mode = cartography_mode_from_env(cartography_mode)
    runner = cartography_fn or create_cartography_runner(mode)
    use_sdk = cartography_fn is None and mode == "sdk"
    persist_root = Path(artifact_dir) if artifact_dir else None
    if persist_root is None and use_sdk:
        persist_root = ensure_runs_root(work_dir) / "agent2"
        try:
            persist_root.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            raise RuntimeError(f"Agent-2 artifact directory is not writable: {persist_root}: {err}") from err
    request = CartographyRequest(
            work_dir=work_dir,
            defect_batch=defect_batch,
            baseline=baseline,
            injected_skills=tuple(injected),
            codegraph=cg_status,
            artifact_dir=persist_root,
            project_mcp=project,
            project_guidance=claude_guidance,
        )
    import os
    if use_sdk:
        from bugfix_platform.agents.cartographer.investigation import investigate_groups
        grouping = os.environ.get("BUGFIX_INVESTIGATION_GROUPING", "cluster")
        concurrency = int(os.environ.get("BUGFIX_INVESTIGATION_CONCURRENCY", "2" if grouping == "cluster" else "1"))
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
        )
    else:
        result = runner(request)
    # 有没真的调用 LLM，必须能从产物读出来：否则 heuristic 与
    # sdk_fallback（缺 key / 缺 SDK / 输出不可解析）在 JSON 上完全同形。
    print(_enrich_line(result.source, result.detail), file=sys.stderr)
    from bugfix_platform.sdk.runtime_profile import runtime_profile, skill_discovery
    knowledge = result.knowledge.model_copy(update={
        "investigationProgress": {
            **result.knowledge.investigationProgress,
            "preparationSeconds": round(trial_started - started, 3),
            "trialSeconds": round(trial_seconds, 3),
            "agent2Seconds": round(time.monotonic() - started, 3),
        },
        "runtimeProfile": runtime_profile().model_dump(),
        "skillDiscovery": skill_discovery(work_dir, result.knowledge.repoRoots, injected, result.skill_reads,
                                          profile="cartography", native=project.full_access),
        "skillUsage": list(project.skill_events),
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


def _bind_injected_skills(
    work_dir: str,
    conventions: dict,
    injected: Sequence[InjectedSkill],
) -> tuple[list[str], list[SpecEntry]]:
    """把 cartography skill 写入 ``boundSkills`` / ``specAtlas``。

    包内置 skill 只记名字；仓内 / ``.bugfix`` / 显式目录记路径，供 Agent-3 看见。
    """
    bound = list(dict.fromkeys(s.name for s in injected))[:40]
    entries = list(conventions.get("entries") or [])
    seen = {e.path for e in entries}
    root = Path(work_dir)
    for skill in injected:
        if skill.source == "package":
            continue
        try:
            rel = str(skill.skill_md.relative_to(root)).replace("\\", "/")
        except ValueError:
            rel = str(skill.skill_md)
        if rel in seen:
            continue
        seen.add(rel)
        source = "claude_dir" if skill.source == "claude_dir" else "explicit"
        entries.append(SpecEntry(path=rel, kind="skill", source=source))
    return bound, entries
