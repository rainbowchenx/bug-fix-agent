import json
from types import SimpleNamespace

import pytest

from bugfix_platform.agents.analyst import run_analyst
from bugfix_platform.sdk.fix import FixRequest, run_claude_fix
from bugfix_platform.sdk.project_mcp import load_project_mcp
from bugfix_platform.sdk.skill_inject import (
    discover_analyze_skills, discover_cartography_skills, discover_fix_skills,
)
from bugfix_platform.sdk.skills import package_skills_root
from bugfix_platform.sdk.trace import open_recorder
from tests.platform.sdk_prompt import prompt_text
from tests.platform.test_analyze_sdk import _sdk_routed
from tests.platform.test_repair_entry import _batch, _knowledge


def write_skill(root, name, extra=""):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: project skill\n{extra}---\nproject-private-body", encoding="utf-8"
    )


@pytest.mark.parametrize("discover", [discover_analyze_skills, discover_cartography_skills, discover_fix_skills])
def test_native_skills_are_not_injected_or_custom_ranked(tmp_path, monkeypatch, discover):
    monkeypatch.delenv("BUGFIX_SKILLS_DIR", raising=False)
    monkeypatch.setenv("BUGFIX_SKILL_ALLOWLIST", "manual")
    root = tmp_path / ".claude/skills"
    write_skill(root, "systematic-debugging")
    write_skill(root, "manual", "profiles: bugfix\ndisable-model-invocation: true\n")
    write_skill(tmp_path / ".bugfix/skills", "legacy")
    write_skill(tmp_path / "extra", "explicit")
    skills = discover(tmp_path, extra_dirs=[tmp_path / "extra"], native=True)
    assert [s.name for s in skills] == ["explicit", "legacy"]


def test_receipts_distinguish_reads_failures_and_unconfirmed_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_TRACE", "summary")
    events = []
    recorder = open_recorder(tmp_path, "native", skill_events=events)
    recorder.begin("analysis", "", tickets=["D1"])
    recorder.message(SimpleNamespace(content=[
        {"id": "one", "name": "Skill", "input": {"skill": "demo:lookup", "args": "secret"}},
        {"id": "two", "name": "Read", "input": {"file_path": ".claude/skills/foo/SKILL.md"}},
        {"id": "three", "name": "Read", "input": {"file_path": "app.js"}},
        {"id": "four", "name": "Skill", "input": {"skill": "interrupted"}},
    ]))
    recorder.message(SimpleNamespace(content=[
        {"tool_use_id": "two", "is_error": False}, {"tool_use_id": "one", "is_error": True},
    ]))
    recorder.close()
    assert [(e["tool"], e["name"], e["status"]) for e in events] == [
        ("Skill", "demo:lookup", "failed"), ("Read", "foo", "succeeded"), ("Skill", "interrupted", "unconfirmed"),
    ]
    assert "secret" not in json.dumps(events)
    rows = [json.loads(line) for line in (tmp_path / "logs/native.jsonl").read_text().splitlines()]
    assert [r["status"] for r in rows if r["kind"] == "skill_usage"] == ["succeeded", "failed"]


def test_native_analysis_and_repair_use_plugin_without_body_injection(tmp_path, monkeypatch):
    import claude_agent_sdk as sdk

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_TRACE", "off")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
    write_skill(tmp_path / ".claude/skills", "systematic-debugging", "profiles: bugfix\n")
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        assert "Skill" in options.allowed_tools
        assert options.setting_sources == ["user", "project", "local"]
        assert {"type": "local", "path": str(package_skills_root())} in options.plugins
        system = prompt_text(options.system_prompt)
        assert "project-private-body" not in system and "Available package skills" not in system
        yield SimpleNamespace(content=[SimpleNamespace(id="call", name="Skill",
                                                       input={"skill": "systematic-debugging"})])
        yield SimpleNamespace(content=[SimpleNamespace(tool_use_id="call", is_error=False, content="OK")])
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                                num_turns=2, session_id="session", structured_output=_sdk_routed())

    monkeypatch.setattr(sdk, "query", query)
    report = run_analyst(work_dir=tmp_path, defect_batch=_batch(), code_knowledge=_knowledge(tmp_path),
                         project_integrations=True, apply_fix=False, artifact_dir=tmp_path / "out")
    assert report.tickets[0].analysisStatus == "completed"
    assert not report.skillDiscovery and not report.boundSkills
    assert report.skillUsage == [{"name": "systematic-debugging", "tool": "Skill", "status": "succeeded",
                                  "toolUseId": "call", "phase": "analysis", "ticketIds": ["D1"]}]
    project = load_project_mcp(tmp_path, [], full_access=True)
    run_claude_fix(FixRequest(work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_batch().tickets[0],
                              analysis={}, project_mcp=project))
    assert len(calls) >= 2
    assert project.skill_events[0]["phase"] == "repair"
    assert project.skill_events[0]["status"] == "succeeded"
