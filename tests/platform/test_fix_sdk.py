"""SDK fixer 必须返回执行和复核结果，不靠工作副本里的 Git diff。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.repair import VerificationRun
from bugfix_platform.sdk.fix import FixRequest, run_claude_fix
from bugfix_platform.sdk.project_mcp import ProjectMcp
from bugfix_platform.sdk.skill_inject import load_repair_skill, repair_skill_commands


def _ticket() -> BatchTicket:
    return BatchTicket(
        defectId="D1",
        title="preview glitch",
        pool="strict",
        expectQuality="explicit",
        observed="silent fail",
        expected="show error toast",
    )


def _install_fake_sdk(monkeypatch, options_cls, query_fn, result_message_cls):
    import sys
    import types

    fake = types.ModuleType("claude_agent_sdk")
    fake.ClaudeAgentOptions = options_cls
    fake.ResultMessage = result_message_cls
    fake.query = query_fn
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake)


def test_fix_drains_sdk_error_before_returning_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    drained = []

    class ResultMessage:
        is_error = True
        errors = ["model service rejected the request"]
        result = ""

    async def fake_query(*, prompt, options):
        yield ResultMessage()
        drained.append(True)

    _install_fake_sdk(monkeypatch, dict, fake_query, ResultMessage)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={},
    ))
    assert drained == [True]
    assert result.source == "sdk_fallback"
    assert "model service rejected the request" in result.detail


def test_run_claude_fix_keeps_edits_and_review_without_git(tmp_path: Path, monkeypatch, capsys):
    from claude_agent_sdk.types import AssistantMessage, TextBlock

    from bugfix_platform.sdk.trace import trace_output

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    work = tmp_path / "copy"
    (work / "src").mkdir(parents=True)
    (work / "src" / "a.ts").write_text("function handleFail() { return; }\n", encoding="utf-8")
    assert not (work / ".git").exists()
    review = {
        "semanticReview": "rethrow restores toast; fail path still visible in handleFail",
        "semanticReviewStatus": "passed",
        "semanticReviewExecuted": True,
        "commitMessage": "fix: surface handleFail errors (D1)",
    }

    class ResultMessage:
        pass

    class Result(ResultMessage):
        is_error = False
        result = json.dumps(review)
        errors: list[str] = []

    class Opts:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.cwd = kwargs.get("cwd")

    async def fake_query(*, prompt, options):
        assert options.kwargs["include_partial_messages"]
        Path(options.cwd, "src", "a.ts").write_text(
            "function handleFail() { throw e; }\n", encoding="utf-8"
        )
        yield AssistantMessage(content=[TextBlock(text="Updating the failure handler")], model="m")
        yield Result()

    _install_fake_sdk(monkeypatch, Opts, fake_query, ResultMessage)
    with trace_output("detailed"):
        result = run_claude_fix(
            FixRequest(
                work_dir=str(tmp_path / "repo"),
                ticket=_ticket(),
                analysis={"proposedFix": {"summary": "rethrow"}},
                worktree_path=str(work),
                artifact_dir=str(tmp_path / "art"),
            )
        )
    live = capsys.readouterr()
    assert "repair [D1]" in live.err
    assert "Updating the failure handler" in live.err
    assert result.ok
    assert result.source == "sdk"
    assert result.detail != "fix session produced empty diff"
    assert "rethrow restores toast" in str(result.payload.get("semanticReview") or "")
    assert result.payload.get("semanticReviewStatus") == "passed"
    assert result.payload.get("commitMessage") == review["commitMessage"]
    assert "throw e" in (work / "src" / "a.ts").read_text(encoding="utf-8")
    assert result.payload, "git-less work copy must not drop the SDK payload"


def _run_fix_with_review(tmp_path: Path, monkeypatch, review: dict) -> object:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    work = tmp_path / "copy"
    (work / "src").mkdir(parents=True)
    (work / "src" / "a.ts").write_text("function handleFail() { return; }\n", encoding="utf-8")

    class ResultMessage:
        pass

    class Result(ResultMessage):
        is_error = False
        result = json.dumps(review)
        errors: list[str] = []

    class Opts:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.cwd = kwargs.get("cwd")

    async def fake_query(*, prompt, options):
        Path(options.cwd, "src", "a.ts").write_text(
            "function handleFail() { throw e; }\n", encoding="utf-8"
        )
        yield Result()

    _install_fake_sdk(monkeypatch, Opts, fake_query, ResultMessage)
    return run_claude_fix(
        FixRequest(
            work_dir=str(tmp_path / "repo"),
            ticket=_ticket(),
            analysis={"proposedFix": {"summary": "rethrow"}},
            worktree_path=str(work),
            artifact_dir=str(tmp_path / "art"),
        )
    )


def test_negative_review_without_status_is_not_executed(tmp_path: Path, monkeypatch):
    result = _run_fix_with_review(
        tmp_path,
        monkeypatch,
        {"semanticReview": "修改仍未解决问题"},
    )
    assert result.payload.get("semanticReviewStatus") == "not_executed"
    blob = str(result.payload.get("semanticReview") or "")
    assert "修改仍未解决问题" in blob
    assert "missing" in blob.lower() or "status" in blob.lower()


def test_unknown_review_status_is_not_executed(tmp_path: Path, monkeypatch):
    result = _run_fix_with_review(
        tmp_path,
        monkeypatch,
        {
            "semanticReview": "looks fine",
            "semanticReviewStatus": "ok",
            "semanticReviewExecuted": True,
        },
    )
    assert result.payload.get("semanticReviewStatus") == "not_executed"
    blob = str(result.payload.get("semanticReview") or "")
    assert "ok" in blob.lower() or "unknown" in blob.lower()


@pytest.mark.parametrize("policy", ["strict", "allowlist", "full"])
def test_fix_exposes_only_the_declared_command_ids(tmp_path, monkeypatch, policy):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text(
        '```bash\nnpm run deploy\n```\n\n'
        '````markdown\n```repair-commands\n["wrong-example"]\n```\n````\n\n'
        '```repair-commands\n["npm", "run", "check preview"]\n```\n',
        encoding="utf-8",
    )
    skill = load_repair_skill(skill_file)
    calls = []
    log = tmp_path / "check.log"
    log.write_text("preview check output", encoding="utf-8")

    def execute(argv):
        calls.append(argv)
        return VerificationRun(command=list(argv), result="failed", exitCode=1, logRef=str(log))

    tool_name = "mcp__bugfix-repair-skill__run_command"
    business_tool = "mcp__business__search"
    project = ProjectMcp() if policy == "strict" else ProjectMcp(
        tools=(business_tool,) if policy == "allowlist" else (),
        full_access=policy == "full",
        servers={"business": (Path("."), {"type": "http", "url": "http://localhost:1/mcp"})},
    )

    async def fake_query(*, prompt, options):
        assert "Bash" in options["disallowed_tools"]
        assert options["cwd"] == str(tmp_path)
        assert tool_name in options["allowed_tools"]
        if policy != "strict":
            assert "business" in options["mcp_servers"]
        if policy == "allowlist":
            hook = options["hooks"]["PreToolUse"][0].hooks[0]
            assert await hook({"tool_name": tool_name}, None, None) == {}
            assert await hook({"tool_name": business_tool}, None, None) == {}
            denial = await hook({"tool_name": "mcp__business__other"}, None, None)
            assert denial["hookSpecificOutput"]["permissionDecision"] == "deny"
        handler = options["mcp_servers"]["bugfix-repair-skill"][0]
        for bad in ({"command_id": 2}, {"command_id": True}, {"command_id": 1, "argv": ["deploy"]}):
            assert (await handler(bad))["is_error"]
        result = await handler({"command_id": 1})
        payload = json.loads(result["content"][0]["text"])
        assert payload["result"] == "failed"
        assert payload["exitCode"] == 1
        assert payload["outputTail"] == "preview check output"
        yield SimpleNamespace(is_error=False, result="{}")

    _install_fake_sdk(monkeypatch, dict, fake_query, SimpleNamespace)
    sdk = sys.modules["claude_agent_sdk"]
    sdk.HookMatcher = SimpleNamespace
    sdk.tool = lambda *_: lambda handler: handler
    sdk.create_sdk_mcp_server = lambda *, name, tools: tools
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={},
        project_mcp=project, repair_skill=skill, execute_skill_command=execute,
    ))
    assert result.ok, result.detail
    assert calls == [("npm", "run", "check preview")]


@pytest.mark.parametrize("body", ['```repair-commands\nnpm run lint\n```', '```repair-commands\n["npm"]'])
def test_invalid_skill_command_declaration_is_rejected(tmp_path, body):
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError, match="repair_skill"):
        load_repair_skill(skill_file)


def test_project_skill_does_not_authorize_commands(tmp_path):
    from dataclasses import replace

    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text('```repair-commands\n["npm", "run", "lint"]\n```', encoding="utf-8")
    skill = load_repair_skill(skill_file)
    assert repair_skill_commands(replace(skill, source="claude_dir")) == ()
