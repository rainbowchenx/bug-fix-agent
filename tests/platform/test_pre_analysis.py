import json
import runpy
from pathlib import Path

import pytest
from openpyxl import load_workbook

from bugfix_platform.agents.analyst.feedback_workbook import WorkbookError, read_feedback_workbook
from tests.helpers import ROOT, defect_batch_from_hc1, ensure_git_repo


def test_supplement_is_in_investigation_analysis_and_repair_prompts(tmp_path):
    from bugfix_platform.sdk import analyze, cartography, fix
    from tests.platform.test_screenshots import _analyze_req, _cartography_req, _prompt_tickets

    text = "离线恢复后才复现"
    investigation = _cartography_req(tmp_path, [])
    investigation.defect_batch.tickets[0].preAnalysisSupplement = text
    assert _prompt_tickets(cartography._build_prompt(investigation))[0]["preAnalysisSupplement"] == text
    analysis = _analyze_req(tmp_path, [])
    analysis.ticket.preAnalysisSupplement = text
    assert text in analyze._build_prompt(analysis)
    assert text in fix._ticket_goal(analysis.ticket)


@pytest.fixture
def pending(tmp_path, monkeypatch):
    nx = runpy.run_path(str(ROOT / "packaging/platform/graph.py"))
    work = ensure_git_repo(tmp_path / "repo")
    batch = defect_batch_from_hc1()
    batch.tickets = batch.tickets[:3]
    path = work / "defect-batch.json"
    path.write_text(batch.model_dump_json(), encoding="utf-8")
    params = dict(work_dir=str(work), defect_batch=str(path), supplement_before_analysis=True,
                  ticket_ids=[ticket.defectId for ticket in batch.tickets[:2]], apply_fix=False)
    monkeypatch.setattr("bugfix_platform.workflow.run_three_agent_workflow",
                        lambda **kw: pytest.fail("unexpected analysis"))

    def run(**overrides):
        return nx["run_workflow"]({"input": json.dumps({**params, **overrides})})

    result = run()
    assert result["ok"], result
    assert result["summary"].startswith("待补充批次 ")
    token = result["summary"].split()[1]
    book = next((work / ".bugfix-runs").glob("*/*补充表*.xlsx"))
    assert not (book.parent.parent / "LATEST").exists()
    assert not (book.parent / ".bugfix/batch-worktree.json").exists()
    path.unlink()
    return run, token, book, batch


@pytest.mark.parametrize("filled", [False, True])
def test_continue_uses_snapshot_and_runs_both_agents(pending, monkeypatch, filled):
    from bugfix_platform.workflow.run import run_three_agent_workflow
    from bugfix_platform.agents.cartographer import run_cartographer
    from bugfix_platform.agents.analyst import run_analyst

    run, token, path, batch = pending
    with pytest.raises(WorkbookError):
        read_feedback_workbook(path)
    book = load_workbook(path)
    sheet = book["反馈"]
    assert sheet.max_row == 3
    if filled:
        sheet["H2"] = "仅在断网后复现"
        sheet["I2"] = "screen.png"
        (path.parent / "screen.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(20))
        book.save(path)
    seen = []

    def capture(fn):
        def agent(**kwargs):
            assert kwargs["project_integrations"] is True
            seen.append(kwargs["defect_batch"])
            return fn(**kwargs)
        return agent

    def offline(**kwargs):
        assert kwargs["apply_fix"] is False
        return run_three_agent_workflow(**kwargs, agent2=capture(run_cartographer), agent3=capture(run_analyst),
                                        cartography_mode="heuristic", analyze_mode="heuristic")

    monkeypatch.setattr("bugfix_platform.workflow.run_three_agent_workflow", offline)
    result = run(supplement_id=token)
    assert result["ok"], result
    assert len(seen) == 2
    for effective in seen:
        assert effective.tickets[1:] == batch.tickets[1:]
        first = effective.tickets[0]
        assert first.preAnalysisSupplement == ("仅在断网后复现" if filled else None)
        assert first.observed == batch.tickets[0].observed
        if filled:
            assert Path(first.attachmentRefs[0]).is_file()
    report = json.loads((path.parent / "analysis-report.json").read_text(encoding="utf-8"))
    assert {t["defectId"] for t in report["tickets"]} == {t.defectId for t in batch.tickets[:2]}
    feedback = path.parent / "defect-feedback.xlsx"
    assert read_feedback_workbook(feedback).batch_id == token
    if filled:
        assert load_workbook(feedback)["反馈"]["G2"].value == "仅在断网后复现"
    nx = runpy.run_path(str(ROOT / "packaging/platform/graph.py"))
    resumed = nx["run_workflow"]({"input": json.dumps({
        "action": "resume", "work_dir": str(path.parents[2]), "feedback_file": str(feedback),
    })})
    assert resumed["ok"] and "没有新增有效反馈" in resumed["result"]
    assert not run(supplement_id=token)["ok"]
    assert len(seen) == 2


@pytest.mark.parametrize("bad", ["batch", "duplicate", "missing", "permission", "image"])
def test_supplement_rejects_invalid_input_before_analysis(pending, bad):
    run, token, path, batch = pending
    book = load_workbook(path)
    sheet = book["反馈"]
    if bad == "batch":
        book["_meta"]["B2"] = "other"
    elif bad == "duplicate":
        sheet["A3"] = sheet["J3"] = sheet["A2"].value
    elif bad == "missing":
        sheet.delete_rows(2)
    elif bad == "image":
        sheet["I2"] = "missing.png"
    book.save(path)
    result = run(supplement_id=token, apply_fix=bad == "permission")
    assert not result["ok"]
    assert not (path.parent / "supplement-started").exists()
    assert not (path.parent.parent / "LATEST").exists()
