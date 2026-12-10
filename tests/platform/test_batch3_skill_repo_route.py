"""批次 3：Skill 统一 / 仓根·CodeGraph / 分级 L1 的正向反例。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from bugfix_contracts.code_knowledge import Architecture, ArchModule, RepoRoot
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_platform.agents.analyst.adaptive_route import RouteInput, decide_route, route_from_knowledge
from bugfix_platform.agents.cartographer.detect import discover_repo_roots
from bugfix_platform.sdk import codegraph as cg
from bugfix_platform.sdk.skill_inject import (
    discover_analyze_skills,
    load_repair_skill,
    parse_skill_route_constraints,
    repair_skill_is_loaded,
)
from bugfix_platform.sdk.turn_budget import LIMIT_ENV, TicketTurnBudget, resolve_ticket_limit
from tests.helpers import ensure_git_repo


def _ticket(**overrides) -> BatchTicket:
    payload = {
        "defectId": "D1", "title": "[回放] 缩略图不显示", "pool": "strict",
        "expectQuality": "explicit", "testModule": "回放", "titleTag": "回放",
        "observed": "缩略图空白", "expected": "应显示缩略图", "steps": "打开回放页",
    }
    payload.update(overrides)
    return BatchTicket.model_validate(payload)


def _write_skill(folder: Path, name: str, body: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: guide\nprofiles: analyze\n---\n\n{body}\n",
        encoding="utf-8",
    )


def test_budget_describe_separates_ticket_limit_and_total_offered():
    """P1：ticketLimit 是票面；totalOffered / requestCap 才是实际发放口径。"""
    budget = TicketTurnBudget(*resolve_ticket_limit(None, environ={LIMIT_ENV: "24"}))
    budget.stamp_request_cap(6, source="env:BUGFIX_ANALYZE_MAX_TURNS")
    offered = budget.offer(6, stage="analysis")
    budget.charge(offered, offered + 1, stage="analysis")
    described = budget.describe()
    assert described["ticketLimit"] == 24
    assert described["limitSource"] == "env"
    assert described["requestCap"] == 6
    assert described["requestCapSource"] == "env:BUGFIX_ANALYZE_MAX_TURNS"
    assert described["totalOffered"] == 6
    assert described["calls"][-1]["offered"] == 6
    assert described["totalReported"] == offered + 1
    assert described["totalCharged"] == offered + 1
    assert described["overrun"] is False


def test_budget_describe_marks_reported_overrun():
    """G2 P1：reported 超出 soft cap 时分列展示并打 overrun，扣量仍截断。"""
    budget = TicketTurnBudget(configured_limit=24, source="cli")
    offered = budget.offer(18, stage="analysis")
    budget.charge(offered, 31, stage="analysis")
    described = budget.describe()
    assert described["totalOffered"] == 18
    assert described["totalReported"] == 31
    assert described["totalCharged"] == 19
    assert described["used"] == 19
    assert described["overrun"] is True
    assert described["overrunTurns"] == 12
    assert described["calls"][-1]["overrun"] is True
    assert described["calls"][-1]["overrunTurns"] == 12


def test_explicit_skill_dir_beats_env_same_name(tmp_path: Path, monkeypatch):
    """S9：显式目录优先于 BUGFIX_SKILLS_DIR。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    work = ensure_git_repo(tmp_path / "repo")
    env = tmp_path / "env"
    explicit = tmp_path / "explicit"
    _write_skill(env / "probe", "probe", "MARKER_env")
    _write_skill(explicit / "probe", "probe", "MARKER_explicit")
    monkeypatch.setenv("BUGFIX_SKILLS_DIR", str(env))
    skills = discover_analyze_skills(work, extra_dirs=[explicit])
    probe = next(s for s in skills if s.name == "probe")
    assert "MARKER_explicit" in probe.body
    assert probe.source == "explicit"


def test_repair_skill_gate_requires_load_evidence(tmp_path: Path):
    """S11：必要 Skill 未读过则不算 loaded。"""
    skill_dir = tmp_path / "biz"
    _write_skill(skill_dir, "biz", "must follow")
    skill = load_repair_skill(skill_dir / "SKILL.md")
    assert repair_skill_is_loaded(skill, set()) is False
    assert repair_skill_is_loaded(skill, {str(skill.skill_md)}) is True


def test_strict_skill_read_marks_load_required(tmp_path: Path, monkeypatch):
    """严格模式下真实 SDK 会话会声明 skillLoadRequired。"""
    from bugfix_platform.sdk.analyze import AnalyzeRequest, AnalyzeResult, run_claude_analyze
    from bugfix_contracts import BatchTicket
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget
    import claude_agent_sdk
    from claude_agent_sdk import ResultMessage

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_STRICT_SKILL_READ", "1")
    monkeypatch.setenv("BUGFIX_TRACE", "off")
    work = ensure_git_repo(tmp_path / "repo")
    skill_path = tmp_path / "user" / "SKILL.md"
    _write_skill(skill_path.parent, "user", "strict body")
    skill = load_repair_skill(skill_path)

    async def query(*, prompt, options):
        payload = {
            "outcome": "plan_only",
            "rootCause": {"summary": "x", "ruledOut": [], "openQuestions": []},
            "localization": {"candidates": []},
        }
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=1, session_id="s", result="{}", structured_output=payload,
        )

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    ticket = _ticket()
    routed = {
        "outcome": "plan_only",
        "rootCause": {"summary": "x"},
        "localization": {"candidates": [{"path": "src/a.ts", "source": "heuristic"}]},
    }
    result = run_claude_analyze(AnalyzeRequest(
        str(work), ticket, routed,
        artifact_dir=str(tmp_path / "out"),
        repair_skill=skill,
        turn_budget=TicketTurnBudget(configured_limit=8, source="cli"),
        max_turns=4,
    ))
    assert result.skill_load_required is True
    assert repair_skill_is_loaded(skill, result.skill_reads) is False


def test_discover_deep_nested_repo_under_shell(tmp_path: Path):
    """S8：壳下 deep/c 应被发现。"""
    shell = tmp_path / "shell"
    shell.mkdir()
    ensure_git_repo(shell / "a")
    ensure_git_repo(shell / "b")
    ensure_git_repo(shell / "deep" / "c")
    roots = discover_repo_roots(shell)
    assert sorted(r.path for r in roots) == ["a", "b", "deep/c"]


def test_ensure_skips_unknown_index_stats(monkeypatch, tmp_path: Path):
    """S8：probe 返回空 dict 的索引不得 ready。"""
    monkeypatch.delenv("BUGFIX_CODEGRAPH", raising=False)
    ensure_git_repo(tmp_path)
    db = tmp_path / ".codegraph"
    db.mkdir()
    (db / "codegraph.db").write_bytes(b"x" * 64)
    monkeypatch.setenv("BUGFIX_CODEGRAPH_BIN", "/usr/bin/true")
    monkeypatch.setenv("BUGFIX_CODEGRAPH_INIT", "0")
    monkeypatch.setattr(cg, "probe_index_stats", lambda *a, **k: {})
    st = cg.ensure_codegraph(tmp_path, init_missing=False)
    assert st.ready is False
    assert st.roots == []
    assert "index-truncated" in (st.detail or "")


def test_skill_force_l2_blocks_local_fast_path():
    route = decide_route(RouteInput(
        ticket=_ticket(),
        located=True,
        localization_stop="found",
        candidate_paths=("src/a.vue",),
        candidate_repos=(".",),
        concrete_checks=("npm test",),
        skill_force_l2=True,
    ))
    assert route.level == "L2"
    assert "skill_forbids_l1" in route.decision.reasonCodes


def test_located_without_candidate_paths_is_not_l1():
    # 已标 located 但没有候选路径 → 构不成入口核验检查，不得进 L1。
    route = decide_route(RouteInput(
        ticket=_ticket(steps=""),
        located=True,
        localization_stop="found",
        candidate_paths=(),
        candidate_repos=(".",),
    ))
    assert route.level == "L2"
    assert "check_unavailable" in route.decision.reasonCodes


def test_shared_module_from_architecture_raises_scope():
    arch = Architecture(
        summary="t",
        modules=[
            ArchModule(id="shared-kit", path="src/shared", role="shared_kernel", shared=True, boundary="shared"),
        ],
    )
    knowledge = type("K", (), {
        "defectCodeMatches": (),
        "architecture": arch,
        "investigationProgress": {},
    })()
    localization = type("L", (), {
        "located": True,
        "stop_reason": "found",
        "candidates": [type("C", (), {"rel": "src/shared/api.ts"})()],
        "scopes": (),
        "reads": 0,
    })()
    route = route_from_knowledge(ticket=_ticket(), knowledge=knowledge, localization=localization)
    assert route.level in {"L2", "L3"}
    assert route.needs_agent2 is True or "shared_consumers_unknown_scope" in route.decision.reasonCodes


def test_parse_skill_route_constraints_reads_required_check(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    work = ensure_git_repo(tmp_path / "repo")
    overlay = tmp_path / "overlay"
    _write_skill(overlay / "biz", "biz", "force_l2: true\nrequired_check: npm test -w camera\n")
    skills = discover_analyze_skills(work, extra_dirs=[overlay])
    constraints = parse_skill_route_constraints(skills)
    assert constraints["skill_force_l2"] is True
    assert "npm test -w camera" in constraints["concrete_checks"]


def test_skill_examples_and_negations_do_not_force_investigation(tmp_path: Path, monkeypatch):
    """F6：示例、否定句和代码块里的关键词不算约束。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    work = ensure_git_repo(tmp_path / "repo")
    overlay = tmp_path / "overlay"
    _write_skill(overlay / "biz", "biz", (
        "This repo does not require investigation for copy fixes.\n"
        "例如：must investigate 只是示例写法。\n"
        "```\nforce_l2: true\nrequired_check: rm -rf /\n```\n"
    ))
    constraints = parse_skill_route_constraints(discover_analyze_skills(work, extra_dirs=[overlay]))
    assert constraints["skill_force_l2"] is False
    assert constraints["skill_must_investigate"] is False
    assert constraints["concrete_checks"] == ()


def test_skill_frontmatter_hard_constraints_and_repo_scope(tmp_path: Path, monkeypatch):
    """F6：结构字段区分禁止 L1 / 必须调查；仓内规则只作用于本仓的票。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    shell = tmp_path / "shell"
    shell.mkdir()
    for repo, flag in (("a", "must_investigate"), ("b", "forbid_l1")):
        folder = ensure_git_repo(shell / repo) / ".claude" / "skills" / f"rule-{repo}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: rule-{repo}\ndescription: rule\n{flag}: true\nrequired_checks:\n  - npm test -w {repo}\n---\nbody\n",
            encoding="utf-8",
        )
    roots = discover_repo_roots(shell)
    skills = discover_analyze_skills(shell, repo_roots=roots)
    only_a = parse_skill_route_constraints(skills, repos=["a"])
    only_b = parse_skill_route_constraints(skills, repos=["b"])
    assert only_a["skill_must_investigate"] is True and only_a["concrete_checks"] == ("npm test -w a",)
    assert only_b["skill_must_investigate"] is False and only_b["skill_force_l2"] is True
    assert only_b["concrete_checks"] == ("npm test -w b",)
    # 归属未定：仓内规则不借用检查，记为待确认；有硬约束时不许直交。
    unknown = parse_skill_route_constraints(skills, repos=())
    assert unknown["concrete_checks"] == () and unknown["applied"] == ()
    assert set(unknown["pending_owner"]) == {"rule-a", "rule-b"}
    assert unknown["skill_force_l2"] is True and unknown["skill_must_investigate"] is False


def test_explicit_skill_dir_reaches_first_routing(tmp_path: Path, monkeypatch):
    """F6：仅从 CLI/HTTP 指定的业务规则也要进首次分级。"""
    from bugfix_contracts import DefectBatch
    from bugfix_platform.agents.cartographer.shared import build_shared_baseline
    from bugfix_platform.workflow.routing import plan_routes

    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = ensure_git_repo(tmp_path / "repo")
    overlay = tmp_path / "overlay"
    folder = overlay / "biz"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: biz\ndescription: rule\nmust_investigate: true\n---\nbody\n", encoding="utf-8",
    )
    batch = DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "hc", "posture": "alpha",
        "generatedAt": "2026-12-09T00:00:00Z", "funnel": {"total": 1, "strict": 1}, "clusters": [],
        "tickets": [_ticket().model_dump(exclude_none=True)],
    })
    shared = build_shared_baseline(work_dir=work, defect_batch=batch, extra_skill_dirs=[overlay])
    assert shared.extra_skill_dirs == (str(overlay),)
    from bugfix_platform.agents.cartographer.run import baseline_knowledge

    plan = plan_routes(shared=shared, knowledge=baseline_knowledge(shared, matches=[]),
                       defect_batch=batch, mode="adaptive")
    constraints = plan.probe_evidence["evidence"]["D1"]["skillConstraints"]
    assert constraints["mustInvestigate"] is True and constraints["applied"] == ["biz"]
    assert plan.needs_agent2["D1"] is True
