"""批量续跑：只重算填了反馈的票，其余票沿用上一轮结果。

第一轮产出的 ``defects/<票号>/feedback-form.md`` 是「当前这一轮待填」的表单。
用户填几张，``resume`` 就重算几张；没填的票不能用空 revision 白跑一遍。
"""

from __future__ import annotations

import json
import re
import runpy
import sys
from collections import Counter
from pathlib import Path

import pytest

from bugfix_contracts.analysis_report import (
    AnalysisReport, AnalysisSnapshot, Localization, ProposedFix, RootCause, TicketReport, TicketSlice,
)
from bugfix_contracts.code_knowledge import CodeKnowledge
from bugfix_platform.workflow import resume as resume_mod
from bugfix_platform.workflow.resume import ResumeRequestError, filled_ticket_ids, resume_defects


def _ticket(defect_id: str, *, outcome: str = "plan_only", allowed: bool = False) -> TicketReport:
    return TicketReport.model_validate({
        "defectId": defect_id,
        "ticket": TicketSlice.model_validate({"observed": "o", "expected": "e", "steps": "s"}),
        "outcome": outcome,
        "localization": Localization(candidates=[]),
        "rootCause": RootCause(summary=f"{defect_id} summary", claims=[]),
        "proposedFix": ProposedFix(summary="fix"),
        "analysisStatus": "completed",
        "actionability": {"allowed": allowed, "reason": "" if allowed else "n/a"},
    })


def _report(tickets: list[TicketReport], work: Path) -> AnalysisReport:
    return AnalysisReport.model_validate({
        "schemaVersion": "0.4.0",
        "productLine": "hc",
        "workDir": str(work),
        "generatedAt": "2026-01-01T00:00:00Z",
        "summary": {"total": len(tickets), "byOutcome": {}},
        "tickets": [t.model_dump() for t in tickets],
    })


def _knowledge(work: Path, ids: list[str]) -> CodeKnowledge:
    return CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "hc", "workDir": str(work),
        "partial": False, "generatedAt": "2026-01-01T00:00:00Z",
        "repoRoots": [{"path": "."}], "cartographyProfile": "electron_node",
        "secondaryHints": [], "techStack": {"languages": ["ts"], "frameworks": []},
        "architecture": {"summary": "mini", "entryPoints": [], "modules": []},
        "conventions": {"fromClaudeMd": [], "fromRules": []},
        "boundSkills": [], "specAtlas": {"frameworkId": "unknown", "entries": []},
        "capabilities": {"codeGraph": False, "runtimeVerify": False},
        "defectCodeMatches": [
            {"defectId": did, "candidates": [], "confidence": "low", "gap": "no_path_token_overlap"}
            for did in ids
        ],
    })


def _batch(work: Path, ids: list[str]):
    from bugfix_contracts.defect_batch import DefectBatch
    return DefectBatch.model_validate({
        "schemaVersion": "0.5.0", "productLine": "hc", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z",
        "funnel": {"total": len(ids), "strict": len(ids)},
        "tickets": [
            {"defectId": did, "title": f"t {did}", "pool": "strict",
             "expectQuality": "explicit", "testModule": "m", "titleTag": "g",
             "intent": "ui_layout", "observed": "o", "expected": "e", "steps": "s",
             "intentRationale": "r"}
            for did in ids
        ],
    })


def _form(defect_id: str, attempt_id: str, *, filled: bool) -> str:
    body = "用户补充说明\n" if filled else "\n"
    return (
        "<!-- BUGFIX_FEEDBACK_FORM -->\n"
        f"formId: {attempt_id}\n"
        f"defectId: {defect_id}\n"
        f"attemptId: {attempt_id}\n"
        "digest: " + "0" * 64 + "\n"
        "baseRevisionId: \n"
        "\n"
        "### observed（可选）\n"
        f"<!-- ANSWER:observed -->{body}<!-- /ANSWER:observed -->\n"
    )


def _seed(
    root: Path, work: Path, ids: list[str], *, filled: set[str],
    allowed: set[str] | None = None,
) -> dict[str, str]:
    """造首轮产物：每票一个 attempt（含 analysis 快照）、一张票级表单、一份汇总报告。"""
    allowed = allowed or set()
    root.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    (root / "defect-batch.json").write_text(_batch(work, ids).model_dump_json(), encoding="utf-8")
    (root / "code-knowledge.json").write_text(_knowledge(work, ids).model_dump_json(), encoding="utf-8")
    attempts: dict[str, str] = {}
    for index, defect_id in enumerate(ids):
        attempt_id = f"{defect_id.lower().replace('-', '')}att{index}"
        attempts[defect_id] = attempt_id
        adir = root / "defects" / defect_id / "attempts" / attempt_id
        adir.mkdir(parents=True, exist_ok=True)
        (adir / "attempt.json").write_text(
            json.dumps({"schemaVersion": "0.4.0", "attemptId": attempt_id, "defectId": defect_id,
                        "revisionId": f"{defect_id}:v0", "execution": "completed",
                        "resolution": "analysis_only"}, ensure_ascii=False),
            encoding="utf-8",
        )
        snapshot = AnalysisSnapshot.model_validate({
            "digest": "0" * 64,
            "ticketReport": _ticket(defect_id, allowed=defect_id in allowed).model_dump(),
            "effectiveRevision": {"revisionId": f"{defect_id}:v0", "defectId": defect_id,
                                  "observed": "o", "expected": "e", "steps": "s"},
            "baseRevisionId": f"{defect_id}:v0",
        })
        (adir / "analysis.json").write_text(snapshot.model_dump_json(), encoding="utf-8")
        (root / "defects" / defect_id / "latest.json").write_text(
            json.dumps({"attemptId": attempt_id, "path": str(adir / "attempt.json")}),
            encoding="utf-8",
        )
        (root / "defects" / defect_id / "feedback-form.md").write_text(
            _form(defect_id, attempt_id, filled=defect_id in filled), encoding="utf-8",
        )
    report = _report([_ticket(d, allowed=d in allowed) for d in ids], work)
    (root / "analysis-report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return attempts


def test_scan_returns_only_filled_forms(tmp_path):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2", "D3"], filled={"D1", "D3"})
    assert filled_ticket_ids(root) == ["D1", "D3"]


def test_scan_selects_stale_filled_form_for_validation(tmp_path):
    """已消费的表单绑定上一轮，不能再被扫成待续跑。"""
    root = tmp_path / "run"
    attempts = _seed(root, tmp_path / "repo", ["D1"], filled={"D1"})
    newer = root / "defects" / "D1" / "attempts" / "newer"
    newer.mkdir(parents=True)
    (root / "defects" / "D1" / "latest.json").write_text(
        json.dumps({"attemptId": "newer", "path": str(newer / "attempt.json")}), encoding="utf-8",
    )
    assert filled_ticket_ids(root) == ["D1"]
    assert attempts["D1"] != "newer"


def test_resume_only_reruns_filled_tickets(tmp_path, monkeypatch):
    root = tmp_path / "run"
    attempts = _seed(root, tmp_path / "repo", ["D1", "D2", "D3"], filled={"D2"})
    seen: dict[str, object] = {}
    def fake_analyst(**kwargs):
        seen.update(kwargs)
        return _report([_ticket("D2", allowed=True)], tmp_path / "repo")

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    report = resume_defects(root, execute=True)

    assert seen["ticket_ids"] == ["D2"]
    assert seen["parent_attempt_ids"] == {"D2": attempts["D2"]}
    assert report is not None
    by_id = {t.defectId: t for t in report.tickets}
    assert set(by_id) == {"D1", "D2", "D3"}
    assert by_id["D2"].actionability["allowed"] is True
    assert by_id["D1"].actionability["allowed"] is False
    assert by_id["D3"].actionability["allowed"] is False


def test_resume_requires_some_filled_form(tmp_path, monkeypatch):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1"], filled=set())
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", lambda **k: pytest.fail("must not run"))
    with pytest.raises(ResumeRequestError, match="没有可续跑的票"):
        resume_defects(root, execute=True)


def test_resume_rolls_back_regressed_ticket(tmp_path, monkeypatch):
    """重跑变差时保留上一轮结论，避免续跑把可用结果改坏。"""
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2"], filled={"D1"}, allowed={"D1"})
    good = _ticket("D1", outcome="plan_only", allowed=True)
    previous = _report([good, _ticket("D2")], tmp_path / "repo")
    (root / "analysis-report.json").write_text(previous.model_dump_json(indent=2), encoding="utf-8")
    blocked = TicketReport.model_validate({
        **_ticket("D1").model_dump(),
        "outcome": "other_blocked",
        "blockers": {"kind": "other_blocked", "detail": "sdk analysis unusable"},
    })

    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.run_analyst",
        lambda **k: _report([blocked], tmp_path / "repo"),
    )
    report = resume_defects(root, execute=True)

    assert report is not None
    by_id = {t.defectId: t for t in report.tickets}
    assert by_id["D1"].outcome == "plan_only"
    assert by_id["D1"].actionability["allowed"] is True
    failures = list((root / "rounds").glob("resume-failures-*.json"))
    assert failures and "D1" in failures[0].read_text(encoding="utf-8")


def test_explicit_defect_ids_still_supported(tmp_path, monkeypatch):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2"], filled=set())
    seen: dict[str, object] = {}

    def fake_analyst(**kwargs):
        seen.update(kwargs)
        return _report([_ticket("D1")], tmp_path / "repo")

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    resume_defects(root, ["D1"], execute=True)
    assert seen["ticket_ids"] == ["D1"]


def test_unknown_defect_rejected(tmp_path, monkeypatch):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1"], filled=set())
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", lambda **k: pytest.fail("must not run"))
    with pytest.raises(ResumeRequestError, match="unknown defect"):
        resume_defects(root, ["NOPE"], execute=True)


def test_dry_run_previews_without_spending(tmp_path, monkeypatch):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2"], filled={"D1", "D2"})
    decisions: list[str] = []
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", lambda **k: pytest.fail("must not run"))
    result = resume_defects(root, execute=False, on_decision=lambda d: decisions.append(d.action))
    assert result is None
    assert len(decisions) == 2


def test_gbk_form_is_readable(tmp_path):
    """中文 Windows 记事本默认存 GBK；读不了就等于用户填了白填。"""
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1"], filled=set())
    form = root / "defects" / "D1" / "feedback-form.md"
    form.write_bytes(_form("D1", _attempt_id(root, "D1"), filled=True).encode("gb18030"))
    assert filled_ticket_ids(root) == ["D1"]


def _attempt_id(root: Path, defect_id: str) -> str:
    return json.loads((root / "defects" / defect_id / "latest.json").read_text(encoding="utf-8"))["attemptId"]


def test_filled_form_is_imported_into_the_round(tmp_path, monkeypatch):
    """填了表却只重跑不导入，等于用户白填 —— 答案必须进 revisions。"""
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1", "D2"], filled={"D1"})
    seen: dict[str, object] = {}

    def fake_analyst(**kwargs):
        seen.update(kwargs)
        return _report([_ticket("D1")], tmp_path / "repo")

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    resume_defects(root, execute=True)

    revision = seen["revisions"]["D1"]
    assert revision is not None
    assert revision.observed == "用户补充说明"
    # 导入结果落盘，后续轮次可以继续引用
    assert (root / "defects" / "D1" / "feedback-latest.json").is_file()


def test_expired_form_does_not_run_with_previous_revision(tmp_path, monkeypatch):
    root = tmp_path / "run"
    _seed(root, tmp_path / "repo", ["D1"], filled={"D1"})
    form = root / "defects" / "D1" / "feedback-form.md"
    form.write_text(
        form.read_text(encoding="utf-8").replace("attemptId: ", "attemptId: dead", 1),
        encoding="utf-8",
    )
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", lambda **k: pytest.fail("must not run"))
    rounds = []
    resume_defects(root, ["D1"], execute=True, on_round=rounds.append)
    assert "D1" in rounds[0].failed
    assert not (form.parent / "feedback-latest.json").exists()
    assert "attemptId: dead" in form.read_text(encoding="utf-8")


def test_form_round_trip_does_not_double_carriage_returns(tmp_path):
    """原样读回再写回时不能再转一次换行，否则 \\r\\n 会变成 \\r\\r\\n。"""
    from bugfix_platform.agents.analyst.analysis_store import read_form_text, write_form_text

    form = tmp_path / "feedback-form.md"
    form.write_bytes(b"line1\r\nline2\r\n")
    write_form_text(form, read_form_text(form))
    assert form.read_bytes() == b"line1\r\nline2\r\n"


def test_form_is_replaced_once_attempt_advances(tmp_path):
    """决策 1A：票级表单代表当前轮，attempt 前进后旧表让位并归档。"""
    from bugfix_platform.agents.analyst.analysis_store import _archive_consumed_form, _should_reset_form

    form = tmp_path / "feedback-form.md"
    form.write_text(_form("D1", "old", filled=True), encoding="utf-8")
    assert _should_reset_form(form, "new") is True
    assert _should_reset_form(form, "old") is False
    _archive_consumed_form(tmp_path, "D1", form)
    archived = list((tmp_path / "defects" / "D1" / "feedback" / "forms-archive").glob("consumed-*.md"))
    assert len(archived) == 1
    assert "用户补充说明" in archived[0].read_text(encoding="utf-8")


def test_invalid_form_does_not_prevent_other_tickets_from_running(tmp_path, monkeypatch):
    root = tmp_path / "run"
    work = tmp_path / "repo"
    _seed(root, work, ["D1", "D2"], filled={"D1", "D2"})
    form = root / "defects" / "D1" / "feedback-form.md"
    invalid = form.read_text(encoding="utf-8").replace("0" * 64, "1" * 64)
    form.write_text(invalid, encoding="utf-8")

    def analyze(**kwargs):
        assert kwargs["ticket_ids"] == ["D2"]
        assert kwargs["revisions"]["D2"].observed == "用户补充说明"
        return _report([_ticket("D2")], work)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", analyze)
    rounds = []
    resume_defects(root, execute=True, on_round=rounds.append)
    assert "stale form" in rounds[0].failed["D1"]
    assert rounds[0].succeeded == ["D2"]
    assert form.read_text(encoding="utf-8") == invalid
    assert not (form.parent / "feedback-latest.json").exists()


def _nexas_run():
    return runpy.run_path(str(Path(__file__).resolve().parents[2] / "packaging/platform/graph.py"))["run_workflow"]


def test_nexas_single_resume_keeps_explicit_revision_and_reads_gb18030_form(tmp_path, monkeypatch):
    from bugfix_contracts.repair import Feedback
    from bugfix_platform.agents.analyst.feedback import import_feedback

    root = tmp_path / "run"
    work = tmp_path / "repo"
    parents = _seed(root, work, ["D1"], filled={"D1"})
    prior = import_feedback(root, Feedback(
        feedbackId="saved", defectId="D1", attemptId=parents["D1"], observed="selected feedback",
    ))
    folder = root / "defects" / "D1"
    form = folder / "feedback-form.md"
    form.write_bytes(form.read_text(encoding="utf-8").encode("gb18030"))
    pointer = folder / "feedback-latest.json"
    original_pointer, original_form = pointer.read_bytes(), form.read_bytes()
    used = []
    budgets = []

    def analyze(**kwargs):
        used.append(kwargs["revisions"]["D1"].observed)
        budgets.append(kwargs["agent3_max_turns"])
        return _report([_ticket("D1")], work)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", analyze)
    run = _nexas_run()
    params = {"action": "resume", "artifact_dir": str(root), "defect_id": "D1"}
    explicit = {**params, "revision_id": prior.revisionId, "agent3_max_turns": 40}
    assert run({"input": json.dumps(explicit)})["ok"]
    assert used == ["selected feedback"]
    assert pointer.read_bytes() == original_pointer
    assert form.read_bytes() == original_form
    assert run({"input": json.dumps(params)})["ok"]
    assert used == ["selected feedback", "用户补充说明"]
    assert budgets == [40, None]


def test_explicit_revision_preserves_pending_form_for_manual_review(tmp_path, monkeypatch):
    from bugfix_platform.workflow.resume import create_feedback_form
    from bugfix_contracts.repair import Feedback
    from bugfix_platform.agents.analyst.feedback import import_feedback
    from bugfix_platform.agents.analyst.sessions import load_latest_attempt
    from bugfix_platform.sdk.analyze import heuristic_analyze

    root = tmp_path / "run"
    parents = _seed(root, tmp_path / "repo", ["D1"], filled={"D1"})
    prior = import_feedback(root, Feedback(
        feedbackId="saved", defectId="D1", attemptId=parents["D1"], observed="selected feedback",
    ))
    folder = root / "defects" / "D1"
    form = folder / "feedback-form.md"
    content = form.read_text(encoding="utf-8").replace("\n", "\r\n").encode("gb18030")
    form.write_bytes(content)
    pointer = (folder / "feedback-latest.json").read_bytes()
    calls = []

    def analyze(req):
        calls.append(req.ticket.observed)
        return heuristic_analyze(req)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_analyze_runner", lambda mode: analyze)
    run = _nexas_run()
    params = {"action": "resume", "artifact_dir": str(root), "trace_mode": "off"}
    first = run({"input": json.dumps({**params, "defect_id": "D1", "revision_id": prior.revisionId})})
    attempt = load_latest_attempt(root, "D1").attemptId
    assert first["ok"] and "表单待人工复核" in first["result"]
    assert "[补充或修订信息](defects/D1/feedback-form.md)" not in first["result"]
    assert f"[本轮反馈模板](defects/D1/attempts/{attempt}/feedback-form.md)" in first["result"]
    with pytest.raises(ValueError, match="请人工复核"):
        create_feedback_form(root, "D1")
    assert attempt != parents["D1"]
    assert form.read_bytes() == content
    assert filled_ticket_ids(root) == ["D1"]
    assert (folder / "feedback-latest.json").read_bytes() == pointer

    second = run({"input": json.dumps(params)})
    assert not second["ok"] and "请人工复核" in second["result"]
    assert calls == ["selected feedback"]
    assert form.read_bytes() == content
    assert load_latest_attempt(root, "D1").attemptId == attempt

    template = (folder / "attempts" / attempt / "feedback-form.md").read_text(encoding="utf-8")
    form.write_text(template.replace(
        "<!-- ANSWER:observed -->\n", "<!-- ANSWER:observed -->\nreviewed feedback\n",
    ), encoding="utf-8")
    assert run({"input": json.dumps(params)})["ok"]
    assert calls == ["selected feedback", "reviewed feedback"]
    assert filled_ticket_ids(root) == []


@pytest.mark.parametrize(("failure_mode", "omit_tool_ids"), [
    ("analysis", False), ("verification", False), ("environment", False),
    ("verification", True), ("environment", True), ("commit", False),
])
def test_nexas_retries_only_failed_filled_ticket_with_same_json(tmp_path, monkeypatch, failure_mode, omit_tool_ids, offline_cartography):
    from bugfix_contracts.repair import VerificationRun
    from bugfix_platform.agents.analyst.analysis_store import load_analysis_snapshot
    from bugfix_platform.agents.analyst.feedback_document import _meta
    from bugfix_platform.agents.analyst.report_store import load_or_rebuild_analysis_report
    from bugfix_platform.agents.analyst.sessions import load_latest_attempt
    from bugfix_platform.agents.analyst.batch_worktree import BatchWorktree

    def platform_checks(*args, **kwargs):
        result = "passed"
        if calls == ["D1", "D2"]:
            result = {"verification": "failed", "environment": "blocked"}.get(failure_mode, "passed")
        return [VerificationRun(command=["syntax"], result=result, coverage="syntax",
                                exitCode={"passed": 0, "failed": 1}.get(result))]

    monkeypatch.setattr("bugfix_platform.agents.analyst.attempt.platform_checks", platform_checks)
    from bugfix_platform.sdk.analyze import AnalyzeResult, heuristic_analyze
    from bugfix_platform.sdk.fix import FixResult
    from tests.platform.test_batch_worktree import git, init_repo
    from tests.platform.test_repair_entry import _declare_commands, _native_bash

    repo = tmp_path / "repo"
    target = "src/preview.js"
    init_repo(repo, target, "export const preview = 'BASE';\n")
    apply_fix = failure_mode != "analysis"
    root = tmp_path / "run"
    ids = ["D1", "D2", "D3"]
    batch = tmp_path / "batch.json"
    batch.write_text(_batch(repo, ids).model_dump_json(), encoding="utf-8")
    run = _nexas_run()
    params = {
        "action": "run", "work_dir": str(repo), "artifact_dir": str(root), "defect_batch": str(batch),
        "cartography_profile": "electron_node",
        "trace_mode": "off",
    }
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_analyze_runner", lambda mode: heuristic_analyze)
    assert run({"input": json.dumps(params)})["ok"]

    def form(ticket):
        return root / "defects" / ticket / "feedback-form.md"

    def assert_consistent():
        report = json.loads((root / "analysis-report.json").read_text(encoding="utf-8"))
        assert report["summary"]["byOutcome"] == Counter(t["outcome"] for t in report["tickets"])
        for ticket in report["tickets"]:
            defect_id, attempt_id = ticket["defectId"], ticket["attemptId"]
            assert load_latest_attempt(root, defect_id).attemptId == attempt_id
            assert _meta(form(defect_id).read_text(encoding="utf-8"))["attemptId"] == attempt_id
        rebuilt = load_or_rebuild_analysis_report(root)
        ids_by_ticket = {t["defectId"]: t["attemptId"] for t in report["tickets"]}
        assert {t.defectId: t.attemptId for t in rebuilt.tickets} == ids_by_ticket
        return ids_by_ticket

    from bugfix_platform.agents.analyst.analysis_store import create_feedback_form
    for defect_id in ids:
        create_feedback_form(root, defect_id)
    before = assert_consistent()
    for defect_id in ("D1", "D2"):
        source = form(defect_id).read_text(encoding="utf-8")
        text, count = re.subn(
            r"(<!-- ANSWER:observed -->).*?(<!-- /ANSWER:observed -->)",
            lambda m: m[1] + f"\n新反馈 {defect_id}\n" + m[2], source, flags=re.S,
        )
        assert count == 1
        form(defect_id).write_text(text, encoding="utf-8")
    retry_form, unfilled_form = form("D2").read_bytes(), form("D3").read_bytes()
    calls = []

    def analyze(req):
        defect_id = req.ticket.defectId
        calls.append(defect_id)
        assert req.ticket.observed == f"新反馈 {defect_id}"
        assert req.previous_attempt["attemptId"] == before[defect_id]
        if not apply_fix and calls == ["D1", "D2"]:
            raise RuntimeError("temporary analysis error")
        if not apply_fix:
            return heuristic_analyze(req)
        current = (Path(req.work_dir) / target).read_text(encoding="utf-8").strip()
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed,
            "outcome": "plan_only",
            "rootCause": {"summary": "preview returns stale state"},
            "proposedFix": {"summary": "restore preview state", "targetFiles": [target]},
            "localization": {"candidates": [{"path": target, "why": "stale state", "snippet": current}]},
        })

    script = (
        "import sys; print('sh: vite: not found'); sys.exit(127)" if failure_mode == "environment"
        else "import sys; print('verification failed'); sys.exit(1)"
    )
    check = (sys.executable, "-c", script)

    def fix(req):
        source = Path(req.worktree_path) / target
        current = source.read_text(encoding="utf-8")
        ticket = req.ticket.defectId
        if ticket == "D1":
            assert "'BASE'" in current
            updated = current.replace("'BASE'", "'FIRST'")
        else:
            if req.analysis.get("retryFeedback"):
                assert failure_mode == "verification" and "'SECOND'" in current
            else:
                assert "'FIRST'" in current
            updated = current.replace("'FIRST'", "'SECOND'")
        source.write_text(updated, encoding="utf-8")
        assert req.max_turns is None
        ids = [_native_bash(req, check)] if failure_mode in {"verification", "environment"} and calls == ["D1", "D2"] else []
        return FixResult(ok=True, source="sdk", payload={
            "commitMessage": f"fix: apply {ticket}",
            **({"verificationToolIds": ids} if not omit_tool_ids else {}),
            "targetQuote": req.ticket.expected or req.ticket.observed or req.ticket.title,
            "changedLine": updated.strip(),
            "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
            "semanticReview": "preview now returns the intended state",
        })

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_analyze_runner", lambda mode: analyze)
    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_fix_runner", lambda: fix)
    params = {"action": "resume", "artifact_dir": str(root), "trace_mode": "off"}
    if apply_fix:
        monkeypatch.setattr("bugfix_platform.sdk.credentials.has_credentials", lambda: True)
        monkeypatch.setattr("bugfix_platform.agents.analyst.run.has_credentials", lambda: True)
        params.update(apply_fix=True, repair_skill=str(_declare_commands(tmp_path, check)))
    if failure_mode == "commit":
        commit = BatchWorktree.commit

        def commit_with_failure(batch, bases, patch, message):
            # 提交信息现在统一带票号后缀，判断时按「前缀 + 票号」匹配
            if message.startswith("fix: apply") and "D2" in message and calls == ["D1", "D2"]:
                raise RuntimeError("temporary commit failure")
            return commit(batch, bases, patch, message)

        monkeypatch.setattr(BatchWorktree, "commit", commit_with_failure)
    state = {"input": json.dumps(params)}
    first = run(state)
    assert first["ok"] and "部分成功" in first["summary"]
    assert "本轮成功：D1" in first["result"] and "本轮未选中：D3" in first["result"]
    reason = {
        "analysis": "RuntimeError: temporary analysis error",
        "verification": "Verification of the final candidate failed",
        "environment": "Verification of the final candidate was blocked by the environment",
        "commit": "temporary commit failure",
    }[failure_mode]
    assert f"D2: {reason}" in first["result"]
    assert calls == ["D1", "D2"]
    after_first = assert_consistent()
    assert after_first["D1"] != before["D1"]
    assert after_first["D2"] == before["D2"] and after_first["D3"] == before["D3"]
    assert form("D2").read_bytes() == retry_form
    assert form("D3").read_bytes() == unfilled_form
    assert filled_ticket_ids(root) == ["D2"]
    failure, = (root / "rounds").glob("resume-failures-*.json")
    assert json.loads(failure.read_text(encoding="utf-8"))[0]["defectId"] == "D2"
    failed_attempt, = (p for p in (root / "defects" / "D2" / "attempts").iterdir() if p.name != before["D2"])
    failed = load_analysis_snapshot(root, "D2", failed_attempt.name).ticketReport
    if apply_fix:
        assert failed.outcome == "plan_only" and failed.deliveryError == reason
        assert failed.diagnosticPatch and not failed.repairShas
        if failure_mode in {"verification", "environment"}:
            assert failed.verifyStatus == ("failed" if failure_mode == "verification" else "blocked")
            # 平台自己的语法 / lint 检查也会记在这里；这里只看模型声明的那条验证。
            platform = {"syntax", "compile", "lint"}
            receipts = [c for c in failed.suggestedVerify.commands if c["coverage"] not in platform]
            assert len(receipts) == (3 if failure_mode == "verification" else 1)
            assert all(not c["candidateDigest"] and not c["blocking"] and c["logRef"] for c in receipts)
        first_report = json.loads((root / "analysis-report.json").read_text(encoding="utf-8"))
        worktree = Path(first_report["batchWorktree"])
        assert "'FIRST'" in (worktree / target).read_text(encoding="utf-8")
        first_sha = git(worktree, "rev-parse", "HEAD")
    else:
        assert failed.outcome == "other_blocked"

    second = run(state)
    assert second["ok"] and "本轮成功：D2" in second["result"]
    assert calls == ["D1", "D2", "D2"]
    after_second = assert_consistent()
    assert after_second["D2"] != after_first["D2"]
    assert after_second["D1"] == after_first["D1"] and after_second["D3"] == before["D3"]
    assert filled_ticket_ids(root) == []
    if apply_fix:
        assert git(worktree, "rev-parse", "HEAD^") == first_sha
        assert "'SECOND'" in (worktree / target).read_text(encoding="utf-8")
        assert "'BASE'" in (repo / target).read_text(encoding="utf-8")
    for defect_id in ("D1", "D2"):
        archived, = (form(defect_id).parent / "feedback" / "forms-archive").glob("consumed-*.md")
        assert f"新反馈 {defect_id}" in archived.read_text(encoding="utf-8")
