"""批量反馈工作簿：导出全部票、文本编号、只导入「本次用户反馈」。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from bugfix_platform.agents.analyst.feedback_workbook import (
    FEEDBACK_HEADER,
    TEMPLATE_VERSION,
    VISIBLE_HEADERS,
    WorkbookError,
    export_feedback_workbook,
    is_feedback_workbook,
    read_feedback_workbook,
)
from tests.platform.test_resume_batch import _seed


def _write_identity(root: Path, work: Path, *, batch_id: str = "batch-aaa", round_no: int = 1) -> None:
    (root / "run-identity.json").write_text(
        json.dumps({
            "batchId": batch_id,
            "round": round_no,
            "workDir": str(work.resolve()),
        }),
        encoding="utf-8",
    )


def _fill(path: Path, rows: dict[str, str]) -> None:
    book = load_workbook(path)
    sheet = book["反馈"]
    headers = [cell.value for cell in sheet[1]]
    id_col = headers.index("缺陷编号") + 1
    fb_col = headers.index(FEEDBACK_HEADER) + 1
    for row in range(2, sheet.max_row + 1):
        defect_id = str(sheet.cell(row, id_col).value or "")
        if defect_id in rows:
            sheet.cell(row, fb_col).value = rows[defect_id]
    book.save(path)


def test_export_includes_every_ticket_and_keeps_leading_zeros(tmp_path):
    root = tmp_path / "run"
    work = tmp_path / "repo"
    _seed(root, work, ["01009", "D2"], filled=set())
    _write_identity(root, work)
    path = export_feedback_workbook(root)
    book = load_workbook(path)
    assert book.sheetnames[0] == "反馈"
    assert "_meta" in book.sheetnames
    sheet = book["反馈"]
    assert [cell.value for cell in sheet[1]][: len(VISIBLE_HEADERS)] == list(VISIBLE_HEADERS)
    ids = [sheet.cell(row, 1).value for row in range(2, sheet.max_row + 1)]
    assert ids == ["01009", "D2"]
    assert sheet.cell(2, 1).number_format == "@"
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == "A1:L3"
    meta = {book["_meta"].cell(row, 1).value: book["_meta"].cell(row, 2).value for row in range(1, 5)}
    assert meta["templateVersion"] == TEMPLATE_VERSION
    assert meta["batchId"] == "batch-aaa"
    assert sheet.cell(2, VISIBLE_HEADERS.index(FEEDBACK_HEADER) + 1).value in (None, "")


def test_read_uses_hidden_ids_after_sort_and_ignores_edited_display_fields(tmp_path):
    root = tmp_path / "run"
    work = tmp_path / "repo"
    _seed(root, work, ["01009", "D2"], filled=set())
    _write_identity(root, work)
    path = export_feedback_workbook(root)
    _fill(path, {"01009": "页面在设置里\n仍然复现", "D2": "补充截图路径"})
    book = load_workbook(path)
    sheet = book["反馈"]
    sheet.cell(2, 2).value = "用户改过的标题"
    # Swap the two data rows to simulate Excel sort; hidden columns travel with the row.
    values = [[sheet.cell(row, col).value for col in range(1, sheet.max_column + 1)] for row in (2, 3)]
    for col, value in enumerate(values[1], 1):
        sheet.cell(2, col).value = value
    for col, value in enumerate(values[0], 1):
        sheet.cell(3, col).value = value
    book.save(path)

    parsed = read_feedback_workbook(path)
    assert parsed.batch_id == "batch-aaa"
    assert parsed.template_version == TEMPLATE_VERSION
    by_id = {row.defect_id: row for row in parsed.rows}
    assert by_id["01009"].feedback == "页面在设置里\n仍然复现"
    assert by_id["D2"].feedback == "补充截图路径"
    assert parsed.errors == []


def test_formula_and_blank_feedback_are_not_executed_or_imported(tmp_path):
    root = tmp_path / "run"
    work = tmp_path / "repo"
    _seed(root, work, ["D1", "D2"], filled=set())
    _write_identity(root, work)
    path = export_feedback_workbook(root)
    book = load_workbook(path)
    sheet = book["反馈"]
    headers = [cell.value for cell in sheet[1]]
    fb_col = headers.index(FEEDBACK_HEADER) + 1
    sheet.cell(2, fb_col).value = "=1+1"
    sheet.cell(3, fb_col).value = "   "
    book.save(path)
    parsed = read_feedback_workbook(path)
    by_id = {row.defect_id: row.feedback for row in parsed.rows}
    assert by_id["D1"] == "=1+1"
    assert by_id["D2"] == ""


def test_visible_id_mismatch_and_duplicate_ids_are_row_errors(tmp_path):
    root = tmp_path / "run"
    work = tmp_path / "repo"
    _seed(root, work, ["D1", "D2"], filled=set())
    _write_identity(root, work)
    path = export_feedback_workbook(root)
    book = load_workbook(path)
    sheet = book["反馈"]
    sheet.cell(2, 1).value = "CHANGED"
    sheet.cell(3, 1).value = "D1"
    hidden = [cell.value for cell in sheet[1]].index("defectId") + 1
    sheet.cell(3, hidden).value = "D1"
    book.save(path)
    parsed = read_feedback_workbook(path)
    reasons = {item.defect_id: item.reason for item in parsed.errors}
    assert not parsed.rows
    assert "D1" in reasons or "CHANGED" in reasons
    assert any("编号" in item.reason for item in parsed.errors)


def test_missing_header_or_unsupported_version_is_sheet_error(tmp_path):
    root = tmp_path / "run"
    work = tmp_path / "repo"
    _seed(root, work, ["D1"], filled=set())
    _write_identity(root, work)
    path = export_feedback_workbook(root)
    book = load_workbook(path)
    book["反馈"].cell(1, 1).value = "编号"
    book.save(path)
    with pytest.raises(WorkbookError, match="表头"):
        read_feedback_workbook(path)

    path = export_feedback_workbook(root)
    book = load_workbook(path)
    book["_meta"]["B1"] = "templateVersion"
    book["_meta"]["B2"] = "999"
    # rewrite meta properly
    book["_meta"].cell(1, 1).value = "templateVersion"
    book["_meta"].cell(1, 2).value = "999"
    book.save(path)
    with pytest.raises(WorkbookError, match="模板版本"):
        read_feedback_workbook(path)


def test_is_feedback_workbook_detects_xlsx_only(tmp_path):
    xlsx = tmp_path / "feedback.xlsx"
    xlsx.write_bytes(b"PK")
    assert is_feedback_workbook(xlsx)
    assert not is_feedback_workbook(tmp_path / "feedback.json")
    assert not is_feedback_workbook(tmp_path / "form.md")
