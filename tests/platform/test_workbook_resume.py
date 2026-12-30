"""工作簿定位原批次、去重导入，并只续跑有效反馈票。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from bugfix_platform.agents.analyst.feedback_workbook import (
    FEEDBACK_HEADER,
    export_feedback_workbook,
)
from bugfix_platform.workflow.batch_runs import BatchLocateError, locate_batch_run
from bugfix_platform.workflow.resume import ResumeRequestError, resume_feedback_workbook
from tests.platform.test_resume_batch import _report, _seed, _ticket


def _place_run(work: Path, name: str, ids: list[str], batch_id: str) -> Path:
    root = work / ".bugfix-runs" / name
    _seed(root, work, ids, filled=set())
    (root / "run-identity.json").write_text(
        json.dumps({"batchId": batch_id, "round": 1, "workDir": str(work.resolve())}),
        encoding="utf-8",
    )
    export_feedback_workbook(root)
    return root


def _fill(path: Path, rows: dict[str, str]) -> Path:
    book = load_workbook(path)
    sheet = book["反馈"]
    headers = [cell.value for cell in sheet[1]]
    id_col = headers.index("defectId") + 1
    fb_col = headers.index(FEEDBACK_HEADER) + 1
    for row in range(2, sheet.max_row + 1):
        defect_id = str(sheet.cell(row, id_col).value or "")
        if defect_id in rows:
            sheet.cell(row, fb_col).value = rows[defect_id]
    book.save(path)
    return path


def test_locate_uses_batch_id_inside_work_dir_not_latest(tmp_path):
    work = tmp_path / "repo"
    older = _place_run(work, "older", ["D1"], "batch-old")
    newer = _place_run(work, "newer", ["D1"], "batch-new")
    (work / ".bugfix-runs" / "LATEST").write_text(str(newer), encoding="utf-8")
    assert locate_batch_run(work, "batch-old") == older
    with pytest.raises(BatchLocateError, match="找不到"):
        locate_batch_run(work, "missing")
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(BatchLocateError, match="工作目录"):
        locate_batch_run(other, "batch-old")


def test_locate_rejects_duplicate_or_cross_directory_records(tmp_path):
    work = tmp_path / "repo"
    _place_run(work, "one", ["D1"], "same")
    clone = work / ".bugfix-runs" / "two"
    _seed(clone, work, ["D1"], filled=set())
    (clone / "run-identity.json").write_text(
        json.dumps({"batchId": "same", "round": 1, "workDir": str(work.resolve())}),
        encoding="utf-8",
    )
    with pytest.raises(BatchLocateError, match="不唯一"):
        locate_batch_run(work, "same")

    foreign = tmp_path / "foreign"
    foreign.mkdir()
    stray = _place_run(work, "cross", ["D2"], "cross-id")
    (stray / "run-identity.json").write_text(
        json.dumps({"batchId": "cross-id", "round": 1, "workDir": str(foreign.resolve())}),
        encoding="utf-8",
    )
    with pytest.raises(BatchLocateError, match="工作目录"):
        locate_batch_run(work, "cross-id")


def test_workbook_resume_only_runs_filled_tickets(tmp_path, monkeypatch):
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1", "D2", "D3"], "batch-1")
    source = tmp_path / "user-feedback.xlsx"
    source.write_bytes((root / "defect-feedback.xlsx").read_bytes())
    _fill(source, {"D2": "切换设备后失败"})
    seen: dict[str, object] = {}
    finalized = []

    def finalize(directory):
        assert not (directory / ".write.lock").exists()
        finalized.append(json.loads((directory / "run-identity.json").read_text())["round"])

    monkeypatch.setattr("bugfix_platform.sdk.langfuse_export.finalize_run", finalize)

    def fake_analyst(**kwargs):
        seen.update(kwargs)
        return _report([_ticket("D2")], work)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", fake_analyst)
    result = resume_feedback_workbook(root, source, execute=True)
    assert finalized == [2]
    assert seen["ticket_ids"] == ["D2"]
    assert result.report is not None
    assert {ticket.defectId for ticket in result.report.tickets} == {"D1", "D2", "D3"}
    latest = load_workbook(root / "defect-feedback.xlsx")
    sheet = latest["反馈"]
    headers = [cell.value for cell in sheet[1]]
    fb = headers.index(FEEDBACK_HEADER) + 1
    prev = headers.index("上次用户反馈") + 1
    hidden = headers.index("defectId") + 1
    by_id = {
        sheet.cell(row, hidden).value: (
            sheet.cell(row, prev).value or "",
            sheet.cell(row, fb).value or "",
        )
        for row in range(2, sheet.max_row + 1)
    }
    assert by_id["D2"][0] == "切换设备后失败"
    assert by_id["D2"][1] == ""
    assert source.is_file()


def test_empty_or_repeated_workbook_does_not_call_model(tmp_path, monkeypatch):
    synced = []
    monkeypatch.setattr("bugfix_platform.workflow.resume._finalize_langfuse", synced.append)
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1", "D2"], "batch-1")
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.run_analyst",
        lambda **k: pytest.fail("must not run"),
    )
    empty = resume_feedback_workbook(root, root / "defect-feedback.xlsx", execute=True)
    assert empty.processed == []
    assert synced == []
    assert "没有新增" in empty.message

    source = tmp_path / "user-feedback.xlsx"
    source.write_bytes((root / "defect-feedback.xlsx").read_bytes())
    _fill(source, {"D1": "第一次反馈"})
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.run_analyst",
        lambda **k: _report([_ticket("D1")], work),
    )
    first = resume_feedback_workbook(root, source, execute=True)
    assert first.processed == ["D1"]
    assert synced == [root]
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.run_analyst",
        lambda **k: pytest.fail("must not rerun consumed feedback"),
    )
    again = resume_feedback_workbook(root, source, execute=True)
    assert synced == [root]
    assert again.processed == []
    assert again.skipped


def test_stale_new_feedback_asks_for_latest_sheet(tmp_path, monkeypatch):
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1"], "batch-1")
    source = root / "defect-feedback.xlsx"
    _fill(source, {"D1": "过期新反馈"})
    book = load_workbook(source)
    sheet = book["反馈"]
    headers = [cell.value for cell in sheet[1]]
    sheet.cell(2, headers.index("digest") + 1).value = "f" * 64
    sheet.cell(2, headers.index("attemptId") + 1).value = "old-attempt"
    book.save(source)
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.run_analyst",
        lambda **k: pytest.fail("stale feedback must not run"),
    )
    result = resume_feedback_workbook(root, source, execute=True)
    assert result.processed == []
    assert any("最新" in item["reason"] for item in result.row_errors)


def test_sheet_error_does_not_write_feedback(tmp_path):
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1"], "batch-1")
    source = root / "defect-feedback.xlsx"
    book = load_workbook(source)
    book["反馈"].cell(1, 1).value = "坏表头"
    book.save(source)
    with pytest.raises(ResumeRequestError, match="表头"):
        resume_feedback_workbook(root, source, execute=True)
    assert not list((root / "defects" / "D1" / "feedback").glob("*.json")) if (root / "defects" / "D1" / "feedback").exists() else True


def test_failed_ticket_keeps_retry_text_and_reuses_revision(tmp_path, monkeypatch):
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1", "D2"], "batch-1")
    source = tmp_path / "user-feedback.xlsx"
    source.write_bytes((root / "defect-feedback.xlsx").read_bytes())
    _fill(source, {"D1": "请重试", "D2": "另一票"})
    calls = []

    def flaky(**kwargs):
        calls.append(list(kwargs["ticket_ids"]))
        tickets = []
        for defect_id in kwargs["ticket_ids"]:
            if defect_id == "D1" and len(calls) == 1:
                blocked = _ticket("D1").model_dump()
                blocked.update({
                    "outcome": "other_blocked",
                    "blockers": {"kind": "other_blocked", "detail": "sdk analysis unusable"},
                })
                tickets.append(type(_ticket("D1")).model_validate(blocked))
            else:
                tickets.append(_ticket(defect_id))
        return _report(tickets, work)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", flaky)
    first = resume_feedback_workbook(root, source, execute=True)
    assert "D1" in first.failed
    assert first.processed == ["D2"]
    book = load_workbook(root / "defect-feedback.xlsx")
    sheet = book["反馈"]
    headers = [cell.value for cell in sheet[1]]
    hidden = headers.index("defectId") + 1
    current = headers.index(FEEDBACK_HEADER) + 1
    pending = {
        sheet.cell(row, hidden).value: sheet.cell(row, current).value or ""
        for row in range(2, sheet.max_row + 1)
    }
    assert pending["D1"] == "请重试"
    imported = list((root / "defects" / "D1" / "feedback").glob("*.json"))
    second = resume_feedback_workbook(root, root / "defect-feedback.xlsx", execute=True)
    assert second.processed == ["D1"]
    assert list((root / "defects" / "D1" / "feedback").glob("*.json")) == imported


def test_workbook_twenty_tickets_ignore_old_forms_and_preserve_user_file(tmp_path, monkeypatch):
    work = tmp_path / "repo"
    ids = ["01009", *[f"D{i}" for i in range(1, 20)]]
    root = _place_run(work, "run", ids, "batch-20")
    form = root / "defects" / "01009" / "feedback-form.md"
    form.write_text(form.read_text(encoding="utf-8").replace(
        "<!-- ANSWER:observed -->", "<!-- ANSWER:observed -->old answer"
    ), encoding="utf-8")
    source = _fill(root / "defect-feedback.xlsx", {key: "new answer" for key in ids[:3]})
    original = source.read_bytes()

    def run(**kwargs):
        assert kwargs["ticket_ids"] == ids[:3]
        assert kwargs["preserve_filled_form"]
        assert not kwargs["apply_fix"]
        assert kwargs["revisions"]["01009"].feedbackText == "new answer"
        assert "old answer" not in kwargs["revisions"]["01009"].observed
        return _report([_ticket(key) for key in ids[:3]], work)

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.run_analyst", run)
    result = resume_feedback_workbook(root, source, execute=True)
    assert result.processed == ids[:3] and len(result.skipped) == 17
    assert len(result.report.tickets) == 20
    assert source.read_bytes() == original
    assert load_workbook(next(root.glob("*-r2.xlsx")))["反馈"].max_row == 21


@pytest.mark.parametrize("field", ["digest", "attemptId", "缺陷编号"])
def test_missing_binding_rejected_even_when_retrying(tmp_path, monkeypatch, field):
    work = tmp_path / "repo"
    root = _place_run(work, "run", ["D1"], "batch-1")
    source = _fill(next(root.glob("*-r1.xlsx")), {"D1": "重试"})
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.run_analyst", lambda **kwargs: _report([], work),
    )
    first = resume_feedback_workbook(root, source, execute=True)
    assert "D1" in first.failed and not first.processed
    assert "本轮续跑失败" in next(root.glob("*-r2.md")).read_text(encoding="utf-8")
    book = load_workbook(source)
    sheet = book["反馈"]
    sheet.cell(2, [c.value for c in sheet[1]].index(field) + 1).value = None
    book.save(source)
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.run_analyst", lambda **kwargs: pytest.fail("invalid binding"),
    )
    second = resume_feedback_workbook(root, source, execute=True)
    assert second.row_errors and not second.processed


def test_resume_stops_on_dirty_analysis_and_preserves_feedback(tmp_path, monkeypatch):
    from bugfix_platform.agents.analyst.batch_worktree import BatchWorktree
    from bugfix_platform.agents.analyst.sessions import load_latest_attempt
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import init_repo
    from tests.platform.test_resume_batch import _knowledge

    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    work = tmp_path / "repo"
    init_repo(work, "tracked.txt", "baseline")
    ids = ["D1", "D2", "D3"]
    root = _place_run(work, "run", ids, "batch")
    batch = BatchWorktree.open(work, root, _knowledge(work, ids).repoRoots,
                               create=True, resume=False, branch_name="bugfix/test")
    original = {did: load_latest_attempt(root, did).attemptId for did in ids}
    path = _fill(root / "defect-feedback.xlsx", {
        "D1": "该缺陷不需要关注", "D2": "不要忽略，仍需修复", "D3": "补充信息",
    })
    calls = []

    def analyze(req):
        calls.append(req.ticket.defectId)
        (Path(req.work_dir) / "tracked.txt").write_text("external change")
        return AnalyzeResult(ok=True, source="sdk", payload={
            "outcome": "plan_only", "rootCause": {"summary": "cause"},
            "proposedFix": {"summary": "fix"}, "localization": {"candidates": []},
        })

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_analyze_runner", lambda mode: analyze)
    result = resume_feedback_workbook(root, path, execute=True, apply_fix=True)
    assert calls == ["D2"]
    assert result.processed == ["D1"]
    assert result.report.tickets[0].outcome == "no_change_needed"
    assert set(result.failed) == {"D2", "D3"}
    assert "tracked.txt" in result.failed["D2"]
    assert (batch.root / "tracked.txt").read_text() == "external change"
    assert (work / "tracked.txt").read_text() == "baseline"
    assert list((root / "rounds").glob("*.json"))
    for did in ids[1:]:
        assert load_latest_attempt(root, did).attemptId == original[did]
    retry = resume_feedback_workbook(root, next(root.glob("*-r2.xlsx")), execute=True, apply_fix=True)
    assert set(retry.failed) == {"D2", "D3"}
    assert not retry.row_errors and calls == ["D2"]

    # Simulate the owner resolving the external change, without resetting the batch.
    (batch.root / "tracked.txt").write_text("baseline")
    def clean_analysis(req):
        calls.append(req.ticket.defectId)
        return AnalyzeResult(ok=True, source="sdk", payload={
            "outcome": "plan_only", "rootCause": {"summary": "cause"},
            "proposedFix": {"summary": "fix"}, "localization": {"candidates": []},
        })

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_analyze_runner", lambda mode: clean_analysis)
    resolved = resume_feedback_workbook(root, next(root.glob("*-r3.xlsx")), execute=True, apply_fix=False)
    assert not resolved.row_errors and not resolved.failed
    assert resolved.processed == ["D2", "D3"]
    assert calls == ["D2", "D2", "D3"]


def test_workbook_resume_reads_new_local_commit(tmp_path, monkeypatch):
    from bugfix_platform.agents.analyst.batch_worktree import BatchWorktree
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import git, init_repo
    from tests.platform.test_resume_batch import _knowledge

    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    work = tmp_path / "repo"
    init_repo(work, "tracked.txt", "baseline")
    root = _place_run(work, "run", ["D1"], "batch")
    BatchWorktree.open(work, root, _knowledge(work, ["D1"]).repoRoots,
                       create=True, resume=False, branch_name="bugfix/test")
    calls = []

    def analyze(req):
        calls.append(((Path(req.work_dir) / "tracked.txt").read_text(), req))
        return AnalyzeResult(ok=True, source="sdk", session_id="old-session", payload={
            "outcome": "plan_only", "rootCause": {"summary": "cause"},
            "proposedFix": {"summary": "fix"}, "localization": {"candidates": []},
        })

    monkeypatch.setattr("bugfix_platform.agents.analyst.run.create_analyze_runner", lambda mode: analyze)
    path = _fill(root / "defect-feedback.xlsx", {"D1": "请检查翻译键"})
    assert resume_feedback_workbook(root, path, execute=True, apply_fix=False).processed == ["D1"]
    (work / "tracked.txt").write_text("added key")
    git(work, "commit", "-am", "add missing key")
    path = _fill(next(root.glob("*-r2.xlsx")), {"D1": "翻译键已补齐"})
    assert resume_feedback_workbook(root, path, execute=True, apply_fix=False).processed == ["D1"]
    assert [content for content, _ in calls] == ["baseline", "added key"]
    request = calls[-1][1]
    assert request.previous_attempt["sourceDrift"]
    assert request.resume_session_id is None and request.tool_history is None
