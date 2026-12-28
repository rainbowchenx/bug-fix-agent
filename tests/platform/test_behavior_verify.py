"""局部行为验证：真实函数夹具、回归对照、环境阻塞与报告。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from bugfix_contracts.repair import VerificationRun
from bugfix_platform.agents.analyst import run_analyst
from bugfix_platform.agents.analyst.behavior import run_behavior_check
from bugfix_platform.agents.analyst.report import render_report
from bugfix_platform.sdk.analyze import AnalyzeResult
from bugfix_platform.sdk.fix import FixResult
from tests.platform.test_batch_worktree import init_repo
from tests.platform.test_repair_entry import _batch, _knowledge

BUGGY = "def tick(ms):\n    return ms // 1000\n"
WRONG = "def tick(ms):\n    return ms // 1000 + 1\n"
FIXED = "def tick(ms):\n    return ms\n"
REGRESSED = "def tick(ms):\n    return ms or 1\n"
SCRIPT = """\
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from timeline import tick

# 故障场景：1000ms 应得到 1000，而不是被截成秒。
assert tick(1000) == 1000, "fault"
# 正常对照：0 仍返回 0。
assert tick(0) == 0, "control"
"""


def _pass_platform_checks(monkeypatch) -> None:
    def fake(*_args, **_kwargs):
        return [VerificationRun(command=["syntax"], result="passed", coverage="syntax", exitCode=0)]

    monkeypatch.setattr("bugfix_platform.agents.analyst.attempt.platform_checks", fake)


def _prepare(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    init_repo(source, "src/timeline.py", BUGGY)
    script = source / "checks" / "behavior_timeline.py"
    script.parent.mkdir(parents=True)
    script.write_text(SCRIPT, encoding="utf-8")
    from tests.platform.test_batch_worktree import git

    git(source, "add", "--all")
    git(source, "commit", "-m", "behavior fixture")
    return source


def _behavior_payload() -> dict:
    return {
        "trigger": "时间轴传入 1000ms",
        "inputs": "tick(1000)",
        "action": "调用 timeline.tick",
        "expected": "返回 1000",
        "control": "tick(0) 仍为 0",
        "observables": "函数返回值",
        "method": "function_call",
        "command": [sys.executable, "checks/behavior_timeline.py"],
        "scenarios": ["故障：1000ms", "对照：0ms"],
    }


def test_behavior_runner_detects_wrong_patch_and_control_regression(tmp_path: Path):
    before = tmp_path / "before"
    after = tmp_path / "after"
    for root, body in ((before, BUGGY), (after, WRONG)):
        (root / "src").mkdir(parents=True)
        (root / "src" / "timeline.py").write_text(body, encoding="utf-8")
        (root / "checks").mkdir()
        (root / "checks" / "behavior_timeline.py").write_text(SCRIPT, encoding="utf-8")
    failed = run_behavior_check(_behavior_payload(), checkout=after, baseline=before, scratch=tmp_path / "bad")
    assert failed.result == "failed" and failed.blocking
    assert failed.coverage == "behavior"

    (after / "src" / "timeline.py").write_text(FIXED, encoding="utf-8")
    passed = run_behavior_check(_behavior_payload(), checkout=after, baseline=before, scratch=tmp_path / "ok")
    assert passed.result == "passed"
    note = Path(passed.logRef).read_text(encoding="utf-8")
    assert "before" in note and "after" in note

    (after / "src" / "timeline.py").write_text(REGRESSED, encoding="utf-8")
    regression = run_behavior_check(
        _behavior_payload(), checkout=after, baseline=before, scratch=tmp_path / "reg",
    )
    assert regression.result == "failed" and regression.blocking


def test_behavior_runner_marks_missing_runtime_as_blocked(tmp_path: Path):
    checkout = tmp_path / "repo"
    checkout.mkdir()
    run = run_behavior_check(
        {**_behavior_payload(), "command": ["python", "checks/missing.py"]},
        checkout=checkout,
        baseline=checkout,
        scratch=tmp_path / "blocked",
    )
    assert run.result == "blocked" and not run.blocking


def test_unsafe_behavior_command_is_not_executed(tmp_path: Path):
    checkout = tmp_path / "repo"
    checkout.mkdir()
    run = run_behavior_check(
        {**_behavior_payload(), "command": ["python", "-c", "raise SystemExit(1)"]},
        checkout=checkout,
        baseline=checkout,
        scratch=tmp_path / "unsafe",
    )
    assert run.result == "blocked" and not run.blocking


def _deliver(tmp_path: Path, monkeypatch, *, patched: str | list[str], behavior: dict | None, requests=None,
             probe=None, require_test=False, review=None, checks=None):
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    _pass_platform_checks(monkeypatch)
    if checks:
        monkeypatch.setattr("bugfix_platform.agents.analyst.attempt.platform_checks", checks)
    source = _prepare(tmp_path)
    if require_test:
        from tests.platform.test_batch_worktree import git
        (source / "AGENTS.md").write_text("修复时必须补单测", encoding="utf-8")
        git(source, "add", "AGENTS.md")
        git(source, "commit", "-m", "rules")
    knowledge = _knowledge(source)
    if require_test:
        from bugfix_contracts.code_knowledge import SpecEntry
        knowledge.specAtlas.entries.append(SpecEntry(path="AGENTS.md", kind="guide"))
    payload_behavior = _behavior_payload() if behavior is None else behavior

    def analyze(req):
        targets = ["src/timeline.py"]
        steps = ["fix tick"]
        if require_test:
            assert (Path(req.work_dir) / "AGENTS.md").read_text(encoding="utf-8") == "修复时必须补单测"
            targets.append("checks/test_tick.py")
            steps.append("按 AGENTS.md 补单测")
        verify = {"steps": ["复查时间轴刻度"], "executed": False}
        if payload_behavior:
            verify["behavior"] = payload_behavior
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed,
            "outcome": "plan_only",
            "rootCause": {"summary": "tick truncates milliseconds", "ruledOut": [], "claims": [], "questions": []},
            "proposedFix": {"summary": "return milliseconds", "steps": steps, "targetFiles": targets},
            "localization": {"candidates": [{"path": "src/timeline.py", "snippet": BUGGY.strip()}]},
            "suggestedVerify": verify,
        })

    bodies = patched if isinstance(patched, list) else [patched]
    calls: list = [] if requests is None else requests

    def fix(req):
        calls.append(req)
        if probe and req.analysis.get("temporaryProbePath"):
            (Path(req.worktree_path) / req.analysis["temporaryProbePath"]).write_text(probe, encoding="utf-8")
        if require_test:
            assert (Path(req.worktree_path) / "AGENTS.md").read_text(encoding="utf-8") == "修复时必须补单测"
            assert req.analysis["suggestedVerify"]["guidance"]["used"] == ["AGENTS.md"]
            (Path(req.worktree_path) / "checks/test_tick.py").write_text(SCRIPT, encoding="utf-8")
        body = bodies[min(len(calls), len(bodies)) - 1]
        (Path(req.worktree_path) / "src" / "timeline.py").write_text(body, encoding="utf-8")
        return FixResult(ok=True, source="sdk", payload={
            "commitMessage": "fix: keep timeline milliseconds",
            "targetQuote": req.ticket.expected or req.ticket.observed or req.ticket.title,
            "changedLine": body.splitlines()[-1],
            "semanticReviewStatus": "passed",
            "semanticReviewExecuted": True,
            "semanticReview": "tick now returns milliseconds",
            "guidanceReview": "已按 AGENTS.md 补单测，尚未运行全套" if require_test else "",
            **(review(req, len(calls)) if review else {}),
        })

    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=knowledge,
        analyze_fn=analyze, fix_fn=fix, apply_fix=True, artifact_dir=tmp_path / "art",
    )
    return report.tickets[0], tmp_path / "art"


def test_failed_behavior_retries_then_delivers_the_corrected_patch(tmp_path: Path, monkeypatch):
    requests: list = []
    ticket, art = _deliver(
        tmp_path, monkeypatch, patched=[WRONG, FIXED], behavior=None, requests=requests,
    )
    assert len(requests) == 2
    feedback = " ".join(requests[1].analysis.get("retryFeedback") or [])
    assert "behavior" in feedback
    assert ticket.repairShas and ticket.verifyStatus == "passed"
    report = (art / "analysis-report.md").read_text(encoding="utf-8")
    assert "局部行为" in report
    assert "时间轴传入 1000ms" in report or "tick(1000)" in report


def test_persistent_behavior_failure_is_not_delivered_as_passed(tmp_path: Path, monkeypatch):
    requests: list = []
    ticket, _art = _deliver(
        tmp_path, monkeypatch, patched=WRONG, behavior=None, requests=requests,
    )
    assert len(requests) == 3
    assert not ticket.repairShas
    assert ticket.verifyStatus == "failed"


def test_blocked_behavior_does_not_consume_repair_retries(tmp_path: Path, monkeypatch):
    requests: list = []
    ticket, _art = _deliver(
        tmp_path, monkeypatch, patched=FIXED, requests=requests,
        behavior={**_behavior_payload(), "command": ["python", "checks/missing.py"]},
    )
    assert len(requests) == 1
    assert ticket.repairShas
    behavior = [c for c in ticket.suggestedVerify.commands if c.get("coverage") == "behavior"]
    assert behavior and behavior[0]["result"] == "blocked" and not behavior[0]["blocking"]


def test_missing_behavior_check_keeps_existing_platform_gate(tmp_path: Path, monkeypatch):
    ticket, art = _deliver(tmp_path, monkeypatch, patched=FIXED, behavior={})
    assert ticket.repairShas and ticket.verifyStatus == "passed"
    assert not any(c.get("coverage") == "behavior" and c.get("result") == "failed"
                   for c in ticket.suggestedVerify.commands)
    report = render_report(
        {"tickets": [ticket.model_dump()], "summary": {"total": 1, "byOutcome": {}}},
        root=art,
    )
    assert "业务验收" in report


def test_ui_scene_without_local_behavior_does_not_add_a_global_gate(tmp_path: Path, monkeypatch):
    ticket, art = _deliver(
        tmp_path, monkeypatch, patched=FIXED,
        behavior={
            "trigger": "回放页动画卡顿",
            "method": "unavailable",
            "unavailableReason": "需要真机观察动画，无法在本地稳定复现",
            "scenarios": ["页面动画"],
        },
    )
    assert ticket.repairShas
    report = (art / "analysis-report.md").read_text(encoding="utf-8")
    assert "真机" in report or "无法" in report


def test_analyze_only_does_not_run_behavior_or_edit(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = _prepare(tmp_path)
    called = {"fix": 0}

    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed,
            "outcome": "plan_only",
            "rootCause": {"summary": "tick truncates milliseconds"},
            "proposedFix": {"summary": "return milliseconds", "targetFiles": ["src/timeline.py"]},
            "localization": {"candidates": [{"path": "src/timeline.py", "snippet": BUGGY.strip()}]},
            "suggestedVerify": {"steps": ["复查"], "behavior": _behavior_payload()},
        })

    def fix(_req):
        called["fix"] += 1
        raise AssertionError("analyze-only must not edit")

    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=_knowledge(source),
        analyze_fn=analyze, fix_fn=fix, apply_fix=False, artifact_dir=tmp_path / "art",
    )
    assert called["fix"] == 0
    assert report.tickets[0].outcome == "plan_only"
    assert not report.tickets[0].suggestedVerify.commands


def test_required_new_test_in_patch_does_not_execute_candidate_as_baseline(tmp_path, monkeypatch):
    ticket, art = _deliver(tmp_path, monkeypatch, patched=FIXED, require_test=True,
                           behavior={**_behavior_payload(), "command": ["python", "checks/test_tick.py"]})
    assert ticket.repairShas
    assert "改前未复现" in ticket.suggestedVerify.behavior["before"]
    assert "checks/test_tick.py" in Path(ticket.patch.path).read_text(encoding="utf-8")
    assert "尚未运行全套" in (art / "analysis-report.md").read_text(encoding="utf-8")


def test_temporary_probe_runs_against_both_roots_and_stays_out_of_patch(tmp_path, monkeypatch):
    calls = []
    ticket, _ = _deliver(
        tmp_path, monkeypatch, patched=[REGRESSED, FIXED], requests=calls,
        behavior={**_behavior_payload(), "command": ["python", "@probe.py"]},
        probe=SCRIPT.replace("Path(__file__).resolve().parents[1]", "Path.cwd()"),
    )
    assert len(calls) == 2 and ticket.repairShas
    assert "control" in str(calls[1].analysis["retryFeedback"])
    assert "failed" in ticket.suggestedVerify.behavior["before"]
    assert "passed" in ticket.suggestedVerify.behavior["after"]
    assert "probe.py" not in Path(ticket.patch.path).read_text(encoding="utf-8")


def test_import_error_is_not_a_failed_assertion(tmp_path, monkeypatch):
    calls = []
    ticket, _ = _deliver(
        tmp_path, monkeypatch, patched=FIXED, requests=calls,
        behavior={**_behavior_payload(), "command": ["python", "@probe.py"]},
        probe="import missing_behavior_fixture_dependency",
    )
    assert len(calls) == 1 and ticket.repairShas
    assert ticket.suggestedVerify.behavior["result"] == "blocked"
    assert "ModuleNotFoundError" in ticket.suggestedVerify.behavior["after"]


def test_closed_shell_and_untrusted_launcher_are_never_executed(tmp_path, monkeypatch):
    from bugfix_platform.agents.analyst.behavior import safe_behavior_command

    (tmp_path / "check.py").touch()
    fake = tmp_path / "python.exe"
    fake.touch()
    assert safe_behavior_command([str(fake), "check.py"], tmp_path, tmp_path) is None
    monkeypatch.setenv("BUGFIX_AGENT3_SHELL", "0")
    assert safe_behavior_command(["python", "check.py"], tmp_path, tmp_path) is None


def test_analysis_cannot_supply_observed_behavior():
    from bugfix_platform.sdk.analyze import _normalize_payload, recover_analysis_fields

    plan = dict(_behavior_payload(), triggerStatus="needs_probe", triggerEvidence="two paths")
    payload = {"suggestedVerify": {"behavior": {**plan, "result": "passed", "baselineResult": "failed",
                                               "before": "fake", "after": "fake"}}}
    for normalize in (_normalize_payload, recover_analysis_fields):
        assert normalize(payload)["suggestedVerify"]["behavior"] == plan


def test_decisive_missing_trigger_blocks_even_if_model_proposes_patch(tmp_path, monkeypatch):
    calls = []
    ticket, _ = _deliver(tmp_path, monkeypatch, patched=FIXED, requests=calls, behavior={
        "triggerStatus": "missing_info", "triggerEvidence": "请确认实际入口路由，两个入口调用不同组件",
    })
    assert not calls and not ticket.repairShas
    assert ticket.outcome == "needs_ticket_info" and "入口路由" in ticket.blockers.detail


@pytest.mark.parametrize("mode", ["absent", "unreproduced", "confirmed"])
def test_discriminating_check_needs_real_baseline_failure(tmp_path, monkeypatch, mode):
    plan = {"triggerStatus": "needs_probe", "triggerEvidence": "区分存储单位与显示错误"}
    if mode == "confirmed":
        plan.update(_behavior_payload())
    if mode == "unreproduced":
        plan["command"] = ["python", "@probe.py"]
    calls = []
    ticket, art = _deliver(tmp_path, monkeypatch, patched=FIXED, behavior=plan, requests=calls,
                           probe="assert True" if mode == "unreproduced" else None)
    assert len(calls) == 1 and bool(ticket.repairShas) == (mode == "confirmed")
    if mode != "confirmed":
        assert ticket.diagnosticPatch and "区分可能的根因" in ticket.deliveryError
    assert "区分存储单位" in (art / "analysis-report.md").read_text(encoding="utf-8")


def test_lint_retry_can_add_a_missing_probe_without_replacing_an_executed_test(tmp_path, monkeypatch):
    calls = []
    log = tmp_path / "lint.log"
    log.write_text("src/timeline.py:1:2 no-unused-vars")

    def checks(*args, **kwargs):
        first = len(calls) == 1
        return [VerificationRun(command=["lint"], result="failed" if first else "passed",
                                coverage="lint", exitCode=int(first), logRef=str(log))]

    def review(req, number):
        if number == 1:
            return {"unavailableReason": "没有浏览器"}
        assert req.analysis["engineeringRetry"] == {
            "failedChecks": ["lint"], "changedFiles": ["src/timeline.py"], "behaviorResult": "not_applicable",
        }
        assert "no-unused-vars" in req.analysis["retryFeedback"][-1]
        path = next(p for p in req.analysis["localCheckOptions"] if p.endswith(".py"))
        (Path(req.worktree_path) / path).write_text(
            SCRIPT.replace("Path(__file__).resolve().parents[1]", "Path.cwd()"), encoding="utf-8",
        )
        return {}

    ticket, _ = _deliver(tmp_path, monkeypatch, requests=calls, checks=checks, review=review,
                         patched=[FIXED + "# first\n", FIXED], behavior={"triggerStatus": "needs_probe"})
    assert len(calls) == 2 and ticket.repairShas
    assert ticket.suggestedVerify.behavior["baselineResult"] == "failed"
    assert ticket.suggestedVerify.behavior["result"] == "passed"
    assert "probe.py" not in Path(ticket.patch.path).read_text(encoding="utf-8")


@pytest.mark.parametrize("second_ok", [True, False])
def test_lint_retry_retains_probe_but_rechecks_changed_code(tmp_path, monkeypatch, second_ok):
    from bugfix_platform.sdk.fix import _build_fix_prompt

    calls = []

    def checks(*args, **kwargs):
        first = len(calls) == 1
        return [VerificationRun(command=["lint"], result="failed" if first else "passed",
                                coverage="lint", exitCode=int(first))]

    ticket, _ = _deliver(
        tmp_path, monkeypatch, requests=calls, checks=checks,
        patched=[FIXED + "# first\n", FIXED if second_ok else REGRESSED],
        behavior={**_behavior_payload(), "command": ["python", "@probe.py"]},
        probe=SCRIPT.replace("Path(__file__).resolve().parents[1]", "Path.cwd()"),
    )
    retry = calls[1].analysis
    assert "# first" in retry["engineeringRetry"]["reviewedDiff"]
    assert "temporaryProbePath" not in retry and "localCheckOptions" not in retry
    assert "reviewedDiff" in _build_fix_prompt(calls[1])
    assert bool(ticket.repairShas) is second_ok
    if not second_ok:
        assert len(calls) == 3 and "engineeringRetry" not in calls[2].analysis


def test_mixed_behavior_and_lint_failure_preserves_full_repair_scope(tmp_path, monkeypatch):
    calls = []

    def checks(*args, **kwargs):
        return [VerificationRun(command=["lint"], coverage="lint", result="failed", exitCode=1)]

    ticket, _ = _deliver(tmp_path, monkeypatch, requests=calls, checks=checks, patched=WRONG, behavior=None)
    assert len(calls) == 3 and not ticket.repairShas
    for request in calls[1:]:
        assert "engineeringRetry" not in request.analysis
        assert "localCheckOptions" not in request.analysis and "temporaryProbePath" not in request.analysis
        assert "behavior" in request.analysis["retryFeedback"][-1]


def test_node_probe_uses_hoisted_dependencies_and_preserves_control(tmp_path):
    import shutil
    import pytest

    if not shutil.which("node"):
        pytest.skip("Node required for project JS fixture")
    source = tmp_path / "source"
    module = source / "node_modules" / "factor"
    module.mkdir(parents=True)
    (module / "index.js").write_text("module.exports = 1000", encoding="utf-8")
    before, after = tmp_path / "before", tmp_path / "after"
    for root, code in [(before, "x / require('factor')"), (after, "x || 1")]:
        folder = root / "src" / "Playback"
        folder.mkdir(parents=True)
        (folder / "tick.js").write_text(f"module.exports = x => {code}", encoding="utf-8")
    observed = {}
    run = run_behavior_check(
        {"command": ["node", "@probe.cjs"]}, checkout=after, baseline=before, source=source,
        repos=(Path("."), Path("src/Playback")), scratch=tmp_path / "log", observations=observed,
        probe=b"""const assert = require('node:assert/strict')
const tick = require(process.cwd() + '/src/Playback/tick.js')
assert.equal(tick(1000), 1000, 'fault')
assert.equal(tick(0), 0, 'control')
""",
    )
    assert run.result == "failed" and run.blocking
    assert "fault" in observed["before"]
    assert "control" in observed["after"]
    assert not (after / "node_modules").exists() and not (before / "node_modules").exists()
    assert (module / "index.js").is_file()


def test_editor_adds_local_probe_despite_missing_live_environment(tmp_path, monkeypatch):
    calls = []

    def review(req, number):
        if number == 1:
            path = next(p for p in req.analysis["localCheckOptions"] if p.endswith(".py"))
            (Path(req.worktree_path) / path).write_text(
                SCRIPT.replace("Path(__file__).resolve().parents[1]", "Path.cwd()"), encoding="utf-8",
            )
        else:
            assert "localCheckOptions" not in req.analysis
            assert "control" in str(req.analysis["retryFeedback"])
        return {"targetCoverage": "covered"}

    ticket, _ = _deliver(tmp_path, monkeypatch, patched=[REGRESSED, FIXED], requests=calls, review=review,
                         behavior={"method": "unavailable", "unavailableReason": "需要设备", "control": "tick(0)"})
    assert len(calls) == 2 and ticket.repairShas
    assert ticket.suggestedVerify.behavior["result"] == "passed"
    assert ticket.suggestedVerify.behavior["control"] == "tick(0)"
    assert not ticket.suggestedVerify.behavior.get("unavailableReason")
    assert "probe.py" not in Path(ticket.patch.path).read_text(encoding="utf-8")


def test_editor_can_choose_existing_test_and_cannot_drop_a_failure(tmp_path, monkeypatch):
    calls = []

    def review(req, number):
        if number == 1:
            return {"behaviorCommand": ["python", "checks/behavior_timeline.py"]}
        return {"unavailableReason": "skip test", "behaviorCommand": ["python", "missing.py"]}

    ticket, _ = _deliver(tmp_path, monkeypatch, patched=WRONG, requests=calls, review=review, behavior={})
    assert len(calls) == 3 and not ticket.repairShas
    assert ticket.verifyStatus == "failed"


def test_weakened_regression_check_cannot_clear_prior_failure(tmp_path, monkeypatch):
    calls = []

    def review(req, number):
        if number == 2:
            (Path(req.worktree_path) / "checks/behavior_timeline.py").write_text("pass", encoding="utf-8")
        return {}

    ticket, _ = _deliver(tmp_path, monkeypatch, patched=WRONG, requests=calls, review=review, behavior=None)
    assert len(calls) == 2 and not ticket.repairShas
    assert "此前失败" in ticket.deliveryError


def test_related_fix_requires_core_outcome_before_delivery(tmp_path, monkeypatch):
    calls = []

    def review(req, number):
        if number == 1:
            return {"targetCoverage": "partial", "semanticReview": "only fixes an adjacent branch"}
        assert "adjacent branch" in str(req.analysis["retryFeedback"])
        return {"targetCoverage": "covered", "unavailableReason": "设备离线，无法观察 UI"}

    ticket, _ = _deliver(tmp_path, monkeypatch, patched=[WRONG, FIXED], requests=calls, review=review, behavior={})
    assert len(calls) == 2 and ticket.repairShas
    assert ticket.suggestedVerify.behavior["result"] == "not_applicable"


def test_uncovered_target_never_delivers_despite_passed_review(tmp_path, monkeypatch):
    calls = []
    ticket, _ = _deliver(tmp_path, monkeypatch, patched=WRONG, requests=calls, behavior={},
                         review=lambda *_: {"targetCoverage": "partial", "semanticReview": "仅处理旁路"})
    assert len(calls) == 3 and not ticket.repairShas
    assert ticket.diagnosticPatch and "仅处理旁路" in ticket.deliveryError


def test_missing_business_fact_stops_without_retry(tmp_path, monkeypatch):
    calls = []
    ticket, _ = _deliver(tmp_path, monkeypatch, patched=WRONG, requests=calls, behavior={},
                         review=lambda *_: {"targetCoverage": "missing_info", "semanticReview": "需确认单位"})
    assert len(calls) == 1 and not ticket.repairShas
    assert ticket.outcome == "needs_ticket_info"
    assert "需确认单位" in ticket.blockers.detail


@pytest.mark.parametrize("with_probe", [False, True])
def test_same_partial_patch_needs_new_verified_behavior(tmp_path, monkeypatch, with_probe):
    calls = []

    def review(req, number):
        if number == 1:
            return {"targetCoverage": "partial", "semanticReview": "normal control not established"}
        assert "coverageRetry" in req.analysis
        if with_probe:
            path = next(p for p in req.analysis["localCheckOptions"] if p.endswith(".py"))
            (Path(req.worktree_path) / path).write_text(
                SCRIPT.replace("Path(__file__).resolve().parents[1]", "Path.cwd()"), encoding="utf-8",
            )
        return {"targetCoverage": "covered"}

    ticket, _ = _deliver(tmp_path, monkeypatch, patched=FIXED, requests=calls, review=review, behavior={})
    assert len(calls) == 2
    if with_probe:
        assert ticket.repairShas and ticket.suggestedVerify.behavior["result"] == "passed"
    else:
        assert not ticket.repairShas and ticket.diagnosticPatch
        assert "同一补丁" in ticket.deliveryError


@pytest.mark.parametrize("second", ["missing", "ready", "ambiguous"])
def test_required_outcomes_are_frozen_across_edits(tmp_path, monkeypatch, second):
    calls = []

    def review(req, number):
        assert req.analysis["acceptanceTargets"] == {"T1": "milliseconds", "T2": "zero input"}
        results = [{"id": "T1", "status": "covered", "evidence": "return milliseconds"}]
        if number == 1 or second != "missing":
            status = "partial" if number == 1 else "missing_info" if second == "ambiguous" else "covered"
            results.append({"id": "T2", "status": status, "evidence": "zero input contract"})
        return {"targetCoverage": "covered", "targetResults": results}

    ticket, _ = _deliver(tmp_path, monkeypatch, patched=[WRONG, FIXED], requests=calls, review=review,
                         behavior={"requiredOutcomes": ["milliseconds", "zero input"]})
    assert bool(ticket.repairShas) == (second == "ready")
    if second == "ready":
        assert [item["target"] for item in ticket.suggestedVerify.targetResults] == ["milliseconds", "zero input"]
    if second == "ambiguous":
        assert len(calls) == 2 and ticket.outcome == "needs_ticket_info"
    if second == "missing":
        assert "T2" in ticket.deliveryError


def test_lost_environment_cannot_clear_a_confirmed_failure(tmp_path, monkeypatch):
    calls = []
    unavailable = "import unavailable_test_dependency\n" + FIXED
    ticket, _ = _deliver(tmp_path, monkeypatch, patched=[WRONG, unavailable], requests=calls, behavior=None)
    assert len(calls) == 2 and not ticket.repairShas
    assert ticket.diagnosticPatch and "未能重新执行" in ticket.deliveryError
    assert ticket.suggestedVerify.behavior["result"] == "blocked"


def test_disabled_shell_does_not_offer_or_accept_editor_checks(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_AGENT3_SHELL", "0")

    def review(req, number):
        assert "localCheckOptions" not in req.analysis and "temporaryProbePath" not in req.analysis
        return {"behaviorCommand": ["python", "checks/behavior_timeline.py"]}

    ticket, _ = _deliver(tmp_path, monkeypatch, patched=FIXED, review=review, behavior={})
    assert ticket.repairShas
    assert not any(c["coverage"] == "behavior" for c in ticket.suggestedVerify.commands)
