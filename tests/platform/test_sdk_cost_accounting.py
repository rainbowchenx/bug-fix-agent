"""P1-2: partial known costs and resume-safe session billing."""

from __future__ import annotations

from bugfix_platform.agents.cartographer.investigation import _aggregate_billing
from bugfix_platform.sdk.runtime_profile import skill_discovery


def test_investigation_billing_keeps_partial_known_sum():
    billing = _aggregate_billing([
        {"sdkLaunched": True, "cost": 1.5, "turns": 3},
        {"sdkLaunched": True, "cost": None, "turns": 2},
    ])
    assert billing["aggregate"] == "partial"
    assert billing["cost"] == 1.5
    assert billing["missingCostGroups"] == 1
    assert billing["costComplete"] is False
    assert billing["turns"] == 5


def test_skill_allowlist_selects_unprofiled_skill(tmp_path, monkeypatch):
    from tests.platform.test_analyze_skill_inject import _write_skill

    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    work = tmp_path / "repo"
    work.mkdir()
    (work / "package.json").write_text('{"name":"x"}', encoding="utf-8")
    _write_skill(
        work / ".claude" / "skills" / "irdms-defect",
        "irdms-defect",
        profiles=None,
        body="defect triage overlay",
    )
    from types import SimpleNamespace

    roots = [SimpleNamespace(path=".")]
    default = skill_discovery(work, roots, selected=[], profile="analyze")
    by_name = {row["path"].replace("\\", "/").split("/")[-2]: row for row in default}
    assert by_name["irdms-defect"]["selected"] is False
    assert "BUGFIX_SKILL_ALLOWLIST" in by_name["irdms-defect"]["reason"]

    from bugfix_platform.sdk.skill_inject import discover_analyze_skills

    monkeypatch.setenv("BUGFIX_SKILL_ALLOWLIST", "irdms-defect")
    selected = discover_analyze_skills(work)
    allowlisted = skill_discovery(work, roots, selected=selected, profile="analyze")
    row = next(
        r for r in allowlisted
        if "irdms-defect" in r["path"].replace("\\", "/")
    )
    assert row["selected"] is True
    assert row["reason"].startswith("selected;")