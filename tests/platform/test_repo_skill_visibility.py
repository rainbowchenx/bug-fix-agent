"""P0：仓内业务 Skill 不得静默缺失。

G2 真仓核查发现：``.claude/skills`` 走 ``allow_unprofiled=False``，而仓内 skill 的
frontmatter 只写 name/description/version/author（没有 ``profiles``），于是
device_web 副本里 18 个业务 skill **全部被过滤**，``skill-manifest.json`` 只列 7 个
包内置 skill，日志无任何提示——正是计划要防的「必要 Skill 静默缺失」。

这里钉死四条不变式：

1. 未声明 profiles 的仓内 skill 默认对每个 stage **可用**（业务 skill 与 stage 无关）。
2. 可用不等于塞爆 prompt：未声明 profiles 的仓内 skill **正文按需载入**（列名称/描述/
   路径 + 让模型自己 Read），只有声明了 profiles 命中（或被 allowlist 选中）的才注正文。
3. 任何被跳过的仓内 skill 都必须**留下原因**（manifest ``skipped`` + 产物
   ``skillDiscovery`` + stderr 一行），一个都不能悄悄消失。
4. 开关可控：``BUGFIX_REPO_SKILLS=strict`` 恢复旧过滤、``=off`` 关掉仓内 skill（做
   「有/无业务 Skill」对照用），两种模式同样要记账。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugfix_contracts import CodeKnowledge, DefectBatch
from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_platform.agents.analyst import run_analyst
from bugfix_platform.sdk.analyze import AnalyzeRequest, AnalyzeResult
from bugfix_platform.sdk.runtime_profile import skill_discovery
from bugfix_platform.sdk.skill_inject import (
    analyze_skills_addon,
    build_skill_manifest,
    cartography_skills_addon,
    discover_analyze_skills,
    discover_analyze_skills_report,
    discover_cartography_skills,
    parse_skill_route_constraints,
    repo_skill_mode_from_env,
)


def _write_skill(
    folder: Path,
    name: str,
    *,
    profiles: str | None = None,
    body: str = "BODY_MARKER",
    description: str | None = None,
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    profile_line = f"profiles: {profiles}\n" if profiles is not None else ""
    desc = description if description is not None else f"guide for {name}"
    path = folder / "SKILL.md"
    path.write_text(
        f"---\nname: {name}\ndescription: {desc}\n{profile_line}---\n\n{body}\n",
        encoding="utf-8",
    )
    return path


def _work(tmp_path: Path) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    (work / "package.json").write_text('{"name":"x"}', encoding="utf-8")
    return work


# --------------------------------------------------------------------------- #
# 1. 默认可用
# --------------------------------------------------------------------------- #


def test_unprofiled_repo_skill_is_available_to_every_stage(tmp_path: Path, monkeypatch):
    """未声明 profiles 的仓内业务 skill 不得被静默过滤。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_SKILL_ALLOWLIST", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    _write_skill(work / ".claude" / "skills" / "use-hc-ui", "use-hc-ui")

    analyze = {s.name for s in discover_analyze_skills(work)}
    carto = {s.name for s in discover_cartography_skills(work)}
    assert "use-hc-ui" in analyze
    assert "use-hc-ui" in carto


def test_profiled_repo_skill_still_follows_its_profile(tmp_path: Path, monkeypatch):
    """声明了 profiles 的仓内 skill 行为不变：命中才进。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    _write_skill(work / ".claude" / "skills" / "only-fix", "only-fix", profiles="fix")
    _write_skill(work / ".claude" / "skills" / "only-analyze", "only-analyze", profiles="analyze")

    analyze = {s.name for s in discover_analyze_skills(work)}
    assert "only-analyze" in analyze
    assert "only-fix" not in analyze


# --------------------------------------------------------------------------- #
# 2. 正文按需载入（不许把 167K 正文塞进 prompt）
# --------------------------------------------------------------------------- #


def test_unprofiled_repo_skill_body_is_on_demand(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_SKILL_ALLOWLIST", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    md = _write_skill(
        work / ".claude" / "skills" / "use-hc-ui",
        "use-hc-ui",
        body="SECRET_BODY_MARKER",
        description="Vue 业务 UI 开发必须用 hc-ui",
    )
    skills = discover_analyze_skills(work)
    hit = next(s for s in skills if s.name == "use-hc-ui")
    assert hit.bodyInjected is False

    addon = analyze_skills_addon(skills)
    assert "use-hc-ui" in addon
    assert "Vue 业务 UI 开发必须用 hc-ui" in addon  # 描述必须在，模型才知道何时该读
    assert str(md.resolve()) in addon  # 路径必须在，模型才读得到
    assert "SECRET_BODY_MARKER" not in addon  # 正文不进 prompt
    assert "Read" in addon  # 必须明确要求按需 Read


def test_profiled_repo_skill_body_is_injected(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    _write_skill(
        work / ".claude" / "skills" / "hc-verify",
        "hc-verify",
        profiles="analyze",
        body="验证：pnpm --filter player test",
    )
    skills = discover_analyze_skills(work)
    hit = next(s for s in skills if s.name == "hc-verify")
    assert hit.bodyInjected is True
    assert "pnpm --filter player test" in analyze_skills_addon(skills)


def test_allowlist_forces_body_injection(tmp_path: Path, monkeypatch):
    """BUGFIX_SKILL_ALLOWLIST 选中 = 明确要求正文进 prompt。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    monkeypatch.setenv("BUGFIX_SKILL_ALLOWLIST", "use-hc-ui")
    work = _work(tmp_path)
    _write_skill(work / ".claude" / "skills" / "use-hc-ui", "use-hc-ui", body="SECRET_BODY_MARKER")
    hit = next(s for s in discover_analyze_skills(work) if s.name == "use-hc-ui")
    assert hit.bodyInjected is True
    assert "SECRET_BODY_MARKER" in analyze_skills_addon(discover_analyze_skills(work))


def test_cartography_addon_also_lists_on_demand_skills(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    _write_skill(work / ".claude" / "skills" / "use-hc-ui", "use-hc-ui", body="SECRET_BODY_MARKER")
    addon = cartography_skills_addon(discover_cartography_skills(work))
    assert "use-hc-ui" in addon
    assert "SECRET_BODY_MARKER" not in addon


# --------------------------------------------------------------------------- #
# 3. 不静默：跳过的必须留原因
# --------------------------------------------------------------------------- #


def test_profile_mismatch_is_reported_not_silent(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    md = _write_skill(work / ".claude" / "skills" / "only-fix", "only-fix", profiles="fix")

    report = discover_analyze_skills_report(work)
    assert "only-fix" not in {s.name for s in report.injected}
    skipped = {s.name: s for s in report.skipped}
    assert "only-fix" in skipped
    assert skipped["only-fix"].reason == "profile_mismatch"
    assert skipped["only-fix"].skill_md == md.resolve()
    assert skipped["only-fix"].repoId == "."


def test_unreadable_repo_skill_is_reported(tmp_path: Path, monkeypatch):
    """SKILL.md 读不出来（这里是目录）也必须记账，不能悄悄 continue。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    broken = work / ".claude" / "skills" / "broken" / "SKILL.md"
    broken.mkdir(parents=True)

    report = discover_analyze_skills_report(work)
    assert not [s for s in report.injected if s.source == "claude_dir"]
    reasons = {s.name: s.reason for s in report.skipped}
    assert reasons.get("broken") == "unreadable"


def test_every_repo_skill_is_either_injected_or_skipped(tmp_path: Path, monkeypatch):
    """不变式：仓内 skill 一个都不能凭空消失。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    for name, profiles in (
        ("biz-a", None),
        ("biz-b", None),
        ("only-fix", "fix"),
        ("only-analyze", "analyze"),
    ):
        _write_skill(work / ".claude" / "skills" / name, name, profiles=profiles)

    report = discover_analyze_skills_report(work)
    seen = {s.name for s in report.injected} | {s.name for s in report.skipped}
    assert {"biz-a", "biz-b", "only-fix", "only-analyze"} <= seen


def test_manifest_records_skipped_and_body_mode(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    _write_skill(work / ".claude" / "skills" / "biz", "biz")
    _write_skill(work / ".claude" / "skills" / "only-fix", "only-fix", profiles="fix")

    report = discover_analyze_skills_report(work)
    manifest = build_skill_manifest(injected=report.injected, skipped=report.skipped, stage="analyze")
    names = {entry["name"]: entry for entry in manifest["skills"]}
    assert names["biz"]["bodyInjected"] is False
    assert names["biz"]["source"] == "claude_dir"
    assert [entry["name"] for entry in manifest["skipped"]] == ["only-fix"]
    assert manifest["skipped"][0]["reason"] == "profile_mismatch"


def test_manifest_omits_skipped_when_empty(tmp_path: Path, monkeypatch):
    """空即不写：没有跳过项时不得多出 ``skipped`` 键。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    _write_skill(work / ".claude" / "skills" / "biz", "biz")
    report = discover_analyze_skills_report(work)
    manifest = build_skill_manifest(injected=report.injected, skipped=report.skipped, stage="analyze")
    assert "skipped" not in manifest


def test_artifact_skill_discovery_reports_skipped_reason(tmp_path: Path, monkeypatch):
    """产物里的 skillDiscovery 审计必须说清「为什么没用它」。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    _write_skill(work / ".claude" / "skills" / "biz", "biz")
    _write_skill(work / ".claude" / "skills" / "only-fix", "only-fix", profiles="fix")
    report = discover_analyze_skills_report(work)

    rows = skill_discovery(str(work), [RepoRoot(path=".")], report.injected)
    by_name = {Path(row["path"]).parent.name: row for row in rows}
    assert by_name["biz"]["selected"] is True
    assert by_name["biz"]["reason"]
    assert by_name["only-fix"]["selected"] is False
    assert "profile" in by_name["only-fix"]["reason"]


# --------------------------------------------------------------------------- #
# 4. 开关可控
# --------------------------------------------------------------------------- #


def test_repo_skill_mode_defaults_to_auto(monkeypatch):
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    assert repo_skill_mode_from_env() == "auto"
    monkeypatch.setenv("BUGFIX_REPO_SKILLS", "STRICT")
    assert repo_skill_mode_from_env() == "strict"
    monkeypatch.setenv("BUGFIX_REPO_SKILLS", "nonsense")
    assert repo_skill_mode_from_env() == "auto"


def test_strict_mode_filters_unprofiled_but_still_reports(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_SKILL_ALLOWLIST", raising=False)
    monkeypatch.setenv("BUGFIX_REPO_SKILLS", "strict")
    work = _work(tmp_path)
    _write_skill(work / ".claude" / "skills" / "biz", "biz")

    report = discover_analyze_skills_report(work)
    assert "biz" not in {s.name for s in report.injected}
    assert {s.name: s.reason for s in report.skipped}["biz"] == "strict_unprofiled"


def test_off_mode_disables_repo_skills_but_still_reports(tmp_path: Path, monkeypatch):
    """「有业务 Skill vs 未注入」对照实验的干净开关。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_SKILL_ALLOWLIST", raising=False)
    monkeypatch.setenv("BUGFIX_REPO_SKILLS", "off")
    work = _work(tmp_path)
    _write_skill(work / ".claude" / "skills" / "biz", "biz")
    _write_skill(work / ".claude" / "skills" / "only-analyze", "only-analyze", profiles="analyze")

    report = discover_analyze_skills_report(work)
    assert not [s for s in report.injected if s.source == "claude_dir"]
    reasons = {s.name: s.reason for s in report.skipped}
    assert reasons["biz"] == "repo_skills_disabled"
    assert reasons["only-analyze"] == "repo_skills_disabled"


# --------------------------------------------------------------------------- #
# 5. 正文按需不丢分级约束
# --------------------------------------------------------------------------- #


def test_route_constraints_survive_on_demand_body(tmp_path: Path, monkeypatch):
    """按需载入的仓内 skill 仍要参与分级（改动 10 的 L1 具体检查来源之一）。"""
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    _write_skill(
        work / ".claude" / "skills" / "biz",
        "biz",
        body="required_check: npm run test:camera\n",
    )
    constraints = parse_skill_route_constraints(discover_analyze_skills(work))
    assert "npm run test:camera" in constraints["concrete_checks"]


# --------------------------------------------------------------------------- #
# 6. 端到端：Agent-3 产物里能看见跳过项
# --------------------------------------------------------------------------- #


def _batch() -> DefectBatch:
    return DefectBatch.model_validate(
        {
            "schemaVersion": "0.4.0",
            "productLine": "hc",
            "posture": "alpha",
            "generatedAt": "2026-01-01T00:00:00Z",
            "funnel": {"total": 1, "strict": 1},
            "clusters": [],
            "tickets": [
                {
                    "defectId": "D1",
                    "title": "[回放] preview",
                    "pool": "strict",
                    "expectQuality": "explicit",
                    "testModule": "回放",
                    "titleTag": "回放",
                    "intent": "ui_layout",
                }
            ],
        }
    )


def _knowledge(work: Path) -> CodeKnowledge:
    return CodeKnowledge.model_validate(
        {
            "schemaVersion": "0.4.0",
            "productLine": "hc",
            "workDir": str(work),
            "partial": False,
            "generatedAt": "2026-01-01T00:00:00Z",
            "repoRoots": [{"path": "."}],
            "cartographyProfile": "electron_node",
            "defectCodeMatches": [
                {
                    "defectId": "D1",
                    "candidates": [
                        {"repoPath": ".", "path": "src/preview.ts", "why": "token", "source": "heuristic"}
                    ],
                    "confidence": "medium",
                }
            ],
        }
    )


def test_run_analyst_persists_skipped_repo_skills(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.delenv("BUGFIX_REPO_SKILLS", raising=False)
    work = _work(tmp_path)
    (work / "src").mkdir()
    (work / "src" / "preview.ts").write_text("export {}\n", encoding="utf-8")
    _write_skill(work / ".claude" / "skills" / "biz", "biz")
    _write_skill(work / ".claude" / "skills" / "only-fix", "only-fix", profiles="fix")
    out = tmp_path / "out"

    def fake_analyze(req: AnalyzeRequest) -> AnalyzeResult:
        return AnalyzeResult(
            ok=True,
            source="sdk",
            payload={
                **req.routed,
                "outcome": "plan_only",
                "rootCause": {"summary": "init race", "ruledOut": [], "openQuestions": []},
                "proposedFix": {"summary": "serialize init", "steps": [], "targetFiles": ["src/preview.ts"]},
            },
        )

    run_analyst(
        work_dir=work,
        defect_batch=_batch(),
        code_knowledge=_knowledge(work),
        analyze_fn=fake_analyze,
        artifact_dir=out,
    )

    manifest = json.loads((out / "skill-manifest.json").read_text(encoding="utf-8"))
    assert [entry["name"] for entry in manifest["skipped"]] == ["only-fix"]
    assert manifest["skipped"][0]["reason"] == "profile_mismatch"
    entry = next(e for e in manifest["skills"] if e["name"] == "biz")
    assert entry["bodyInjected"] is False
