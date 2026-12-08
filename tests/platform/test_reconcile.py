"""F·29：续跑对账——只读地看清 attempt / latest / 快照 / 用量，再决定是否继续。"""

from __future__ import annotations

import json
from pathlib import Path


def _ticket_dir(root: Path, defect_id: str = "D1") -> Path:
    folder = root / "defects" / defect_id
    (folder / "attempts").mkdir(parents=True, exist_ok=True)
    return folder


def _attempt(folder: Path, attempt_id: str, *, checks=(), budget=None, digest="w1") -> None:
    path = folder / "attempts" / attempt_id
    path.mkdir(parents=True, exist_ok=True)
    report = {"defectId": folder.name, "attemptId": attempt_id}
    if checks:
        report["checks"] = list(checks)
    if budget:
        report["sdkTurnBudget"] = budget
    path.joinpath("analysis.json").write_text(
        json.dumps({"ticketReport": report, "workspace": {"contentDigest": digest}}),
        encoding="utf-8",
    )


def _latest(folder: Path, attempt_id: str) -> None:
    (folder / "latest.json").write_text(json.dumps({"attemptId": attempt_id}), encoding="utf-8")


def test_clean_state_reports_nothing(tmp_path):
    from bugfix_platform.workflow.reconcile import reconcile

    folder = _ticket_dir(tmp_path)
    _attempt(folder, "a1")
    _latest(folder, "a1")
    result = reconcile(tmp_path)
    assert result.ok and result.findings == []


def test_latest_pointing_nowhere_blocks(tmp_path):
    from bugfix_platform.workflow.reconcile import reconcile

    folder = _ticket_dir(tmp_path)
    _attempt(folder, "a1")
    _latest(folder, "a2")
    result = reconcile(tmp_path)
    assert not result.ok
    assert [f.kind for f in result.blocking] == ["latest-points-nowhere"]


def test_attempt_claiming_analysis_without_snapshot_blocks(tmp_path):
    """"已执行但状态不明"必须停下来问人，不能靠重试蒙。"""
    from bugfix_platform.workflow.reconcile import reconcile

    folder = _ticket_dir(tmp_path)
    attempt = folder / "attempts" / "a1"
    attempt.mkdir(parents=True)
    attempt.joinpath("attempt.json").write_text(
        json.dumps({"attemptId": "a1", "resolution": "analysis_only",
                    "analysisRef": {"attemptId": "a1"}}), encoding="utf-8")
    _latest(folder, "a1")
    result = reconcile(tmp_path)
    assert not result.ok
    assert any(f.kind == "attempt-without-snapshot" for f in result.blocking)


def test_decision_only_attempt_without_snapshot_is_fine(tmp_path):
    """只写了决策、没做过分析的 attempt 本来就没有快照，不该阻断续跑。"""
    from bugfix_platform.workflow.reconcile import reconcile

    folder = _ticket_dir(tmp_path)
    attempt = folder / "attempts" / "a1"
    attempt.mkdir(parents=True)
    attempt.joinpath("attempt.json").write_text(
        json.dumps({"attemptId": "a1", "execution": "completed",
                    "resolution": "needs_information"}), encoding="utf-8")
    _latest(folder, "a1")
    result = reconcile(tmp_path)
    assert result.ok
    assert any(f.kind == "attempt-without-snapshot" for f in result.findings)


def test_missing_latest_is_advisory_not_blocking(tmp_path):
    from bugfix_platform.workflow.reconcile import reconcile

    folder = _ticket_dir(tmp_path)
    _attempt(folder, "a1")
    result = reconcile(tmp_path)
    assert result.ok, "只缺 latest 指针不该阻止续跑"
    assert any(f.kind == "attempts-without-latest" for f in result.findings)


def test_duplicate_receipt_and_budget_without_calls_are_flagged(tmp_path):
    from bugfix_platform.workflow.reconcile import reconcile

    folder = _ticket_dir(tmp_path)
    _attempt(folder, "a1", checks=[
        {"command": ["pytest"], "result": "failed"},
        {"command": ["pytest"], "result": "failed"},
    ], budget={"used": 3, "calls": []})
    _latest(folder, "a1")
    result = reconcile(tmp_path)
    kinds = {f.kind for f in result.findings}
    assert "duplicate-receipt" in kinds
    assert "budget-without-calls" in kinds


def test_workspace_drift_is_reported_but_not_blocking(tmp_path):
    from bugfix_platform.workflow.reconcile import reconcile

    folder = _ticket_dir(tmp_path)
    _attempt(folder, "a1", digest="old")
    _latest(folder, "a1")
    work = tmp_path / "repo"
    work.mkdir()
    (work / "a.ts").write_text("x\n", encoding="utf-8")
    result = reconcile(tmp_path, workspace=work)
    assert result.ok, "工作区被用户改过只是提醒"
    assert any(f.kind == "workspace-drifted" for f in result.findings)


def test_reconcile_only_touches_requested_tickets(tmp_path):
    from bugfix_platform.workflow.reconcile import reconcile

    for defect_id in ("D1", "D2"):
        folder = _ticket_dir(tmp_path, defect_id)
        _attempt(folder, "a1")
        _latest(folder, "missing")
    result = reconcile(tmp_path, ["D1"])
    assert {f.defect_id for f in result.findings} == {"D1"}
