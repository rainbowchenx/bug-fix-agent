"""Regression probes from the December pilot acceptance run."""

import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugfix_platform import cli
from bugfix_platform.workflow import run_three_agent_workflow
from bugfix_platform.workflow.resume import filled_ticket_ids
from tests.platform.test_resume_batch import _batch, _seed, _report, _ticket


@pytest.mark.parametrize("ids", [["D1", "bad"], "D1", [" "], [None], [1]])
def test_invalid_selection_never_calls_an_agent_or_overwrites_batch(tmp_path, ids):
    out = tmp_path / "out"
    out.mkdir()
    previous = out / "defect-batch.json"
    previous.write_text("old")
    result = run_three_agent_workflow(
        work_dir=tmp_path, artifact_dir=out, defect_batch=_batch(tmp_path, ["D1", "D2"]),
        ticket_ids=ids, apply_fix=True, agent2=lambda **kw: pytest.fail("unexpected run"),
    )
    assert not result.ok and "ticket_ids" in result.error
    assert previous.read_text() == "old"


@pytest.mark.parametrize("empty", [None, "", [], "  "])
def test_resume_empty_selector_uses_feedback_and_consumes_import_only_once(tmp_path, monkeypatch, empty):
    from bugfix_contracts import env
    from bugfix_platform.agents.analyst.feedback import import_feedback
    from bugfix_contracts.repair import Feedback
    from bugfix_platform.sdk.analyze import heuristic_analyze

    monkeypatch.setattr(env, "load_env_file", lambda: None)
    run = runpy.run_path(str(Path(__file__).resolve().parents[2] / "packaging/platform/graph.py"))["run_workflow"]
    root = tmp_path / "out"
    parents = _seed(root, tmp_path / "repo", ["D1", "D2", "D3"], filled={"D1"})
    import_feedback(root, Feedback(feedbackId="new", defectId="D2", attemptId=parents["D2"], observed="after switch"))
    seen = []

    def analyze(req):
        seen.append(req.ticket.defectId)
        return heuristic_analyze(req)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_analyze_runner", lambda mode: analyze)
    assert filled_ticket_ids(root) == ["D1", "D2"]
    result = run({"input": json.dumps({"action": "resume", "artifact_dir": str(root), "ticket_ids": empty})})
    assert result["ok"], result["result"]
    assert seen == ["D1", "D2"] and filled_ticket_ids(root) == []


def test_resume_selection_is_optional_and_deduplicated(tmp_path, monkeypatch):
    from bugfix_contracts import env
    monkeypatch.setattr(env, "load_env_file", lambda: None)
    run = runpy.run_path(str(Path(__file__).resolve().parents[2] / "packaging/platform/graph.py"))["run_workflow"]
    root = tmp_path / "out"
    _seed(root, tmp_path / "repo", ["D1", "D2"], filled={"D1"})
    seen = []

    def analyze(**kw):
        seen.append((kw["ticket_ids"], kw["apply_fix"]))
        return _report([_ticket(d) for d in kw["ticket_ids"]], tmp_path / "repo")

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", analyze)
    for args in ({"ticket_ids": [" D2 ", "D2"]}, {"defect_ids": []}):
        result = run({"input": json.dumps({"action": "resume", "artifact_dir": str(root), "apply_fix": True, **args})})
        assert result["ok"], result["result"]
    assert seen == [(["D2"], True), (["D1"], True)]


@pytest.mark.parametrize("conflict", [{"defect_ids": ["D2"]}, {"defect_id": "D2"}])
def test_resume_conflicting_selectors_rejected_before_work(tmp_path, conflict):
    validate = runpy.run_path(str(Path(__file__).resolve().parents[2] / "packaging/platform/graph.py"))["_validate"]
    with pytest.raises(ValueError, match="不能同时使用"):
        validate({"action": "resume", "artifact_dir": str(tmp_path), "ticket_ids": ["D1"], **conflict})
    assert not list(tmp_path.iterdir())


def test_resume_apply_fix_requires_execute(monkeypatch):
    monkeypatch.setattr(cli, "load_env_file", lambda: None)
    monkeypatch.setattr(cli, "_cmd_resume", lambda *a, **kw: pytest.fail("must reject before reading feedback"))
    with pytest.raises(SystemExit) as invalid:
        cli.main(["resume", "--root", ".", "--apply-fix"])
    assert invalid.value.code == 2


@pytest.mark.parametrize("kind", ["outside_workspace", "already_satisfied"])
def test_package_name_is_not_behavior_evidence(tmp_path, kind):
    from tests.platform.test_disposition_report import disposition, investigate
    (tmp_path / "package.json").write_text('{"name":"demo"}')
    entry = disposition(kind, snippet='"name":"demo"')
    entry["localization"]["candidates"][0]["path"] = "package.json"
    ticket, calls = investigate(tmp_path, [entry], apply_fix=True)
    assert ticket.outcome == "unlocalized" and len(calls) == 2


def test_expired_analysis_keeps_partial_evidence_without_retry(tmp_path, monkeypatch):
    import anyio
    from tests.platform.test_analyze_sdk import _install_fake_sdk
    from tests.platform.test_repair_entry import _batch, _knowledge, run_analyst
    monkeypatch.setenv("ANTHROPIC_API_KEY", "stub")
    monkeypatch.setenv("BUGFIX_ANALYZE_TIMEOUT_SECONDS", "2")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.ts").write_text("return remote.preview();")
    calls = []

    class AssistantMessage(SimpleNamespace):
        pass

    class ResultMessage(SimpleNamespace):
        pass

    async def query(*, prompt, options):
        calls.append(prompt)
        yield AssistantMessage(content=[SimpleNamespace(text=json.dumps({
            "rootCause": {"summary": "preview failed"}, "localization": {"candidates": [{"path": "src/a.ts"}]},
        }))])
        await anyio.sleep(4)
        yield ResultMessage(result="", session_id="late", is_error=True, subtype="error", errors=["late"])

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    rep = run_analyst(
        work_dir=tmp_path, defect_batch=_batch(), code_knowledge=_knowledge(tmp_path),
        apply_fix=True, artifact_dir=tmp_path / "out", fix_fn=lambda req: pytest.fail("unexpected edit"),
    )
    item = rep.tickets[0]
    assert len(calls) == 1 and "timeout" in item.blockers.detail
    assert item.outcome == "other_blocked" and not item.actionability["allowed"]
    assert item.localization.candidates[0].path == "src/a.ts"
    assert item.analysisUsage.costComplete is False


@pytest.mark.parametrize("wrong", ["missing", "goal", "line", "swapped", "correct"])
def test_review_matches_ticket_and_real_hunk_before_delivery(tmp_path, monkeypatch, wrong):
    from bugfix_platform.sdk.fix import FixRequest, run_claude_fix
    from tests.platform.test_fix_sdk import _install_fake_sdk, _ticket as fix_ticket

    monkeypatch.setenv("ANTHROPIC_API_KEY", "stub")
    calls = []
    diff = "--- a/a.ts\n+++ b/a.ts\n@@ -1 +1 @@\n-old();\n+showError();\n unchanged();"

    class ResultMessage(SimpleNamespace):
        pass

    async def query(*, prompt, options):
        calls.append((prompt, options))
        report = {
            "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
            "semanticReview": "showError now displays the failure toast",
            "targetQuote": "show error toast", "changedLine": "showError();",
        }
        if len(calls) == 1:
            if wrong == "missing":
                del report["targetQuote"]
            elif wrong == "goal":
                report["targetQuote"] = "fix language switch"
            elif wrong == "swapped":
                report["targetQuote"], report["changedLine"] = report["changedLine"], report["targetQuote"]
            elif wrong == "line":
                report["changedLine"] = "unchanged();"
        yield ResultMessage(result=json.dumps(report), session_id="edit", is_error=False)

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=fix_ticket(),
        analysis={}, review_diff=lambda: diff,
    ))
    assert len(calls) == (1 if wrong == "correct" else 2)
    if wrong != "correct":
        assert calls[-1][1]["tools"] == []
        assert "show error toast" in calls[-1][0] and "+showError();" in calls[-1][0]
    assert result.payload["changedLine"] == "showError();"
    assert result.payload["semanticReviewStatus"] == "passed"


@pytest.mark.parametrize("field,value", [
    ("targetQuote", "语言切换后不再残留英文"),
    ("changedLine", "export const a = 1;"),  # unchanged context in the right file
    ("changedLine", ""),
])
def test_unrelated_review_cannot_commit_even_with_green_checks(tmp_path, monkeypatch, field, value):
    from bugfix_platform.sdk import fix
    from tests.platform.test_batch_worktree import _pass_platform_checks, git
    from tests.platform.test_platform_checks import GOOD, _delivery

    _pass_platform_checks(monkeypatch)
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    original = fix.FixResult

    def unrelated(**kwargs):
        kwargs["payload"][field] = value
        return original(**kwargs)

    calls = []
    monkeypatch.setattr(fix, "FixResult", unrelated)
    ticket = _delivery(tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n", deps=False, requests=calls)
    assert ticket.outcome == "plan_only" and not ticket.repairShas and not ticket.patch
    assert ticket.diagnosticPatch and field in ticket.deliveryError
    checkout = Path(calls[0].worktree_path)
    assert git(checkout, "rev-parse", "HEAD") == ticket.baselineShas["."]
    assert (checkout / "src/a.js").read_text(encoding="utf-8") == GOOD


def test_target_quote_accepts_a_labelled_quote_but_still_needs_an_anchor():
    from bugfix_platform.sdk.fix import target_review_gap
    from tests.platform.test_fix_sdk import _ticket

    ticket = _ticket()  # 验收目标：show error toast
    diff = "@@ -1 +1 @@\n+showError();"
    base = {"changedLine": "showError();"}
    assert not target_review_gap(ticket, dict(base, targetQuote="show error toast"), diff)
    # 提示词把目标渲染成带标签的一行，模型照抄整行同样算锚定。
    assert not target_review_gap(ticket, dict(base, targetQuote="expected (consistent): show error toast"), diff)
    assert not target_review_gap(ticket, dict(base, targetQuote="acceptance target: show error toast"), diff)
    # 无关引用、只引一小段仍然拦下。
    assert target_review_gap(ticket, dict(base, targetQuote="fix language switch"), diff)
    assert target_review_gap(ticket, dict(base, targetQuote="show error"), diff)

    short = ticket.model_copy(update={"expected": "1、封面是加密状态"})
    assert not target_review_gap(short, dict(base, targetQuote="1、封面是加密状态"), diff)
    assert not target_review_gap(short, dict(base, targetQuote="expected (consistent): 1、封面是加密状态"), diff)
    assert target_review_gap(short, dict(base, targetQuote="封面是加密状态"), diff)


def test_review_gap_still_records_platform_checks(tmp_path, monkeypatch):
    from bugfix_platform.sdk import fix
    from tests.platform.test_batch_worktree import _pass_platform_checks
    from tests.platform.test_platform_checks import GOOD, _delivery

    _pass_platform_checks(monkeypatch)
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    original = fix.FixResult

    def unrelated(**kwargs):
        kwargs["payload"]["targetQuote"] = "语言切换后不再残留英文"
        return original(**kwargs)

    monkeypatch.setattr(fix, "FixResult", unrelated)
    ticket = _delivery(tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n", deps=False)
    assert ticket.outcome == "plan_only" and ticket.diagnosticPatch
    assert "targetQuote" in ticket.deliveryError
    # 门禁拦的是报告格式，不是补丁：平台检查结论仍要留在报告里。
    assert ticket.suggestedVerify.commands


def _ignored_lint_runs(*_args, **_kwargs):
    from bugfix_contracts.repair import VerificationRun

    return [
        VerificationRun(command=["eslint"], result="not_applicable", coverage="lint", exitCode=0,
                        note="项目 lint 配置不覆盖改动文件：File ignored because of a matching ignore pattern."),
    ]


def test_project_ignored_lint_does_not_block_a_passing_syntax_check(tmp_path, monkeypatch):
    from bugfix_contracts.repair import VerificationRun
    from bugfix_platform.agents.analyst import attempt
    from tests.platform.test_platform_checks import GOOD, _delivery

    def fake(*_args, **_kwargs):
        return [
            VerificationRun(command=["syntax"], result="passed", coverage="syntax", exitCode=0),
            *_ignored_lint_runs(),
        ]

    monkeypatch.setattr(attempt, "platform_checks", fake)
    ticket = _delivery(tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n", deps=False)
    # 项目自己声明不 lint 这个文件：不算环境问题，语法检查通过即可自动提交。
    assert ticket.outcome == "patch_ready" and ticket.repairShas
    assert ticket.verifyStatus == "passed"
    assert any("不覆盖" in step for step in ticket.suggestedVerify.steps)


def test_only_not_applicable_checks_cannot_commit(tmp_path, monkeypatch):
    from bugfix_platform.agents.analyst import attempt
    from tests.platform.test_platform_checks import GOOD, _delivery

    monkeypatch.setattr(attempt, "platform_checks", _ignored_lint_runs)
    ticket = _delivery(tmp_path, monkeypatch, patched=GOOD + "export const c = 3;\n", deps=False)
    # 没有任何适用检查时不能自动提交。
    assert ticket.outcome == "plan_only" and not ticket.repairShas
    assert ticket.verifyStatus == "skipped"
