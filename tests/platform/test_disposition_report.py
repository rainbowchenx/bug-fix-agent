"""Unattended non-repair decisions must be supported by the current checkout."""

from types import SimpleNamespace

import pytest

from bugfix_platform.agents.analyst.report import render_report
from bugfix_platform.sdk.analyze import AnalyzeResult
from tests.platform.test_repair_entry import _batch, _knowledge, run_analyst


def disposition(kind="outside_workspace", snippet="return remote.preview();"):
    outcome = kind if kind == "outside_workspace" else "no_change_needed"
    return {
        "outcome": outcome, "blockers": {"kind": kind, "detail": "核对当前责任边界和验收目标"},
        "rootCause": {"summary": "预览由远端返回", "ruledOut": ["本地不转换返回值"],
                      "claims": [{"role": "conclusion", "status": "supported", "claimId": "c",
                                  "statement": "远端生成预览", "evidenceRefs": ["candidate:1"]}]},
        "localization": {"candidates": [{"path": "src/a.ts", "snippet": snippet}]},
    }


def investigate(tmp_path, replies, *, batch=None, **options):
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    (src / "a.ts").write_text("return remote.preview();\n", encoding="utf-8")
    calls = []

    def analyze(req):
        calls.append(req)
        payload = replies[min(len(calls), len(replies)) - 1]
        return AnalyzeResult(ok=True, source="sdk", payload=payload, session_id="same-session")

    report = run_analyst(work_dir=tmp_path, defect_batch=batch or _batch(),
                         code_knowledge=_knowledge(tmp_path), analyze_fn=analyze,
                         fix_fn=lambda req: pytest.fail("should not edit"),
                         artifact_dir=tmp_path / "out", **options)
    return report.tickets[0], calls


@pytest.mark.parametrize("kind", ["outside_workspace", "already_satisfied"])
def test_verified_conclusion_ends_no_edit_without_followup(tmp_path, kind):
    ticket, calls = investigate(tmp_path, [disposition(kind)], apply_fix=True)
    assert ticket.outcome == disposition(kind)["outcome"]
    assert not ticket.actionability["allowed"] and not ticket.patch and not ticket.proposedFix
    assert len(calls) == 1
    assert not list((tmp_path / "out").rglob("feedback-form.md"))


@pytest.mark.parametrize("problem", ["stale", "punctuation", "missing", "no_rule", "no_target", "inferred", "questions", "legacy", "unrelated_commit"])
def test_bad_no_edit_proof_rechecks_only_once(tmp_path, problem):
    batch = _batch()
    entry = disposition()
    if problem == "stale":
        entry = disposition(snippet="return stale();")
    if problem == "missing":
        entry["rootCause"]["claims"] = []
    if problem == "no_rule":
        entry = disposition("expected_behavior")
    if problem == "no_target":
        entry = disposition("already_satisfied")
        batch.tickets[0].expected = None
    if problem == "punctuation":
        entry["localization"]["candidates"][0]["snippet"] = ";"
    if problem == "inferred":
        entry = disposition("already_satisfied")
        batch.tickets[0].expectQuality = "inferred"
    if problem == "unrelated_commit":
        entry = disposition("already_fixed")
        entry["blockers"]["detail"] = "修复提交 deadbeef"
    if problem == "questions":
        entry["rootCause"]["openQuestions"] = ["仍有其他入口吗"]
    if problem == "legacy":
        entry["outcome"] = "not_code"
        entry["rootCause"]["claims"] = []
    ticket, calls = investigate(tmp_path, [entry], batch=batch, apply_fix=True)
    assert ticket.outcome == "unlocalized"
    assert len(calls) == 2 and calls[1].turn_budget is calls[0].turn_budget
    assert calls[1].resume_session_id == "same-session" and calls[1].max_turns <= 4
    assert not ticket.actionability["allowed"]
    assert ticket.localization.candidates and ticket.blockers.detail


def test_recheck_can_find_local_fix(tmp_path):
    plan = {"outcome": "plan_only", "blockers": None,
            "proposedFix": {"summary": "补上失败重试", "targetFiles": ["src/a.ts"]},
            "rootCause": {"summary": "预览异常后没有重试"},
            "localization": disposition()["localization"]}
    ticket, calls = investigate(tmp_path, [disposition(snippet="fake"), plan], apply_fix=False)
    assert ticket.outcome == "plan_only" and ticket.proposedFix.summary == "补上失败重试"
    assert len(calls) == 2


def test_report_shows_business_outcome_and_live_form_only():
    body = render_report({"batchId": "preview", "tickets": [
        {"defectId": "D1", "ticket": {"title": "离线 | 黑屏\n详情"}, "attemptId": "a",
         "outcome": "needs_ticket_info", "blockers": {"detail": "缺少设备日志"}},
        {"defectId": "D2", "outcome": "outside_workspace", "blockers": {"detail": "由远端生成"}},
        {"defectId": "D3", "outcome": "patch_ready", "verifyStatus": "passed",
         "repairShas": {"app": "abcd1234567890123456"}, "patch": {"summary": "调整预览"}},
    ]})
    assert "缺陷处理清单" in body and "离线 \\| 黑屏 详情" in body
    assert "非当前仓库职责" in body and "已提交修复候选" in body and "缺少设备日志" in body
    assert "defects/D1/feedback-form.md" in body and "attempts/a" not in body
    assert "actionability" not in body and "abcd1234" in body and "abcd1234567890123456" not in body


def test_report_distinguishes_existing_errors_from_clean_checks():
    text = render_report({"tickets": [{"defectId": "D1", "outcome": "plan_only",
        "suggestedVerify": {"commands": [
            {"result": "failed", "command": ["old-run"], "finalCandidate": False},
            {"result": "passed", "command": ["lint"], "note": "failed before the change too; no new problem (pre-existing errors)\nraw log"},
            {"result": "blocked", "command": ["test"], "note": "no tests executed\nraw log"},
        ]}}]})
    assert "已有报错，未新增" in text and "没有执行到测试用例" in text
    assert "old-run" not in text and "raw log" not in text


def test_rule_must_be_quoted_alongside_code(tmp_path):
    (tmp_path / "RULES.md").write_text("预览由远端服务生成", encoding="utf-8")
    entry = disposition("expected_behavior")
    entry["localization"]["candidates"].append({"path": "RULES.md", "snippet": "预览由远端服务生成"})
    entry["rootCause"]["claims"][0]["evidenceRefs"].append("candidate:2")
    ticket, calls = investigate(tmp_path, [entry])
    assert ticket.outcome == "no_change_needed" and len(calls) == 1


def test_already_fixed_requires_a_commit_touching_the_implementation(tmp_path):
    from tests.platform.test_batch_worktree import git, init_repo

    init_repo(tmp_path, "src/a.ts", "return remote.preview();\n")
    entry = disposition("already_fixed")
    entry["blockers"]["detail"] += " " + git(tmp_path, "rev-parse", "HEAD")
    ticket, calls = investigate(tmp_path, [entry])
    assert ticket.outcome == "no_change_needed" and len(calls) == 1


def test_on_demand_form_uses_current_attempt_and_never_overwrites_answers(tmp_path):
    from bugfix_platform.cli import main
    from bugfix_platform.workflow.resume import filled_ticket_ids

    ticket, _ = investigate(tmp_path, [disposition()])
    root = tmp_path / "out"
    args = ["feedback", "--root", str(root), "--create-form", ticket.defectId]
    assert main(args) == 0
    form = root / "defects/D1/feedback-form.md"
    text = form.read_text(encoding="utf-8")
    assert f"attemptId: {ticket.attemptId}" in text
    form.write_text(text.replace("<!-- ANSWER:notes -->", "<!-- ANSWER:notes -->已有反馈"), encoding="utf-8")
    assert main(args) == 0 and "已有反馈" in form.read_text(encoding="utf-8")
    assert filled_ticket_ids(root) == ["D1"]


@pytest.mark.parametrize("exhausted", [False, True])
def test_sdk_recheck_spends_analysis_turns_and_never_approves_interruption(tmp_path, monkeypatch, exhausted):
    from tests.platform.test_analyze_sdk import _install_fake_sdk

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_TRACE", "off")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.ts").write_text("return remote.preview();\n", encoding="utf-8")
    calls = []

    class ResultMessage(SimpleNamespace):
        pass

    async def query(*, prompt, options):
        calls.append((prompt, options))
        entry = disposition(snippet="wrong();" if len(calls) == 1 and not exhausted else "return remote.preview();")
        yield ResultMessage(
            result="", structured_output=entry, errors=[], session_id="sdk1",
            num_turns=2, usage={}, total_cost_usd=0.1 * len(calls),
            is_error=exhausted, subtype="error_max_turns" if exhausted else "success",
        )

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    report = run_analyst(work_dir=tmp_path, defect_batch=_batch(), code_knowledge=_knowledge(tmp_path),
                         analyze_mode="sdk", apply_fix=True, artifact_dir=tmp_path / "out",
                         fix_fn=lambda req: pytest.fail("unexpected edit"))
    ticket = report.tickets[0]
    if exhausted:
        assert ticket.outcome == "other_blocked" and ticket.analysisStatus == "incomplete"
        assert len(calls) == 1
    else:
        assert ticket.outcome == "outside_workspace"
        assert len(calls) == 2 and "One focused follow-up" in calls[1][0]
        assert calls[1][1]["resume"] == "sdk1" and calls[1][1]["max_turns"] <= 4
        assert ticket.sdkTurnBudgetUsed == 4 and ticket.analysisUsage.sdkCalls == 2
        assert not ticket.formatRepairUsage


def test_preview_never_slices_a_ticket_and_no_unearned_commit():
    ticket = {"defectId": "A", "ticket": {"title": "预览"}, "outcome": "patch_ready",
              "rootCause": {"summary": "第一个根因" * 50}, "patch": {"path": "summary.diff"}}
    report = {"tickets": [ticket, {**ticket, "defectId": "B", "rootCause": {"summary": "第二个根因" * 50}}]}
    full = render_report(report)
    limit = full.index("第二个根因") + 50
    preview = render_report(report, limit=limit)
    assert "其中 **0** 张已提交" in preview and len(preview) <= limit
    assert "第一个根因" in preview and "第二个根因" not in preview and 'id="ticket-2"' not in preview
    assert "完整报告" in preview
