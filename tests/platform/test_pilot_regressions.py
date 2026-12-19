"""Cross-layer regression cases for the hitoolsdelivery pilot."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugfix_contracts.analysis_report import AnalysisUsage, SdkUsage
from bugfix_contracts.code_knowledge import VerifyCommand
from bugfix_platform.agents.analyst import verify
from bugfix_platform.agents.analyst.attempt import _ticket_cost_payload
from bugfix_platform.sdk.analyze import AnalyzeRequest, run_claude_analyze
from bugfix_platform.sdk.analyze_validate import validate_analysis_candidate
from bugfix_platform.sdk.turn_budget import TicketTurnBudget
from tests.platform.test_analyze_sdk import _install_fake_sdk, _sdk_routed, _sdk_ticket


@pytest.mark.parametrize("text", [
    "ESLint couldn't find an eslint.config.js file.",
    "error TS5058: The specified path does not exist: 'tsconfig.json'.",
    "Oops! Something went wrong!",
    'Traceback (most recent call last):\n  File "plugin.py", line 3\nRuntimeError: load failed',
    "npm run lint\nfailed to load plugin",
])
def test_environment_failure_never_counts_as_existing_lint(tmp_path, monkeypatch, text):
    monkeypatch.setattr(verify, "run_command", lambda *a, **kw: ("failed", 2, text))
    check = verify.command_check(VerifyCommand(id="lint", kind="lint", command="eslint ."),
                                 tmp_path, tmp_path, tmp_path / "scratch")
    assert check.result == "blocked"


def test_eslint_stylish_compares_diagnostics_by_file():
    before = "src/a.js\n  2:3  error  missing x\nsrc/b.js\n  5:1  error  missing y"
    shifted = before.replace("2:3", "12:3")
    swapped = before.replace("a.js", "c.js").replace("b.js", "a.js").replace("c.js", "b.js")
    assert not verify._added_problems(before, shifted)
    assert verify._added_problems(before, swapped)


def candidate(ref="C1"):
    return {
        "outcome": "plan_only", "confidence": "low",
        "rootCause": {"summary": "early reset", "claims": [{"claimId": "C1", "statement": "reset"}],
                      "questions": [{"id": "q1", "kind": "blocking", "reason": "which device?",
                                     "relatedClaimIds": [ref]}]},
        "proposedFix": {"summary": "fix reset", "targetFiles": ["a.py"]},
        "localization": {"candidates": [{"path": "a.py", "snippet": "a=1"}]},
    }


def analyze(tmp_path, monkeypatch, replies, *, limit=24):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_TRACE", "off")
    (tmp_path / "a.py").write_text("a=1\n", encoding="utf-8")
    calls = []

    class ResultMessage(SimpleNamespace):
        pass

    async def query(*, prompt, options):
        calls.append(options)
        raw, turns, subtype = replies[min(len(calls), len(replies)) - 1]
        yield ResultMessage(session_id="s", result="", structured_output=deepcopy(raw),
                            num_turns=turns, total_cost_usd=0.1 * len(calls), usage={},
                            is_error=subtype != "success", subtype=subtype, errors=[])

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    budget = TicketTurnBudget(configured_limit=limit)
    result = run_claude_analyze(AnalyzeRequest(str(tmp_path), _sdk_ticket(), _sdk_routed(),
                                               turn_budget=budget))
    return result, calls, budget


@pytest.mark.parametrize("field", ["target", "new_claim", "resolved", "snippet", "statement"])
def test_correction_cannot_change_meaning(tmp_path, monkeypatch, field):
    changed = candidate()
    root = changed["rootCause"]
    if field == "target":
        changed["proposedFix"]["targetFiles"] = ["b.py"]
    elif field == "new_claim":
        root["claims"].append(dict(claimId="C2", statement="new", status="supported",
                                   evidenceRefs=["candidate:1"]))
    elif field == "resolved":
        root["questions"][0]["status"] = "resolved"
    elif field == "snippet":
        changed["localization"]["candidates"][0]["snippet"] = "invented"
    else:
        root["claims"][0]["statement"] = "different"
    result, calls, _ = analyze(tmp_path, monkeypatch, [
        (candidate("C9"), 2, "success"), (changed, 1, "success")])
    assert result.source == "sdk_fallback" and result.payload["outcome"] == "other_blocked"
    assert len(calls) == 2
    assert "format repair rejected" in result.detail


@pytest.mark.parametrize("key,value", [
    ("claims", 42), ("questions", 1), ("relatedClaimIds", 42), ("evidenceRefs", [{}]),
    ("newEvidenceRefs", [23]), ("relatedClaimIds", [["C1"]]),
])
def test_malformed_fields_preserve_error_path(key, value):
    bad = candidate()
    root = bad["rootCause"]
    node = (root if key in {"claims", "questions"} else
            root["claims"][0] if key == "evidenceRefs" else root["questions"][0])
    node[key] = value
    result = validate_analysis_candidate(_sdk_ticket(), bad, routed=_sdk_routed())
    assert not result.valid and key in result.errors[0].path


def test_repair_records_actual_turns_without_charging_analysis(tmp_path, monkeypatch):
    result, calls, budget = analyze(tmp_path, monkeypatch, [
        (candidate("C9"), 2, "success"), (candidate(), 1, "success")], limit=2)
    assert result.ok and budget.remaining == 0 and len(calls) == 2
    assert result.usage.sdkCalls == 1 and result.usage.turns == 2
    assert result.format_repair_usage["turns"] == 1
    assert result.usage.costUsd == pytest.approx(0.2)
    assert calls[1]["allowed_tools"] == []


def test_aggregation_never_restores_repair_turns(tmp_path, monkeypatch):
    result, _, budget = analyze(tmp_path, monkeypatch, [
        (candidate("C9"), 2, "success"), (candidate(), 3, "success")])
    assert result.usage.plus(AnalysisUsage()).turns == budget.used == 2


@pytest.mark.parametrize("payload", [candidate("C9"), candidate(), None])
def test_dollar_limit_forbids_salvage_and_correction(tmp_path, monkeypatch, payload):
    result, calls, _ = analyze(tmp_path, monkeypatch, [
        (payload, 2, "error_max_budget_usd"), (candidate(), 1, "success")])
    assert len(calls) == 1
    assert result.source == "sdk_fallback" and "max_budget_usd" in result.detail


def test_fix_invalid_claim_field_then_unknown_reference(tmp_path, monkeypatch):
    bad = candidate("C9")
    bad["rootCause"]["claims"][0]["status"] = "uncertain"
    second = candidate()
    second["rootCause"]["claims"][0]["status"] = "uncertain"
    good = candidate()
    good["rootCause"]["claims"][0]["status"] = "unverified"
    checked = validate_analysis_candidate(_sdk_ticket(), second, routed=_sdk_routed())
    assert checked.errors[0].path == "rootCause.claims[0].status"
    assert checked.errors[0].actual == "uncertain"
    result, calls, budget = analyze(tmp_path, monkeypatch, [
        (bad, 18, "success"), (second, 3, "success"), (good, 2, "success")])
    assert result.source == "sdk" and len(calls) == 3
    assert result.usage.turns == budget.used == 18
    assert result.format_repair_usage == {"attempts": 2, "turns": 5, "recovered": True}


def test_two_unchanged_errors_stop_and_retain_original(tmp_path, monkeypatch):
    result, calls, budget = analyze(tmp_path, monkeypatch, [(candidate("C9"), 1, "success")])
    assert result.source == "sdk_fallback" and len(calls) == 3
    assert "early reset" in result.payload["rootCause"]["summary"]
    assert budget.used == 1 and budget.format_attempts == 2


def test_progress_json_is_not_a_free_format_repair(tmp_path, monkeypatch):
    result, calls, budget = analyze(tmp_path, monkeypatch, [
        ({"note": "still investigating"}, 2, "success"), (candidate(), 1, "success")], limit=2)
    assert result.source == "sdk_fallback" and budget.remaining == 0 and len(calls) == 1


def test_salvaged_candidate_can_receive_directed_correction(tmp_path, monkeypatch):
    result, calls, budget = analyze(tmp_path, monkeypatch, [
        (None, 2, "error_max_turns"), (candidate("C9"), 1, "success"), (candidate(), 1, "success")])
    assert result.ok and len(calls) == 3 and budget.used == 3


@pytest.mark.parametrize("sid,expected", [("a", 1.86), ("b", 3.36)])
def test_ticket_cost_combines_only_common_usage_fields(sid, expected):
    analysis = AnalysisUsage(costUsd=1.5, billingSessionCosts={"a": 1.5})
    repair = SdkUsage(costUsd=1.86, billingSessionCosts={sid: 1.86})
    assert _ticket_cost_payload(analysis, repair)["cost"] == pytest.approx(expected)


def test_failed_branch_removal_stops_batch(tmp_path, monkeypatch):
    from tests.platform.test_batch_worktree_safety import bw, init_repo, roots
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "src"
    for name in ("a", "b"):
        init_repo(source / name)
    batch = bw.BatchWorktree.open(source, None, roots("a", "b"), create=True, resume=False,
                                  targets=(Path("a"),))
    real = bw._git

    def fail(path, *args, **kw):
        if args[:2] == ("worktree", "add") and path.name == "b":
            real(path, "branch", batch.branch, "HEAD")
            raise RuntimeError("simulated add failure")
        if args[:2] in (("branch", "-D"), ("update-ref", "-d")):
            return ""
        return real(path, *args, **kw)

    monkeypatch.setattr(bw, "_git", fail)
    with pytest.raises(bw.BatchStateError):
        bw.BatchWorktree.open(source, None, roots("a", "b"), create=True, resume=False,
                              targets=(Path("b"),), existing=batch)


def test_ticket_cost_saved_once_after_real_delivery(tmp_path, monkeypatch):
    from bugfix_platform.sdk import analyze as analyzer, fix as fixer
    from bugfix_platform.agents.analyst.sessions import load_latest_attempt
    from tests.platform.test_batch_worktree import _pass_platform_checks
    from tests.platform.test_platform_checks import GOOD, _delivery

    _pass_platform_checks(monkeypatch)
    analyze_result, fix_result = analyzer.AnalyzeResult, fixer.FixResult
    analysis = AnalysisUsage(costUsd=1.50, billingSessionCosts={"analysis": 1.50})
    repair = SdkUsage(costUsd=0.40, billingSessionCosts={"repair": 0.40})
    monkeypatch.setattr(analyzer, "AnalyzeResult", lambda **kw: analyze_result(**kw, usage=analysis))
    monkeypatch.setattr(fixer, "FixResult", lambda **kw: fix_result(**kw, usage=repair))
    ticket = _delivery(tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n", deps=False)
    assert ticket.outcome == "patch_ready"
    attempt = load_latest_attempt(tmp_path / "art", ticket.defectId)
    assert attempt.cost["cost"] == pytest.approx(1.90)


@pytest.mark.parametrize("command", ["run", "resume", "batch_resume"])
def test_business_skill_and_turn_limit_reach_workflow(monkeypatch, command):
    from bugfix_platform.cli import main

    seen = {}

    def workflow(*args, **kwargs):
        seen.update(kwargs)
        if command == "run":
            artifacts = SimpleNamespace(defect_batch=None, code_knowledge=None, analysis_report=None)
            return SimpleNamespace(ok=True, stage="done", error=None, artifact_dir="out", artifacts=artifacts)

    if command == "run":
        monkeypatch.setattr("bugfix_platform.workflow.run_three_agent_workflow", workflow)
        argv = ["run", "--work-dir", "repo", "--defect-batch", "batch.json"]
    else:
        target = "resume_defect" if command == "resume" else "resume_defects"
        monkeypatch.setattr("bugfix_platform.workflow.resume." + target, workflow)
        argv = ["resume", "--root", "out", "--execute"]
        argv.extend(["--defect-id", "D1"] if command == "resume" else ["--all-filled"])
    assert main(argv + ["--skills-dir", "policies", "--repair-skill", "business", "--agent3-max-turns", "32"]) == 0
    assert seen["repair_skill_path"] == "business" and seen["agent3_max_turns"] == 32
    assert seen["extra_skill_dirs"] == ["policies"]
    assert not seen["apply_fix"]


@pytest.mark.parametrize("explicit,env,total,first,needs", [
    (None, "", 29, 24, 5), (None, "32", 32, 27, 5), (12, "32", 12, 7, 5), (4, "32", 4, 1, 1),
])
def test_effective_budget_matches_first_call(tmp_path, monkeypatch, explicit, env, total, first, needs):
    from tests.platform.test_repair_entry import _batch, _knowledge, run_analyst
    from bugfix_platform.sdk import analyze as sdk

    monkeypatch.setenv("BUGFIX_ANALYZE_MAX_TURNS", env)
    monkeypatch.setenv("BUGFIX_MAP_MAX_TURNS", "21")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_TRACE", "off")
    observed = []

    class ResultMessage(SimpleNamespace):
        pass

    async def query(*, prompt, options):
        observed.append(options["max_turns"])
        yield ResultMessage(result="", structured_output=candidate(), is_error=False,
                            num_turns=1, session_id="s", usage={}, subtype="success")

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    report = run_analyst(work_dir=tmp_path, defect_batch=_batch(), code_knowledge=_knowledge(tmp_path),
                         analyze_fn=sdk.run_claude_analyze, agent3_max_turns=explicit)
    profile = report.runtimeProfile["budgets"]
    assert observed == [first]
    assert int(profile["mapMaxTurns"]) == 21
    assert int(profile["conditionalAnalyzeExtraTurns"]) == (0 if explicit or env else 7)
    assert int(profile["effectiveAnalyzeMaxTurns"]) == total
    assert int(profile["initialAnalyzeMaxTurns"]) == first
    assert int(profile["needsInfoMaxTurns"]) == needs


def test_interrupted_repair_preserves_missing_bill(tmp_path, monkeypatch):
    from bugfix_platform.sdk.fix import FixRequest, run_claude_fix

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    async def query(*, prompt, options):
        yield SimpleNamespace()
        raise RuntimeError("connection interrupted")

    _install_fake_sdk(monkeypatch, dict, query, type("ResultMessage", (), {}))
    result = run_claude_fix(FixRequest(work_dir=str(tmp_path), worktree_path=str(tmp_path),
                                       ticket=_sdk_ticket(), analysis={}))
    assert not result.ok and result.usage.costMissingSegments == 1
    assert not result.usage.costComplete


def test_mixed_legacy_and_session_usage_keeps_known_totals():
    a = AnalysisUsage(costUsd=0.8, turns=2, inputTokens=10)
    b = AnalysisUsage(costUsd=0.5, billingSessionCosts={"b": 0.5}, billingSessionTurns={"b": 1},
                      billingSessionTokens={"b": {"input": 8}})
    combined = a.plus(b).plus(AnalysisUsage())
    assert combined.costUsd == pytest.approx(1.3) and not combined.costComplete
    assert combined.turns == 3 and combined.inputTokens == 18


def test_mixed_batch_runs_unattended_and_resumes_only_answered_ticket(tmp_path, monkeypatch):
    from bugfix_platform.agents.cartographer import run_cartographer
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from bugfix_platform.sdk.fix import FixResult
    from bugfix_platform.workflow import run_three_agent_workflow
    from bugfix_platform.workflow.resume import resume_defects
    from tests.helpers import defect_batch_from_hc1
    from tests.platform.test_batch_worktree import _pass_platform_checks, init_repo
    from tests.platform.test_platform_checks import GOOD

    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    _pass_platform_checks(monkeypatch)
    source, art, policies = tmp_path / "repo", tmp_path / "out", tmp_path / "policies"
    init_repo(source, "src/a.js", GOOD)
    skill = policies / "business" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Preserve the existing public API.", encoding="utf-8")
    batch = defect_batch_from_hc1()
    pending, ready = [t.defectId for t in batch.tickets if t.pool == "strict"][:2]
    seen, fixes = [], []

    def investigate(**kwargs):
        knowledge = run_cartographer(**kwargs)
        match = next(m for m in knowledge.defectCodeMatches if m.defectId == pending)
        match.investigationDisposition = "waiting_feedback"
        match.investigationStatus = "complete"
        match.storageStatus = "saved"
        match.openQuestions = ["Which device?"]
        return knowledge

    def analyze(req):
        assert req.repair_skill.skill_md == skill
        assert any(s.name == "business" for s in req.injected_skills)
        seen.append((req.ticket.defectId, req.ticket.observed))
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only", "blockers": None,
            "rootCause": {"summary": "a is computed wrongly"},
            "proposedFix": {"summary": "fix a", "targetFiles": ["src/a.js"]},
            "localization": {"candidates": [{"path": "src/a.js", "snippet": GOOD.strip()}]},
        })

    def fix(req):
        fixes.append(req.ticket.defectId)
        assert req.repair_skill.skill_md == skill
        (Path(req.worktree_path) / "src/a.js").write_text(GOOD + "export const c = 3;\n", encoding="utf-8")
        return FixResult(ok=True, source="sdk", payload={
            "targetQuote": req.analysis["currentTarget"],
            "changedLine": "export const c = 3;",
            "commitMessage": "fix: correct a", "semanticReviewStatus": "passed",
            "semanticReviewExecuted": True, "semanticReview": "a is now correct",
        })

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_analyze_runner", lambda mode: analyze)
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_fix_runner", lambda: fix)
    tuning = dict(extra_skill_dirs=[policies], repair_skill_path=skill, analyze_mode="sdk")
    result = run_three_agent_workflow(
        work_dir=source, defect_batch=batch, artifact_dir=art, apply_fix=True, agent2=investigate,
        ticket_ids=[pending, ready], cartography_mode="heuristic", **tuning,
    )
    assert result.ok, result.error
    by_id = {t.defectId: t for t in result.artifacts.analysis_report.tickets}
    assert by_id[pending].outcome == "needs_ticket_info"
    assert by_id[ready].outcome == "patch_ready" and by_id[ready].repairShas
    assert fixes == [ready] and [ticket for ticket, _ in seen] == [ready]
    from bugfix_platform.agents.analyst.analysis_store import create_feedback_form
    form = create_feedback_form(art, pending)
    answer = "<!-- ANSWER:observed -->"
    form.write_text(form.read_text(encoding="utf-8").replace(answer, answer + "\nModel X"), encoding="utf-8")
    resumed = resume_defects(art, execute=True, **tuning)
    assert seen[1:] and set(seen[1:]) == {(pending, "Model X")}
    assert next(t for t in resumed.tickets if t.defectId == ready).repairShas == by_id[ready].repairShas
    assert fixes == [ready]


def test_tagged_references_are_restored_without_model_retry(tmp_path, monkeypatch):
    data = candidate("<item>C1</item>")
    root = data["rootCause"]
    root["claims"][0].update(evidenceRefs="<item>candidate:1</item> <item>a.py</item>",
                             assumptions="<item>do not split</item>")
    root["questions"][0]["newEvidenceRefs"] = ["<item>candidate:1</item>"]
    data["suggestedVerify"] = {"steps": ["check reset"], "commands": "", "executed": True}
    result, calls, budget = analyze(tmp_path, monkeypatch, [(data, 2, "success")])
    assert result.ok and len(calls) == 1 and budget.format_attempts == 0
    assert result.payload["suggestedVerify"] == {"steps": ["check reset"], "executed": False, "commands": []}
    got = result.payload["rootCause"]
    assert got["claims"][0]["evidenceRefs"] == ["candidate:1", "a.py"]
    assert got["claims"][0]["assumptions"] == ["<item>do not split</item>"]
    assert got["questions"][0]["newEvidenceRefs"] == ["candidate:1"]
    assert got["questions"][0]["relatedClaimIds"] == ["C1"]


@pytest.mark.parametrize("text", [
    "<item>C1</item><item>unknown</item>", "<item>C1</item>trailing", "<item>C1",
    "<item>C1</item><item></item>", "<item><item>C1</item></item>",
])
def test_tagged_refs_require_a_complete_known_sequence(text):
    from bugfix_platform.sdk.analyze_refs import normalize_id_list
    assert normalize_id_list(text, available={"C1"}) == [text]


@pytest.mark.parametrize("change", ["format", "target", "blocker", "evidence", "other_ticket", "conclusion"])
def test_same_response_reuse_protects_current_decision(tmp_path, monkeypatch, change):
    import json

    monkeypatch.setenv("ANTHROPIC_API_KEY", "stub")
    (tmp_path / "a.py").write_text("a=1\n", encoding="utf-8")
    calls = []
    early = dict(candidate(), defectId="D1")
    latest = dict(candidate("C9"), defectId="D1")
    if change == "target":
        latest["proposedFix"]["targetFiles"] = ["other.py"]
    elif change == "blocker":
        latest["rootCause"]["questions"][0]["reason"] = "new conflict"
    elif change == "evidence":
        latest["localization"]["candidates"][0]["snippet"] = "a=2"
    elif change == "other_ticket":
        early["defectId"] = "D2"
    elif change == "conclusion":
        latest["rootCause"]["summary"] = "different cause"

    class AssistantMessage(SimpleNamespace):
        pass

    class ResultMessage(SimpleNamespace):
        pass

    async def query(*, prompt, options):
        calls.append(prompt)
        if len(calls) == 1:
            yield AssistantMessage(content=json.dumps(early))
        yield ResultMessage(session_id="s", result=json.dumps(latest), structured_output=latest,
                            subtype="success", is_error=False, num_turns=2, usage={})

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(str(tmp_path), _sdk_ticket(), _sdk_routed()))
    if change == "format":
        assert result.ok and len(calls) == 1 and not result.format_repair_usage
        assert result.payload["rootCause"]["questions"][0]["kind"] == "blocking"
    else:
        assert result.source == "sdk_fallback" and len(calls) > 1


def test_omitting_platform_owned_fields_in_correction_keeps_business_guards(tmp_path, monkeypatch):
    raw = candidate("C9")
    raw["suggestedVerify"] = {"steps": ["check reset"], "commands": "", "executed": False}
    fixed = candidate()
    fixed["suggestedVerify"] = {"steps": ["check reset"]}
    result, calls, _ = analyze(tmp_path, monkeypatch, [(raw, 2, "success"), (fixed, 1, "success")])
    assert result.source == "sdk" and len(calls) == 2
    assert result.payload["suggestedVerify"]["steps"] == ["check reset"]
    assert result.payload["rootCause"]["questions"][0]["kind"] == "blocking"
