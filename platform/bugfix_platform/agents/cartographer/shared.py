"""批内共享的 Agent-2 基线：发现仓、架构、约定、能力，不含模型调查。

一个批次里"仓库长什么样"对每张票都相同。这里把它抽成一次性的
``SharedBaseline``，再由选中的票去请求调查；旧入口 ``run_cartographer``
组合两步，行为不变。

分段边界（调用方只依赖这些）::

    build_shared_baseline()      # 遍历 / 建图，零 SDK 调用
    select_tickets()             # 选票，必须早于逐票匹配
    match_selected()             # 只匹配选中的票
    baseline_knowledge()         # 组装 CodeKnowledge

计时写进 ``investigationProgress['timings']``：分别记遍历、匹配、建图、SDK。
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from bugfix_contracts import (
    CODE_KNOWLEDGE_SCHEMA_VERSION,
    BatchTicket,
    CodeKnowledge,
    DefectBatch,
    DefectCodeMatch,
    is_match_pool,
    validate_code_knowledge,
)
from bugfix_contracts.code_knowledge import (
    Architecture,
    CartographyProfile,
    RepoRoot,
    SpecAtlas,
    SpecEntry,
)
from bugfix_platform.agents.cartographer.architecture import (
    MappedArchitecture,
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
from bugfix_platform.sdk.codegraph import CodeGraphStatus, ensure_codegraph
from bugfix_platform.sdk.skill_inject import (
    InjectedSkill,
    discover_cartography_skills_report,
    format_skill_report,
)
from bugfix_platform.workspace_fingerprint import workspace_digest


@dataclass(frozen=True)
class SharedBaseline:
    """一次批次共享的确定性基线；不含模型调用，可安全缓存与比对。"""

    work_dir: str
    defect_batch: DefectBatch
    profile: CartographyProfile
    repo_roots: list[RepoRoot]
    files_by_root: dict[str, list[str]]
    hints: list[str]
    tech: dict[str, Any]
    conventions: dict[str, Any]
    injected: tuple[InjectedSkill, ...]
    mapped: MappedArchitecture
    bound_skills: list[str]
    atlas_entries: list[SpecEntry]
    cg_status: CodeGraphStatus
    fingerprint: str
    timings: dict[str, float] = field(default_factory=dict)
    # 显式 overlay 目录（CLI/HTTP）：分级、调查、分析都要用同一份来源。
    extra_skill_dirs: tuple[str, ...] = ()

    @property
    def architecture(self) -> Architecture:
        return Architecture(
            summary=self.mapped.summary,
            entryPoints=self.mapped.entry_points,
            modules=self.mapped.modules,
            gaps=list(self.mapped.gaps),
        )

    @property
    def code_graph(self) -> bool:
        return bool(self.conventions["codeGraph"]) or self.cg_status.ready

    def summary_line(self) -> str:
        """调用方给了 profile 才强调仓库数；unknown 时不夸大覆盖。"""
        if self.profile == "unknown":
            return self.mapped.summary
        return f"{self.mapped.summary} across {len(self.repo_roots)} repo root(s)"


def select_tickets(
    defect_batch: DefectBatch, ticket_ids: Optional[Sequence[str]] = None
) -> list[BatchTicket]:
    """选出要匹配并调查的票——必须早于逐票匹配。

    只认匹配池（``strict`` / ``locatable_only`` / ``needs_info``）；给了
    ``ticket_ids`` 就只留这些，顺序按传入；未知 ID 直接丢弃，不编造票。
    """
    pool = [ticket for ticket in defect_batch.tickets if is_match_pool(ticket.pool)]
    if ticket_ids is None:
        return pool
    wanted = list(dict.fromkeys(str(i) for i in ticket_ids))
    by_id = {ticket.defectId: ticket for ticket in pool}
    return [by_id[i] for i in wanted if i in by_id]


def build_shared_baseline(
    *,
    work_dir: str | Path,
    defect_batch: DefectBatch,
    cartography_profile: Optional[str] = None,
    extra_skill_dirs: Optional[Sequence[str | Path]] = None,
    fingerprint: bool = True,
    init_codegraph: bool = True,
) -> SharedBaseline:
    """遍历 + 建图，产出共享基线。**不发起任何模型调用。**

    Args:
        fingerprint: 计算工作区摘要（缓存比对的依据）。大仓上这一步要走一
            遍盘，仅在需要共享/复用时打开。
        init_codegraph: ``False`` 时只认已就绪索引、不做冷初始化（分级前用，
            L1 不等建图；需要调查时由调用方再 ``ensure_codegraph``）。
    """
    timings: dict[str, float] = {}

    def _mark(name: str, started: float) -> float:
        now = time.monotonic()
        timings[name] = round(timings.get(name, 0.0) + now - started, 3)
        return now

    work_dir = str(work_dir)
    profile: CartographyProfile = normalize_cartography_profile(cartography_profile)

    started = time.monotonic()
    repo_roots = discover_repo_roots(work_dir)
    _mark("discover", started)

    # 文件表只建一次：detect（判 TS）与 match（打分）共用，慢盘上少走一趟盘。
    started = time.monotonic()
    files_by_root = {
        rr.path: _walk_files(Path(work_dir) / rr.path) for rr in repo_roots
    }
    _mark("walk", started)

    started = time.monotonic()
    _ignored, hints, tech = detect_cartography_profile(
        work_dir, repo_roots, files_by_root
    )
    if profile != "unknown":
        hints = [f"caller:{profile}", *hints]
        tech = dict(tech)
        tech["notes"] = f"profile={profile} (caller-supplied)"
    conventions = read_conventions(work_dir, repo_roots)
    _mark("conventions", started)

    started = time.monotonic()
    discovery = discover_cartography_skills_report(work_dir, repo_roots, extra_skill_dirs)
    injected = list(discovery.injected)
    # 仓内业务 skill 不得静默缺失：跳过的每一项都带原因（详见产物 skillDiscovery）。
    print(format_skill_report(discovery, stage="cartography"), file=sys.stderr)
    bound_skills, atlas_entries = bind_injected_skills(work_dir, conventions, injected)
    _mark("skills", started)

    started = time.monotonic()
    mapped = map_architecture(work_dir, repo_roots, profile)
    attach_spec_pointers(mapped.modules, conventions.get("entries") or [])
    _mark("architecture", started)

    # 建图（CodeGraph）属于共享基线：逐票调查复用同一份状态。
    started = time.monotonic()
    cg_status = ensure_codegraph(work_dir, repo_roots, init_missing=None if init_codegraph else False)
    _mark("codegraph", started)

    digest = ""
    if fingerprint:
        started = time.monotonic()
        digest = workspace_digest(Path(work_dir).resolve())
        _mark("fingerprint", started)

    return SharedBaseline(
        work_dir=work_dir,
        defect_batch=defect_batch,
        profile=profile,
        repo_roots=repo_roots,
        files_by_root=files_by_root,
        hints=hints,
        tech=tech,
        conventions=conventions,
        injected=tuple(injected),
        mapped=mapped,
        bound_skills=bound_skills,
        atlas_entries=atlas_entries,
        cg_status=cg_status,
        fingerprint=digest,
        timings=timings,
        extra_skill_dirs=tuple(str(path) for path in (extra_skill_dirs or ())),
    )


def match_selected(
    shared: SharedBaseline, tickets: Sequence[BatchTicket]
) -> list[DefectCodeMatch]:
    """只对选中的票做软定位，复用共享文件表、架构与约定。"""
    started = time.monotonic()
    architecture = shared.architecture
    matches = filter_existing_candidates(
        shared.work_dir,
        match_tickets(
            shared.work_dir,
            shared.repo_roots,
            list(tickets),
            code_graph=shared.code_graph,
            profile=shared.profile,
            architecture=architecture,
            bindings=shared.mapped.bindings,
        ),
        code_graph=shared.code_graph,
        profile=shared.profile,
        architecture=architecture,
        variant_by_id={t.defectId: ticket_variant(t) for t in tickets},
    )
    shared.timings["match"] = round(
        shared.timings.get("match", 0.0) + time.monotonic() - started, 3
    )
    return matches


def baseline_knowledge(
    shared: SharedBaseline,
    *,
    matches: Sequence[DefectCodeMatch],
    progress: Optional[dict[str, Any]] = None,
) -> CodeKnowledge:
    """把共享基线和逐票匹配组装成 ``code-knowledge``（含计时）。"""
    matches = list(matches)
    partial = shared.profile == "unknown" or all(
        len(match.candidates) == 0 for match in matches
    )
    architecture = shared.architecture
    atlas = SpecAtlas(
        frameworkId=shared.conventions["frameworkId"],
        entries=list(shared.atlas_entries),
        bindings=shared.mapped.bindings,
    )
    return validate_code_knowledge(
        {
            "schemaVersion": CODE_KNOWLEDGE_SCHEMA_VERSION,
            "productLine": shared.defect_batch.productLine,
            "workDir": shared.work_dir,
            "partial": partial,
            "generatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "repoRoots": [r.model_dump() for r in shared.repo_roots],
            "cartographyProfile": shared.profile,
            "secondaryHints": list(shared.hints),
            "techStack": dict(shared.tech),
            "architecture": {
                "summary": shared.summary_line(),
                "entryPoints": architecture.entryPoints,
                "modules": [m.model_dump() for m in architecture.modules],
                # 空即不写：没探到缺口时旧产物逐字节不变。
                **({"gaps": list(architecture.gaps)} if architecture.gaps else {}),
            },
            "conventions": {
                "fromClaudeMd": shared.conventions["fromClaudeMd"][:30],
                "fromRules": shared.conventions["fromRules"],
            },
            "boundSkills": list(shared.bound_skills),
            "specAtlas": atlas.model_dump(),
            "capabilities": {
                "codeGraph": shared.code_graph,
                "runtimeVerify": False,
            },
            "defectCodeMatches": [m.model_dump() for m in matches],
            "investigationProgress": {
                # 计时按段摊开：遍历 / 匹配 / 建图在此，SDK 由调用方补。
                "timings": dict(shared.timings),
                "sharedBaseline": {
                    "fingerprint": shared.fingerprint,
                    "repoRoots": len(shared.repo_roots),
                },
                **(progress or {}),
            },
        }
    )


def bind_injected_skills(
    work_dir: str,
    conventions: dict[str, Any],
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
