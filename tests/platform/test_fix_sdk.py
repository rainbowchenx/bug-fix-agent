"""SDK fixer 必须返回执行和复核结果，不靠工作副本里的 Git diff。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugfix_contracts.defect_batch import BatchTicket
from bugfix_platform.sdk.fix import FixRequest, run_claude_fix
from bugfix_platform.sdk.skill_inject import load_repair_skill
from tests.platform.sdk_prompt import prompt_text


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


@pytest.mark.parametrize("script_only", [False, True])
def test_run_claude_fix_keeps_edits_and_review_without_git(tmp_path: Path, monkeypatch, capsys, script_only):
    from claude_agent_sdk.types import AssistantMessage, TextBlock, ToolUseBlock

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
        if script_only:
            edit = ToolUseBlock(id="s", name="Shell", input={"cmd": "node -e 'fs.writeFileSync(p,s)'"})
            yield AssistantMessage(content=[edit, edit], model="m")
        else:
            yield AssistantMessage(content=[
                ToolUseBlock(id=str(i), name=name, input={})
                for i, name in enumerate(("Read", "Glob", "Grep", "Edit", "Bash", "Write"))
            ], model="m")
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
    usage = result.usage
    assert (usage.readCalls, usage.grepGlobCalls, usage.editCalls, usage.shellCalls, usage.shellEditCalls) == (
        (0, 0, 0, 1, 1) if script_only else (1, 2, 2, 1, 0)
    )
    assert 0 <= usage.firstEditMs <= usage.elapsedMs - usage.afterLastEditMs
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


@pytest.mark.parametrize("reference", ["name", "path", None])
def test_fix_passes_user_repair_skill_reference_and_native_bash(tmp_path, monkeypatch, reference):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    skill_file = tmp_path / "SKILL.md"
    skill_file.write_bytes(b"References and arbitrary text. \xff")
    selected = load_repair_skill("business:preview" if reference == "name" else skill_file) if reference else None

    async def fake_query(*, prompt, options):
        assert options["cwd"] == str(tmp_path)
        if selected:
            assert {"Skill", "Bash", "PowerShell"} <= set(options["allowed_tools"])
            assert not ({"Bash", "PowerShell", "Shell"} & set(options["disallowed_tools"]))
            system = prompt_text(options["system_prompt"])
            assert "Required user repair Skill" in system
            assert "arbitrary text" not in system
            if reference == "name":
                assert "business:preview" in system
                assert "user" in options["setting_sources"]
            else:
                assert str(tmp_path) in options["add_dirs"]
                assert "SKILL.md" in system
        else:
            # 无 repair skill 时修复阶段仍有 shell（脚本/lint/test），只是没有 Skill 工具
            assert "PowerShell" in options["allowed_tools"]
            assert "Skill" not in options["allowed_tools"]
        yield SimpleNamespace(is_error=False, result='{"verificationToolIds":["toolu_example"]}')

    _install_fake_sdk(monkeypatch, dict, fake_query, SimpleNamespace)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={}, repair_skill=selected,
    ))
    assert result.ok, result.detail
    assert "verificationToolIds" not in result.payload


def test_fix_recovers_missing_report_without_tools_or_more_edits(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        if len(calls) == 1:
            body = "The edit is complete."
        else:
            assert options["resume"] == "repair-session"
            assert options["tools"] == []
            assert options["max_turns"] <= 2
            body = '{"semanticReviewStatus":"passed","semanticReview":"Existing edit restores route"}'
        yield SimpleNamespace(
            is_error=False, result=body, session_id="repair-session", num_turns=1,
        )

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={},
    ))
    assert result.ok, result.detail
    assert result.payload["semanticReviewStatus"] == "passed"
    assert len(calls) == 2


@pytest.mark.parametrize("status", ["pass", "passed_with_notes", "passed-with-notes", "PASS"])
def test_near_miss_review_status_does_not_rerun_the_whole_repair(tmp_path, monkeypatch, status):
    """模型把 ``passed`` 写成 ``pass`` / ``passed_with_notes`` 时不能整段重跑改码。

    实测（transport 20261204T094102Z-cca8）：3 张票因为 ``pass`` 被判
    ``_has_fix_report`` False → ``ValueError`` → ``ok=False`` → ``run_ticket``
    开全新会话复核一遍，浪费 $6.40 / 12.4 分钟。
    """
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        yield SimpleNamespace(
            is_error=False, session_id="repair-session", num_turns=3,
            result=json.dumps({
                "semanticReviewStatus": status,
                "semanticReviewExecuted": True,
                "semanticReview": "edit restores the expected behavior",
                "commitMessage": "fix: restore behavior (D1)",
            }),
        )

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={},
    ))
    assert result.ok, result.detail
    assert result.payload["semanticReviewStatus"] == "passed"
    assert len(calls) == 1, "主轮已给出可识别状态，不应再发补救轮"


def test_unknown_review_status_still_reruns_recovery(tmp_path, monkeypatch):
    """含义不确定的状态（``ok``）不能当 passed 放行 —— 仍走补救轮。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        if len(calls) == 1:
            body = json.dumps({
                "semanticReviewStatus": "ok", "semanticReviewExecuted": True,
                "semanticReview": "looks fine",
            })
        else:
            body = json.dumps({
                "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
                "semanticReview": "edit restores behavior",
            })
        yield SimpleNamespace(is_error=False, result=body, session_id="repair-session", num_turns=1)

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={},
    ))
    assert result.ok, result.detail
    assert len(calls) == 2
    assert result.payload["semanticReviewStatus"] == "passed"


def test_repair_session_pins_the_status_vocabulary_with_json_schema(tmp_path, monkeypatch):
    """改码主轮与补救轮都带 ``--json-schema``，状态词表在生成阶段就锁死。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        if len(calls) == 1:
            yield SimpleNamespace(is_error=False, result="The edit is complete.", session_id="s", num_turns=1)
            return
        yield SimpleNamespace(
            is_error=False, session_id="s", num_turns=1,
            result=json.dumps({
                "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
                "semanticReview": "edit restores behavior",
            }),
        )

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={},
    ))
    assert result.ok, result.detail
    assert len(calls) == 2
    for options in calls:
        schema = options["output_format"]
        assert schema["type"] == "json_schema"
        assert schema["schema"]["properties"]["semanticReviewStatus"]["enum"] == [
            "failed", "not_executed", "passed",
        ]


def test_fix_falls_back_to_text_json_when_cli_rejects_json_schema(tmp_path, monkeypatch):
    """CLI 不认 ``output_format`` 时退回纯文本 JSON，不能让整段改码白跑。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        if len(calls) == 1:
            raise ValueError("output_format: json-schema is not supported by this CLI")
        yield SimpleNamespace(
            is_error=False, session_id="s", num_turns=1,
            result=json.dumps({
                "semanticReviewStatus": "pass", "semanticReviewExecuted": True,
                "semanticReview": "edit restores behavior",
            }),
        )

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={},
    ))
    assert result.ok, result.detail
    assert len(calls) == 2
    assert "output_format" in calls[0] and "output_format" not in calls[1]
    assert result.payload["semanticReviewStatus"] == "passed"


def test_bugfix_fix_schema_env_disables_structured_output(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_FIX_SCHEMA", "0")
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        yield SimpleNamespace(
            is_error=False, session_id="s", num_turns=1,
            result=json.dumps({
                "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
                "semanticReview": "edit restores behavior",
            }),
        )

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={},
    ))
    assert result.ok, result.detail
    assert "output_format" not in calls[0]


def test_review_fields_explain_their_distinct_sources_with_matching_examples():
    from bugfix_platform.sdk.fix import _REVIEW_SCHEMA, _FIX_SYSTEM_PROMPT

    for field, source in [("targetQuote", "ticket"), ("changedLine", "diff")]:
        description = _REVIEW_SCHEMA["properties"][field]["description"]
        assert source in description and description in _FIX_SYSTEM_PROMPT
    assert "counterexample" in _REVIEW_SCHEMA["properties"]["semanticReview"]["description"]


@pytest.mark.parametrize("reason", [
    "Unknown whether the success callback also fires on a partial download",
    "Cannot tell whether the exported interval or only its display is wrong",
])
@pytest.mark.parametrize("executed", [False, True])
def test_explicit_unresolved_review_is_not_retried_as_bad_format(tmp_path, monkeypatch, reason, executed):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "stub")
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        yield SimpleNamespace(
            result=json.dumps({"semanticReviewStatus": "not_executed",
                               "semanticReviewExecuted": executed, "semanticReview": reason}),
            is_error=False, session_id="original", num_turns=1,
        )

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(),
        analysis={}, review_diff=lambda: "@@ -1 +1 @@\n+display();",
    ))
    assert result.payload["semanticReviewStatus"] == "not_executed"
    assert reason in result.payload["semanticReview"]
    assert len(calls) == 1


def test_engineering_retry_uses_existing_diagnostics_and_retains_probe_goal():
    from bugfix_platform.sdk.fix import _build_fix_prompt

    prompt = _build_fix_prompt(FixRequest(work_dir=".", worktree_path=".", ticket=_ticket(), analysis={
        "engineeringRetry": {"failedChecks": ["lint"]}, "retryFeedback": ["no-empty-function"],
        "localCheckOptions": ["probe.cjs"], "suggestedVerify": {"behavior": {"triggerStatus": "needs_probe"}},
    }))
    assert "Correct the existing patch" in prompt and "Skip npx" in prompt
    assert "no-empty-function" in prompt and "late completion" in prompt and "fail before" in prompt


def test_fix_prompt_prioritizes_actionable_changes_without_losing_prior_feedback():
    from bugfix_platform.sdk.fix import _build_fix_prompt

    analysis = {
        "analysisUsage": {"billingSessionCosts": {"private-id": 2}},
        "currentTarget": "show error toast",
        "localization": {"candidates": [{"snippet": "oldToast();"}]},
        "proposedFix": {"targetFiles": ["toast.vue"]},
        "retryFeedback": ["preserve the retry path"],
        "verifiedReferences": [{"snippet": "onFailure()"}],
    }
    prompt = _build_fix_prompt(FixRequest(work_dir=".", worktree_path=".", ticket=_ticket(), analysis=analysis))
    assert "private-id" not in prompt
    assert prompt.index("preserve the retry path") < prompt.index("toast.vue") < prompt.index("oldToast();")
    assert "onFailure()" in prompt and "analysisUsage" in analysis


@pytest.mark.parametrize("case", ["pass", "missing", "bad_line", "failed", "substantive", "missing_info", "disabled"])
def test_runtime_only_independent_review(tmp_path, monkeypatch, case):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "stub")
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        report = dict(targetQuote="show error toast", targetCoverage="covered")
        if case == "missing" and len(calls) == 1:
            yield SimpleNamespace(session_id="s", is_error=False, result="Edit complete", num_turns=1)
            return
        if len(calls) == 1:
            report.update(semanticReviewStatus="not_executed", semanticReviewExecuted=False,
                          semanticReview="Toast shown on failure. Browser tests unavailable.",
                          changedLine="toast();", commitMessage="fix: toast",
                          reviewBlocker="substantive" if case == "substantive" else "runtime_only")
            if case == "missing_info":
                report["targetCoverage"] = "missing_info"
        else:
            assert "resume" not in options and options["tools"] == []
            assert options["strict_mcp_config"] and not options.get("plugins")
            assert "[A1] +toast();" in prompt
            if case != "missing":
                assert "Browser tests unavailable" in prompt
            assert "specific source evidence" in prompt
            report.update(semanticReviewStatus="failed" if case == "failed" else "passed",
                          semanticReviewExecuted=True, semanticReview="Reviewed success and error paths",
                          changedLineRef="A8" if case == "bad_line" else "A1")
        yield SimpleNamespace(session_id="s", is_error=False, result=json.dumps(report), num_turns=1)

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(),
        analysis={"localization": {"notes": "specific source evidence"}}, allow_independent_review=case != "disabled",
        review_diff=lambda: "@@ -1 +1 @@\n-silent();\n+toast();",
    ))
    assert result.ok
    assert len(calls) == 1 + int(case in ("pass", "missing", "bad_line", "failed"))
    assert result.usage.independentReviews == len(calls) - 1
    if case != "missing":
        assert result.payload["commitMessage"] == "fix: toast"
    expected = {"pass": "passed", "missing": "passed", "failed": "failed"}
    assert result.payload["semanticReviewStatus"] == expected.get(case, "not_executed")


def test_probe_guard_matches_only_allocated_worktree_paths(tmp_path):
    import anyio
    from bugfix_contracts.analysis_report import RepairUsage
    from bugfix_platform.sdk.repair_progress import RepairProgress

    name = ".bugfix-attempt-probe.mjs"
    progress = RepairProgress(RepairUsage(), worktree=tmp_path, probe_paths=(name,))

    def write(path):
        event = dict(tool_name="Write", tool_input={"file_path": str(path)})
        return anyio.run(progress.before, event, None, None)

    for path in (name, tmp_path / name, "tests/probe.js", "src/main.js"):
        assert not write(path)
    for path in (".bugfix-probe-other.mjs", tmp_path / "src" / name):
        result = write(path)["hookSpecificOutput"]
        assert result["permissionDecision"] == "deny"
        assert name in result["permissionDecisionReason"]


def test_fix_progress_limits_only_repeated_investigations():
    import anyio
    from bugfix_contracts.analysis_report import RepairUsage
    from bugfix_platform.sdk.repair_progress import RepairProgress

    usage = RepairUsage()
    progress = RepairProgress(usage)

    async def exercise():
        for i in range(20):
            event = dict(tool_name="Bash", tool_input={"command": f"git show HEAD~{i}"}, tool_response=str(i))
            assert not await progress.before(event, None, None)
            result = await progress.after(event, None, None)
            if i in (4, 9, 19):
                assert result["hookSpecificOutput"]["additionalContext"]
        assert usage.investigationReminders == 3
        await progress.after(event, None, None)
        assert (await progress.before(event, None, None))["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert usage.duplicateInvestigationsBlocked == 1
        for _ in range(80):
            edit = {"tool_name": "Edit"}
            assert not await progress.before(edit, None, None)
            await progress.after(edit, None, None)
        assert not await progress.before(event, None, None)
        assert usage.investigationCalls == 21
        read = dict(tool_name="Read", tool_input={"file_path": "a.js"})
        for text in ("first", "changed"):
            await progress.after({**read, "tool_response": text}, None, None)
        assert not await progress.before(read, None, None)
        await progress.after({**read, "tool_response": "changed"}, None, None)
        assert (await progress.before(read, None, None))["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert not await progress.before(dict(tool_name="Read", tool_input={"file_path": "a.js", "offset": 2}), None, None)

    anyio.run(exercise)


def test_edit_prompt_compacts_only_identical_context_and_checks_deciding_facts():
    from bugfix_platform.sdk.fix import _build_fix_prompt, _FIX_SYSTEM_PROMPT

    t = _ticket()
    analysis = {
        "ticket": {"title": t.title, "expected": t.expected, "steps": "alternate steps"},
        "inputRevision": {"observed": t.observed, "expected": "previous goal", "feedbackText": "retry once"},
        "rootCause": {"questions": [{"reason": "check error status"}], "openQuestions": ["check error status"]},
    }
    prompt = _build_fix_prompt(FixRequest(work_dir=".", worktree_path=".", ticket=t, analysis=analysis))
    body = json.loads(next(line[10:] for line in prompt.splitlines() if line.startswith("analysis: ")))
    assert body["ticket"] == {"steps": "alternate steps"}
    assert body["inputRevision"] == {"expected": "previous goal", "feedbackText": "retry once"}
    assert prompt.count("check error status") == 1
    assert "verification or follow_up" in _FIX_SYSTEM_PROMPT
    assert "required project rules" in _FIX_SYSTEM_PROMPT
    assert "related test" in _FIX_SYSTEM_PROMPT
    assert analysis["ticket"]["expected"] == t.expected and analysis["rootCause"]["openQuestions"]


def test_fix_handoff_locates_only_unique_current_lines_without_mutation(tmp_path):
    from bugfix_platform.sdk.fix import _build_fix_prompt

    (tmp_path / "mod").mkdir()
    (tmp_path / "mod/a.vue").write_text("before\n    unique\nrepeat\n  repeat")
    ref = dict(repoPath="mod", path="a.vue", snippet="unique")
    analysis = {"verifiedReferences": [ref], "localization": {"candidates": [
        dict(ref, why="trigger"), dict(ref, snippet="repeat"), dict(ref, snippet="removed"),
    ]}}
    prompt = _build_fix_prompt(FixRequest(work_dir=".", worktree_path=str(tmp_path), ticket=_ticket(), analysis=analysis))
    body = json.loads(next(line[10:] for line in prompt.splitlines() if line.startswith("analysis: ")))
    first, ambiguous, removed = body["localization"]["candidates"]
    assert first["currentLines"] == [2, 2] and first["why"] == "trigger"
    assert "snippet" not in first and first["quotedIn"] == "verifiedReferences[0]"
    assert ambiguous["currentLines"] == removed["currentLines"] == "unconfirmed; Read current source"
    assert "currentLines" not in ref and analysis["localization"]["candidates"][0]["snippet"] == "unique"


def test_repair_usage_combines_retries_without_edit():
    from bugfix_contracts.analysis_report import RepairUsage

    wait = RepairUsage(elapsedMs=100, readCalls=2)
    edit = RepairUsage(elapsedMs=200, firstEditMs=30, afterLastEditMs=10, shellCalls=1, shellEditCalls=1)
    combined = wait.plus(edit).plus(wait)
    assert combined.firstEditMs == 130 and combined.afterLastEditMs == 110
    assert combined.readCalls == 4 and combined.shellEditCalls == 1
    assert combined.plus(edit).afterLastEditMs == 10
    assert wait.plus(wait).firstEditMs is None


@pytest.mark.parametrize("native", [True, False])
def test_recover_changed_line_from_current_diff_only(tmp_path, monkeypatch, native):
    """01009: the report copied the JS expression but omitted the Vue attribute quote."""
    from bugfix_platform.sdk.fix import target_review_gap

    monkeypatch.setenv("ANTHROPIC_API_KEY", "stub")
    monkeypatch.setenv("BUGFIX_FIX_SCHEMA", "1" if native else "0")
    changed = 'border: leftBarBorder, transition: transitionWidth}"'
    diff = '@@ -43 +43 @@\n-  border: leftBarBorder, transaction: transitionWidth}"\n+  ' + changed
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        report = {"semanticReviewStatus": "passed", "semanticReviewExecuted": True,
                  "targetQuote": "show error toast", "semanticReview": "Restores the transition on reset."}
        if len(calls) == 1:
            report["changedLine"] = changed[:-1]
        else:
            assert options["tools"] == [] and options["resume"] == "original"
            assert "[A1] +  " + changed in prompt and "[D1] -" in prompt
            assert "omitted the final character" in prompt
            if native:
                assert "changedLineRef" in options["output_format"]["schema"]["properties"]
                assert "changedLineRef" not in calls[0]["output_format"]["schema"]["properties"]
            report["changedLineRef"] = "A1"
        yield SimpleNamespace(session_id="original", is_error=False, result="" if native else json.dumps(report),
                              structured_output=report if native else None)

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    result = run_claude_fix(FixRequest(work_dir=str(tmp_path), worktree_path=str(tmp_path),
                                       ticket=_ticket(), analysis={}, review_diff=lambda: diff))
    assert result.ok and len(calls) == 2
    assert result.payload["changedLine"] == changed
    assert not target_review_gap(_ticket(), result.payload, diff)
    assert target_review_gap(_ticket(), result.payload, diff.replace("transition:", "opacity:"))


def test_recovery_refs_exclude_metadata_context_and_truncated_changes():
    from bugfix_platform.sdk.fix import _numbered_diff, _parse_semantic_review, target_review_gap

    diff = ("--- a/a.js\n+++ b/a.js\n@@ -1 +1 @@\n-old();\n+fixed();\n context\n+}\n"
            "diff --git a/b.js b/b.js\n--- a/b.js\n+++ b/b.js\n@@ -1 +1 @@\n-other();\n+second();\n"
            "+" + "x" * 16000 + "\n+hidden();")
    excerpt, refs = _numbered_diff(diff)
    assert refs == {"D1": "old();", "A1": "fixed();", "D2": "other();", "A2": "second();"}
    assert len(excerpt) <= 16000 and "hidden" not in excerpt
    report = {"semanticReviewStatus": "passed", "semanticReviewExecuted": True,
              "targetQuote": "show error toast", "semanticReview": "reason", "changedLineRef": "D2"}
    assert _parse_semantic_review([json.dumps(report)], refs)["changedLine"] == "other();"
    assert "changedLine" not in _parse_semantic_review([json.dumps(report)])
    for ref in ("A3", "unknown", ["A1"], "D1"):
        invalid = dict(report, changedLineRef=ref, changedLine="fixed();")
        review = _parse_semantic_review([json.dumps(invalid)], refs)
        assert "changedLine" in target_review_gap(_ticket(), review, diff)
    wrong = _parse_semantic_review([json.dumps(dict(report, targetQuote="unrelated"))], refs)
    assert "targetQuote" in target_review_gap(_ticket(), wrong, diff)


def test_review_scope_and_focused_test_survive_sdk_parsing(tmp_path, monkeypatch):
    result = _run_fix_with_review(tmp_path, monkeypatch, {
        "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
        "semanticReview": "The failure is propagated but the caller still hangs.",
        "targetCoverage": "partial", "behaviorCommand": ["node", "test/fail.cjs"],
    })
    assert result.payload["semanticReviewStatus"] == "failed"
    assert result.payload["targetCoverage"] == "partial"
    assert result.payload["behaviorCommand"] == ["node", "test/fail.cjs"]


def test_behavior_loss_vetoes_positive_target_review():
    import json
    from bugfix_platform.sdk.fix import _parse_semantic_review, _REVIEW_SCHEMA, _RECOVERY_SCHEMA

    for schema in (_REVIEW_SCHEMA, _RECOVERY_SCHEMA):
        assert "existingBehavior" in schema["required"]
    for behavior, expected in [("regression", "failed"), ("uncertain", "not_executed"),
                               ("requested_change", "passed"), ("preserved", "passed")]:
        result = _parse_semantic_review([json.dumps({
            "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
            "semanticReview": "reviewed adjacent behavior", "targetCoverage": "covered",
            "existingBehavior": behavior,
        })])
        assert result["status"] == expected
        if expected != "passed":
            assert result["withheld"]
