"""Regression coverage for unattended triage, editing and project-native checks."""
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugfix_platform.agents.analyst import verify
from bugfix_platform.agents.cartographer.verify import detect_verify_commands, unsafe_reason
from bugfix_platform.sdk import fix, analyze, cartography
from tests.platform.test_analyze_sdk import _install_fake_sdk, _sdk_ticket
from tests.platform.test_repair_entry import _batch, _knowledge, run_analyst


@pytest.mark.parametrize("status,executed", [("not_executed", False), ("passed", False), (None, None)])
def test_review_not_performed_never_commits(tmp_path, monkeypatch, status, executed):
    from tests.platform.test_batch_worktree import _pass_platform_checks, git
    from tests.platform.test_platform_checks import GOOD, _delivery

    _pass_platform_checks(monkeypatch)
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    original = fix.FixResult

    def no_review(**kwargs):
        kwargs["payload"].update(semanticReviewStatus=status, semanticReviewExecuted=executed)
        return original(**kwargs)

    calls = []
    monkeypatch.setattr(fix, "FixResult", no_review)
    ticket = _delivery(tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n", deps=False, requests=calls)
    assert len(calls) == 1
    assert ticket.outcome == "plan_only" and not ticket.repairShas and not ticket.patch
    assert ticket.diagnosticPatch and "semantic" in ticket.deliveryError.lower()
    checkout = Path(calls[0].worktree_path)
    assert git(checkout, "rev-parse", "HEAD") == ticket.baselineShas["."]
    assert (checkout / "src/a.js").read_text(encoding="utf-8") == GOOD


def test_one_report_only_recovery_for_missing_judgment(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    calls = []

    class ResultMessage(SimpleNamespace):
        pass

    async def query(*, prompt, options):
        calls.append(options)
        reviewed = len(calls) == 2
        yield ResultMessage(result="", session_id="edit", is_error=False, structured_output={
            "semanticReviewExecuted": reviewed,
            "semanticReviewStatus": "passed" if reviewed else "not_executed",
            "semanticReview": "Changed line 4 restores retry" if reviewed else "pending",
        })

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = fix.run_claude_fix(fix.FixRequest(work_dir=str(tmp_path), worktree_path=str(tmp_path),
                                               ticket=_sdk_ticket(), analysis={}))
    assert len(calls) == 2 and calls[1]["tools"] == [] and calls[1]["resume"] == "edit"
    assert result.ok and result.payload["semanticReviewStatus"] == "passed"


def test_empty_signal_is_recorded_without_spending_an_analysis_call(tmp_path):
    from bugfix_contracts.defect_batch import SourceDocument

    batch = _batch()
    batch.tickets[0] = batch.tickets[0].model_copy(update={
        "sourceDocument": SourceDocument(recordId="empty", sha256="empty", fields={"severity": "high"}),
        "title": "问题待补充", "observed": "无", "expected": "", "steps": None,
    })
    report = run_analyst(work_dir=tmp_path, defect_batch=batch, code_knowledge=_knowledge(tmp_path),
                         analyze_fn=lambda r: pytest.fail("no analysis target"),
                         fix_fn=lambda r: pytest.fail("no edit target"), apply_fix=True)
    ticket = report.tickets[0]
    assert ticket.outcome == "needs_ticket_info" and ticket.blockers.missingInfo
    assert not ticket.actionability["allowed"]


def test_missing_information_is_a_valid_short_answer(tmp_path, monkeypatch):
    from tests.platform.test_pilot_regressions import analyze as run

    short = {"outcome": "needs_ticket_info", "blockers": {"kind": "needs_ticket_info",
             "detail": "缺少出现异常的设备型号及异常现象"}}
    result, calls, _ = run(tmp_path, monkeypatch, [(short, 1, "success")])
    assert len(calls) == 1 and result.source == "sdk"
    assert result.payload["outcome"] == "needs_ticket_info"
    assert not result.payload["proposedFix"] and not result.payload["rootCause"]["claims"]


def test_unattended_prompts_keep_missing_information_and_decide_implementation():
    for prompt in (cartography._SYSTEM_PROMPT, analyze._SYSTEM_PROMPT, fix._FIX_SYSTEM_PROMPT):
        assert "unattended" in prompt.lower()
    assert "Investigate EVERY" not in cartography._SYSTEM_PROMPT
    assert "waiting_feedback" in cartography._SALVAGE_PROMPT
    assert "one recommended" in analyze._SYSTEM_PROMPT


def package(directory, **fields):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "package.json").write_text(json.dumps({"name": "web", **fields}), encoding="utf-8")


def test_vue_cli_stack_and_manager_selected_per_workspace(tmp_path):
    from bugfix_platform.agents.cartographer.detect import detect_cartography_profile
    from bugfix_contracts.code_knowledge import RepoRoot

    package(tmp_path, dependencies={"vue": "^2.7.0", "@vue/cli-service": "5", "electron": "31"},
            packageManager="pnpm@9.1.2", workspaces=["apps/admin"], scripts={"lint": "vue-cli-service lint"})
    package(tmp_path / "apps/admin", dependencies={"vue": "3.4.0", "vite": "5", "typescript": "5"},
            scripts={"typecheck": "vue-tsc --noEmit", "test:unit": "vitest run"})
    _, hints, tech = detect_cartography_profile(tmp_path, [RepoRoot(path=".")])
    assert {"vue2", "vue3", "vue-cli", "vite", "electron"} <= set(tech["frameworks"])
    assert "typescript" in tech["languages"] and any("apps/admin" in h for h in hints)
    commands = {(c.cwd, c.kind): c.command for c in detect_verify_commands(tmp_path, [tmp_path])}
    assert commands[".", "lint"] == "vue-cli-service lint --no-fix"
    assert commands["apps/admin", "compile"] == "pnpm run typecheck"
    assert commands["apps/admin", "test"] == "pnpm run test:unit"
    assert unsafe_reason(commands[".", "lint"], tmp_path) is None


def test_pnpm_workspace_checks_skip_unrelated_package(tmp_path, monkeypatch):
    from bugfix_platform.agents.cartographer.detect import detect_cartography_profile
    from bugfix_contracts.code_knowledge import RepoRoot

    source, checkout = tmp_path / "source", tmp_path / "worktree"
    source.mkdir()
    (source / "pnpm-workspace.yaml").write_text("packages:\n  - 'apps/*'\n  - '!apps/demo'\n", encoding="utf-8")
    for name in ("desktop", "admin", "demo"):
        folder = "apps/" + name
        package(source / folder, dependencies={"electron": "30"}, scripts={"test": "vitest run"})
        (checkout / folder).mkdir(parents=True)
    _, _, tech = detect_cartography_profile(source, [RepoRoot(path=".")])
    assert "electron" in tech["frameworks"]
    knowledge = _knowledge(source)
    knowledge.verifyCommands = detect_verify_commands(source, [source])
    assert {c.cwd for c in knowledge.verifyCommands} == {"apps/desktop", "apps/admin"}
    assert all(c.command == "pnpm run test" for c in knowledge.verifyCommands)
    called = []
    monkeypatch.setattr(verify, "command_check", lambda command, *a, **kw: called.append(command.cwd))
    verify.platform_checks(knowledge, checkout, source, [(".", "apps/admin/style.css")], tmp_path / "logs")
    assert called == ["apps/admin"]


def test_unattended_checks_do_not_run_watch_or_mutating_hooks(tmp_path):
    package(tmp_path, scripts={"test:unit": "vitest --watch", "lint": "eslint .",
                               "prelint": "eslint --fix .", "compile": "tsc"})
    assert detect_verify_commands(tmp_path, [tmp_path]) == []


def test_no_typescript_required_for_plain_javascript(tmp_path):
    for name, body in [("src", "export const x = 1;"), ("wt", "export const x = (1;")]:
        folder = tmp_path / name
        package(folder, type="module")
        (folder / "main.js").write_text(body, encoding="utf-8")
    runs = verify.syntax_check(tmp_path / "wt", tmp_path / "src", [(".", "main.js")], tmp_path / "logs")
    assert runs[0].result == "failed"
    (tmp_path / "wt/main.js").write_text("export const x = 2;", encoding="utf-8")
    assert verify.syntax_check(tmp_path / "wt", tmp_path / "src", [(".", "main.js")],
                               tmp_path / "logs")[0].result == "passed"


def test_missing_vue_compiler_never_creates_a_false_pass(tmp_path):
    package(tmp_path, dependencies={"vue": "^3.4.0"})
    (tmp_path / "a.vue").write_text("<template><div/></template>", encoding="utf-8")
    runs = verify.syntax_check(tmp_path, tmp_path, [(".", "a.vue")], tmp_path / "logs")
    assert runs[0].result == "blocked"


def test_pass_without_review_text_is_not_approval():
    response = json.dumps({"semanticReviewStatus": "passed", "semanticReviewExecuted": True})
    assert fix._parse_semantic_review([response])["status"] == "not_executed"


def test_repair_timeout_stops_with_usage(tmp_path, monkeypatch):
    import anyio

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_FIX_TIMEOUT_SECONDS", "0.05")

    class ResultMessage(SimpleNamespace):
        pass

    async def query(*, prompt, options):
        await anyio.sleep(0.5)
        yield ResultMessage(result="", session_id="unused", is_error=False)

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = fix.run_claude_fix(fix.FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_sdk_ticket(), analysis={},
    ))
    assert not result.ok and "timeout" in result.detail
    assert result.usage.sdkCalls == 1


def test_timeout_preserves_diff_and_restores_batch(tmp_path, monkeypatch):
    from tests.platform.test_batch_worktree import git
    from tests.platform.test_platform_checks import GOOD, _delivery

    original = fix.FixResult

    def interrupted(**kwargs):
        return original(ok=False, source="sdk_fallback", payload={}, detail="repair timeout")

    calls = []
    monkeypatch.setattr(fix, "FixResult", interrupted)
    ticket = _delivery(tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n", deps=False, requests=calls)
    assert len(calls) == 1
    assert ticket.diagnosticPatch and not ticket.repairShas and "timeout" in ticket.deliveryError
    checkout = Path(calls[0].worktree_path)
    assert git(checkout, "rev-parse", "HEAD") == ticket.baselineShas["."]
    assert (checkout / "src/a.js").read_text(encoding="utf-8") == GOOD


@pytest.mark.skipif(not shutil.which("npm") or not shutil.which("node"), reason="Node and npm required")
def test_real_unit_command_detects_regression_and_repair(tmp_path):
    broken, repaired = tmp_path / "broken", tmp_path / "repaired"
    for folder, value in [(broken, "false"), (repaired, "true")]:
        package(folder, scripts={"test:unit": "node --test"})
        (folder / "a.test.cjs").write_text(
            "require('node:test')('guard', () => require('node:assert')(require('./guard.cjs')));",
            encoding="utf-8",
        )
        (folder / "guard.cjs").write_text("module.exports = " + value, encoding="utf-8")
    command, = detect_verify_commands(broken, [broken])
    good = verify.command_check(command, repaired, broken, tmp_path / "good")
    assert good.result == "passed", Path(good.logRef).read_text(encoding="utf-8")
    bad = verify.command_check(command, broken, repaired, tmp_path / "bad")
    assert bad.result == "failed", Path(bad.logRef).read_text(encoding="utf-8")


def test_only_detected_test_scripts_can_gate_delivery(tmp_path):
    from bugfix_platform.agents.cartographer.verify import merge_verify_commands, expand

    package(tmp_path, scripts={"test:unit": "jest", "test:bugfix": "jest --outputFile out"})
    command, = detect_verify_commands(tmp_path, [tmp_path])
    assert merge_verify_commands([command], [{"id": command.id, "remove": True}]) == [command]
    package(tmp_path, scripts={"test:unit": "jest", "pretest:unit": "node prepare.js"})
    assert expand(command, tmp_path)[1]
    assert not detect_verify_commands(tmp_path, [tmp_path])


def test_calibration_reuses_completed_trials(tmp_path, monkeypatch):
    from bugfix_platform.agents.cartographer import handoff
    from bugfix_platform.agents.cartographer.match_payload import normalize_group_matches

    package(tmp_path, scripts={"test:unit": "vitest run"})
    baseline = _knowledge(tmp_path)
    command, = detect_verify_commands(tmp_path, [tmp_path])
    baseline.verifyCommands = [command.model_copy(update={"trial": "passed"})]
    group = normalize_group_matches({}, requested_ids=set())
    group.shared = {"verifyCommands": [{"id": "lint", "kind": "lint", "command": "eslint ."}]}
    calls = []

    def record(work_dir, commands, timeout):
        calls.extend(c.id for c in commands)
        return commands

    monkeypatch.setattr(handoff, "trial_run", record)
    merged = handoff._merge_enrichment(baseline, {}, tickets=[], group=group)
    assert calls == ["lint"]
    assert merged["verifyCommands"][0]["trial"] == "passed"


@pytest.mark.parametrize("single_string", [False, True])
def test_valid_gap_only_group_is_complete_without_candidates(tmp_path, monkeypatch, single_string):
    from bugfix_platform.agents.cartographer import handoff

    baseline = _knowledge(tmp_path)
    defect_id = baseline.defectCodeMatches[0].defectId
    question = "缺少触发异常的操作，无法确定验收目标。"
    response = cartography.CartographyResponse(parsed={"defectCodeMatches": [{
        "defectId": defect_id, "investigationDisposition": "waiting_feedback",
        "candidates": [], "openQuestions": question if single_string else [question],
    }]})
    monkeypatch.setattr(handoff, "has_credentials", lambda: True)
    monkeypatch.setattr(handoff, "query_cartography", lambda *args, **kwargs: response)
    result = handoff.run_claude_cartography(cartography.CartographyRequest(
        str(tmp_path), _batch(), baseline, investigation_only=True, artifact_dir=tmp_path,
    ))
    match, = result.knowledge.defectCodeMatches
    assert match.investigationDisposition == "waiting_feedback" and not match.candidates
    assert match.openQuestions == [question]
    assert match.investigationStatus == "complete" and not result.knowledge.partial


def test_prompt_collapses_duplicate_locations_without_losing_citations():
    from bugfix_platform.sdk.analyze_evidence import prompt_investigation

    ref = {"evidenceId": "a2:1", "path": "a.js", "claim": "handler skips reset", "snippet": "return;"}
    original = {"verifiedReferences": [ref], "candidates": [
        {"path": "a.js", "why": ref["claim"]}, {"path": "a.js", "symbol": "reset"},
        {"path": "a.js", "repoPath": "other"},
    ]}
    compact, _ = prompt_investigation(original)
    assert compact["candidates"] == original["candidates"][1:]
    assert compact["verifiedReferences"] == [ref]
    assert len(original["candidates"]) == 3


def test_unit_script_with_no_executed_cases_is_blocked(tmp_path, monkeypatch):
    package(tmp_path, scripts={"test": "vitest run"})
    command, = detect_verify_commands(tmp_path, [tmp_path])
    monkeypatch.setattr(verify, "run_command", lambda *a, **kw: ("passed", 0, "No test files found, exiting with code 0"))
    assert verify.command_check(command, tmp_path, tmp_path, tmp_path / "logs").result == "blocked"


@pytest.mark.parametrize("version", ["2", "3"])
def test_vue_workspace_loads_matching_template_compiler(tmp_path, version):
    source, checkout = tmp_path / "source", tmp_path / "wt"
    app = source / "apps" / "desktop"
    package(app, dependencies={"vue": "^" + version + ".0.0"})
    name = "vue-template-compiler" if version == "2" else "@vue/compiler-sfc"
    compiler = app / "node_modules" / name
    package(compiler)
    (compiler / "index.js").write_text(
        "exports.parseComponent = text => ({template: {start: 0, content: text}});"
        "exports.compile = text => ({errors: text.includes('BAD') ? ['broken'] : []});"
        if version == "2" else
        "exports.parse = text => ({descriptor: {}, errors: text.includes('BAD') ? [{message: 'broken'}] : []});",
        encoding="utf-8",
    )
    rel = "apps/desktop/Page.vue"
    (source / rel).write_text("<template><div/></template>", encoding="utf-8")
    (checkout / rel).parent.mkdir(parents=True)
    (checkout / rel).write_text("<template>BAD</template>", encoding="utf-8")
    runs = verify.syntax_check(checkout, source, [(".", rel)], tmp_path / "logs")
    assert runs[0].result == "failed"


def test_ticket_quality_distinguishes_empty_input_from_visual_or_feedback_evidence(tmp_path):
    from bugfix_contracts.repair import InputRevision
    from bugfix_platform.agents.analyst.attempt import _ticket_gaps

    ticket = _batch().tickets[0].model_copy(update={
        "title": "待补充", "observed": "无", "expected": None, "steps": None,
        "attachmentRefs": [], "sourceDocument": None,
    })
    empty = InputRevision(revisionId="r1", defectId=ticket.defectId)
    assert _ticket_gaps(ticket, None, empty)
    assert not _ticket_gaps(ticket.model_copy(update={"attachmentRefs": ["error.png"]}), None, None)
    assert not _ticket_gaps(ticket.model_copy(update={"title": "导出按钮点击无响应"}), None, None)
    match = _knowledge(tmp_path).defectCodeMatches[0]
    match.investigationDisposition = "waiting_feedback"
    match.investigationStatus = "complete"
    match.storageStatus = "saved"
    match.openQuestions = ["缺少发生异常的操作入口，无法区分导出和回放。"]
    vague = ticket.model_copy(update={"title": "时间错误"})
    assert _ticket_gaps(vague, match, empty) == match.openQuestions
    assert not _ticket_gaps(vague, match, empty.model_copy(update={"feedbackText": "导出录像早一小时"}))
