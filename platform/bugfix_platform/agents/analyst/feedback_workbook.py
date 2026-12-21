"""批量反馈工作簿：一份 Excel 覆盖整批票，用户只填「本次用户反馈」。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from zipfile import ZipFile
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill, Protection
from openpyxl.utils import get_column_letter
from openpyxl.workbook.workbook import Workbook as WorkbookType
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from bugfix_contracts.defect_batch import BatchTicket, load_defect_batch
from bugfix_platform.agents.analyst.analysis_store import load_analysis_snapshot
from bugfix_platform.agents.analyst.report import _status
from bugfix_platform.agents.analyst.report_store import load_analysis_report
from bugfix_platform.agents.analyst.sessions import load_latest_attempt

TEMPLATE_VERSION = "2"
SUPPLEMENT_VERSION = "pre-analysis-1"
SUPPLEMENT_HEADER = "分析前补充信息（可选）"
IMAGE_HEADER = "补充图片（可选）"
DATA_SHEET = "反馈"
META_SHEET = "_meta"
FEEDBACK_HEADER = "本次用户反馈"
VISIBLE_HEADERS = (
    "缺陷编号",
    "缺陷标题",
    "原始缺陷描述",
    "当前处理结果",
    "AI 分析及处理说明",
    "需要补充的信息",
    "上次用户反馈",
    FEEDBACK_HEADER,
    IMAGE_HEADER,
)
HIDDEN_HEADERS = ("defectId", "attemptId", "digest")
IDENTITY_FILE = "run-identity.json"
STATE_FILE = "workbook-state.json"
USER_REPORT_STEM = "缺陷修复报告"
USER_WORKBOOK_STEM = "缺陷反馈表"
_YELLOW = PatternFill("solid", fgColor="FFF2CC")
_HEADER_FILL = PatternFill("solid", fgColor="D9E2F3")
_WRAP = Alignment(wrap_text=True, vertical="top")
_MISSING = "（原始批次未提供）"


class WorkbookError(ValueError):
    """整表无法导入。"""


@dataclass
class WorkbookRow:
    defect_id: str
    attempt_id: str
    digest: str
    feedback: str
    visible_id: str
    embedded: list[str] = field(default_factory=list)
    image_refs: list[str] = field(default_factory=list)


@dataclass
class WorkbookRowError:
    defect_id: str
    reason: str


@dataclass
class ParsedWorkbook:
    template_version: str
    batch_id: str
    rows: list[WorkbookRow] = field(default_factory=list)
    errors: list[WorkbookRowError] = field(default_factory=list)


def is_feedback_workbook(path: Path | str | None) -> bool:
    if path is None:
        return False
    return Path(path).suffix.lower() in {".xlsx", ".xlsm"}


def user_report_name(batch_id: str, round_no: int) -> str:
    return f"{USER_REPORT_STEM}-{_safe(batch_id)}-r{round_no}.md"


def user_workbook_name(batch_id: str, round_no: int) -> str:
    return f"{USER_WORKBOOK_STEM}-{_safe(batch_id)}-r{round_no}.xlsx"


def load_run_identity(root: Path) -> dict[str, Any]:
    path = Path(root) / IDENTITY_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def ensure_run_identity(root: Path, *, work_dir: str | None = None) -> dict[str, Any]:
    root = Path(root)
    data = load_run_identity(root)
    changed = False
    if not str(data.get("batchId") or "").strip():
        data["batchId"] = root.name
        changed = True
    if not isinstance(data.get("round"), int) or data["round"] < 1:
        data["round"] = 1
        changed = True
    if work_dir and not data.get("workDir"):
        data["workDir"] = str(Path(work_dir).resolve())
        changed = True
    if changed or not (root / IDENTITY_FILE).is_file():
        root.mkdir(parents=True, exist_ok=True)
        _write_json(root / IDENTITY_FILE, data)
    return data


def bump_run_round(root: Path) -> dict[str, Any]:
    data = ensure_run_identity(root)
    data["round"] = int(data.get("round") or 1) + 1
    _write_json(Path(root) / IDENTITY_FILE, data)
    return data


def load_workbook_state(root: Path) -> dict[str, Any]:
    path = Path(root) / STATE_FILE
    if not path.is_file():
        return {"consumed": [], "pendingRetry": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise WorkbookError("反馈处理记录无法读取，请恢复原记录后重试") from err
    if not isinstance(data, dict) or any(
        not isinstance(data.get(key), list) or not all(isinstance(item, dict) for item in data[key])
        for key in ("consumed", "pendingRetry")
    ):
        raise WorkbookError("反馈处理记录不完整，请恢复原记录后重试")
    return data


def save_workbook_state(root: Path, state: dict[str, Any]) -> None:
    _write_json(Path(root) / STATE_FILE, state)


def export_feedback_workbook(root: Path | str, dest: Path | str | None = None, *,
                             preserve: Path | None = None, supplement: list[BatchTicket] | None = None) -> Path:
    root = Path(root)
    identity = ensure_run_identity(root)
    batch_id = str(identity["batchId"])
    round_no = int(identity.get("round") or 1)
    target = Path(dest) if dest else root / user_workbook_name(batch_id, round_no)
    book = Workbook()
    sheet = book.active
    sheet.title = DATA_SHEET
    headers = list(VISIBLE_HEADERS) + list(HIDDEN_HEADERS)
    if supplement is not None:
        headers[7] = SUPPLEMENT_HEADER
    for col, name in enumerate(headers, 1):
        cell = sheet.cell(1, col, name)
        cell.font = Font(bold=True)
        cell.fill = _HEADER_FILL
        cell.alignment = _WRAP
        if name in (FEEDBACK_HEADER, SUPPLEMENT_HEADER, IMAGE_HEADER):
            cell.fill = _YELLOW
    from openpyxl.comments import Comment
    sheet.cell(1, len(VISIBLE_HEADERS)).comment = Comment(
        "粘贴浮动截图，左上角放在本票的图片格内。也可填写本地路径或公开图片直链，每行一个。"
        "每票最多 3 张，图片可单独提交。", "Bugfix"
    )
    if supplement is None:
        rows = _collect_rows(root)
    else:
        rows = [dict(defectId=t.defectId, title=t.title,
                     description=(t.sourceDocument.description if t.sourceDocument else "") or _original_description(t),
                     result="", analysis="", needInfo="", previousFeedback="", currentFeedback="",
                     images="", attemptId="", digest="") for t in supplement]
        for col in "DEFG":
            sheet.column_dimensions[col].hidden = True
        sheet["H1"].comment = Comment("可补充业务背景、复现步骤、实际现象和预期。空白票仍会分析。", "Bugfix")
    for index, item in enumerate(rows, 2):
        values = [
            item["defectId"], item["title"], item["description"], item["result"],
            item["analysis"], item["needInfo"], item["previousFeedback"], item["currentFeedback"],
            item["images"], item["defectId"], item["attemptId"], item["digest"],
        ]
        for col, value in enumerate(values, 1):
            _write_text(sheet.cell(index, col), value)
            sheet.cell(index, col).alignment = _WRAP
            if headers[col - 1] in (FEEDBACK_HEADER, SUPPLEMENT_HEADER, IMAGE_HEADER):
                sheet.cell(index, col).fill = _YELLOW
                sheet.cell(index, col).protection = Protection(locked=False)
    last_col = get_column_letter(len(headers))
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{last_col}{max(1, len(rows) + 1)}"
    widths = (16, 24, 40, 18, 40, 28, 28, 32, 38, 12, 16, 20)
    for col, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    for col in range(len(VISIBLE_HEADERS) + 1, len(headers) + 1):
        sheet.column_dimensions[get_column_letter(col)].hidden = True
    sheet.protection.sheet = False

    meta = book.create_sheet(META_SHEET)
    meta["A1"] = "templateVersion"
    _write_text(meta["B1"], SUPPLEMENT_VERSION if supplement is not None else TEMPLATE_VERSION)
    meta["A2"] = "batchId"
    _write_text(meta["B2"], batch_id)
    meta["A3"] = "round"
    _write_text(meta["B3"], str(round_no))
    meta.sheet_state = "hidden"

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    book.save(tmp)
    tmp.replace(target)
    canonical = root / "defect-feedback.xlsx"
    if supplement is None and target.resolve() != canonical.resolve() and not (preserve and canonical.resolve() == preserve.resolve()):
        canonical.write_bytes(target.read_bytes())
    return target


def read_feedback_workbook(path: Path | str, *, supplement: bool = False) -> ParsedWorkbook:
    path = Path(path)
    try:
        book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            with ZipFile(path) as archive:
                return _parse_workbook(book, archive, supplement=supplement)
        finally:
            book.close()
    except WorkbookError:
        raise
    except Exception as err:  # noqa: BLE001
        raise WorkbookError(f"无法读取反馈工作簿：{err}") from err


def _parse_workbook(book: WorkbookType, archive: ZipFile, *, supplement: bool = False) -> ParsedWorkbook:
    from .feedback_images import sheet_images

    if DATA_SHEET not in book.sheetnames or META_SHEET not in book.sheetnames:
        raise WorkbookError("反馈工作簿缺少「反馈」或隐藏关联表，请使用本轮下载的缺陷反馈表")
    version, batch_id = _read_meta(book)
    if supplement != (version == SUPPLEMENT_VERSION):
        raise WorkbookError("分析前补充表与分析后反馈表不能混用，请使用对应阶段的表格")
    if version not in ("1", TEMPLATE_VERSION, SUPPLEMENT_VERSION):
        raise WorkbookError(f"不支持的模板版本：{version}。请下载最新缺陷反馈表后重新填写")
    if not batch_id:
        raise WorkbookError("反馈工作簿缺少批次标识，请使用本轮下载的缺陷反馈表")
    sheet = book[DATA_SHEET]
    headers = [_cell_text(cell) for cell in sheet[1]]
    visible_headers = VISIBLE_HEADERS[:-1] if version == "1" else VISIBLE_HEADERS
    if supplement:
        visible_headers = (*VISIBLE_HEADERS[:7], SUPPLEMENT_HEADER, IMAGE_HEADER)
    required = (*visible_headers, *HIDDEN_HEADERS)
    missing = [name for name in required if name not in headers]
    if missing:
        raise WorkbookError(f"反馈工作簿表头缺失：{', '.join(missing)}")
    if any(headers.count(name) != 1 for name in required):
        raise WorkbookError("反馈工作簿表头重复，请使用原始模板")
    index = {name: headers.index(name) + 1 for name in headers if name}
    parsed = ParsedWorkbook(template_version=version, batch_id=batch_id)
    seen: dict[str, int] = {}
    column = index.get(IMAGE_HEADER, len(VISIBLE_HEADERS))
    pictures, links, errors = sheet_images(archive, sheet._worksheet_path, column, sheet.max_row)
    for row_no, cells in enumerate(sheet.iter_rows(min_row=2), 2):
        visible = _cell_text(cells[index["缺陷编号"] - 1])
        defect_id = _cell_text(cells[index["defectId"] - 1])
        attempt_id = _cell_text(cells[index["attemptId"] - 1])
        digest = _cell_text(cells[index["digest"] - 1])
        feedback = _cell_text(cells[index[SUPPLEMENT_HEADER if supplement else FEEDBACK_HEADER] - 1]).strip()
        image_text = _cell_text(cells[column - 1]).strip() if IMAGE_HEADER in index else ""
        link = links.get(f"{get_column_letter(column)}{row_no}")
        if link and image_text and "\n" not in image_text and not image_text.lower().startswith(("http://", "https://")):
            image_text = link
        embedded = pictures.get(row_no, [])
        if not any((visible, defect_id, feedback, image_text, embedded)):
            continue
        label = defect_id or visible or f"第{row_no}行"
        if not defect_id:
            parsed.errors.append(WorkbookRowError(label, "缺少内部缺陷编号，无法关联原票"))
            continue
        if defect_id in seen:
            parsed.errors.append(WorkbookRowError(defect_id, "工作簿中出现重复缺陷编号，无法判断对应哪一行"))
            parsed.rows = [row for row in parsed.rows if row.defect_id != defect_id]
            continue
        seen[defect_id] = row_no
        if visible != defect_id:
            parsed.errors.append(WorkbookRowError(defect_id, "可见缺陷编号与内部编号不一致，请恢复原编号或改填最新表"))
            continue
        if row_no in errors:
            parsed.errors.append(WorkbookRowError(defect_id, errors.pop(row_no)))
            continue
        if image_text.startswith(("=", "#")):
            parsed.errors.append(WorkbookRowError(defect_id, "请改用浮动截图、本地路径或图片直链"))
            continue
        parsed.rows.append(WorkbookRow(
            defect_id=defect_id, attempt_id=attempt_id, digest=digest,
            feedback=feedback, visible_id=visible, embedded=embedded,
            image_refs=[v.strip().strip('"') for v in image_text.splitlines() if v.strip()],
        ))
    parsed.errors.extend(WorkbookRowError(f"第{n}行", reason) for n, reason in errors.items())
    return parsed


def _read_meta(book: WorkbookType) -> tuple[str, str]:
    meta = book[META_SHEET]
    values: dict[str, str] = {}
    for row in meta.iter_rows(min_row=1, max_col=2, values_only=False):
        key = _cell_text(row[0])
        if key:
            values[key] = _cell_text(row[1]) if len(row) > 1 else ""
    return values.get("templateVersion", ""), values.get("batchId", "")


def _collect_rows(root: Path) -> list[dict[str, str]]:
    batch_path = root / "defect-batch.json"
    report = load_analysis_report(root)
    tickets = {item.defectId: item.model_dump() for item in (report.tickets if report else [])}
    if batch_path.is_file():
        sources = list(load_defect_batch(batch_path).tickets)
    elif report is not None:
        sources = report.tickets
    else:
        raise WorkbookError(f"产物目录缺少 defect-batch.json：{root}")
    state = load_workbook_state(root)
    previous = {
        str(item.get("defectId")): str(item.get("text") or "") + (
            f" [补充图片 {len(item['images'])} 张]" if item.get("images") else ""
        )
        for item in state.get("consumed") or []
        if isinstance(item, dict) and item.get("defectId")
    }
    pending = {
        str(item.get("defectId")): item
        for item in state.get("pendingRetry") or []
        if isinstance(item, dict) and item.get("defectId")
    }
    rows = []
    for ticket in sources:
        defect_id = ticket.defectId
        slice_ = getattr(ticket, "ticket", ticket)
        current = tickets.get(defect_id) or {}
        attempt_id, digest, snapshot_note = _binding(root, defect_id, current)
        retry = pending.get(defect_id, {})
        if (retry.get("attemptId"), retry.get("digest")) != (attempt_id, digest):
            retry = {}
        rows.append({
            "defectId": defect_id,
            "title": getattr(slice_, "title", None) or getattr(ticket, "title", None) or _MISSING,
            "description": _original_description(slice_),
            "result": "续跑失败，待重试" if retry else _result_text(current, snapshot_note),
            "analysis": retry.get("reason") or _analysis_text(current, snapshot_note),
            "needInfo": _need_info(current),
            "previousFeedback": previous.get(defect_id, getattr(ticket, "preAnalysisSupplement", None) or ""),
            "currentFeedback": retry.get("text", ""),
            "images": "\n".join(retry.get("images", [])),
            "attemptId": attempt_id,
            "digest": digest,
        })
    return rows


def _binding(root: Path, defect_id: str, current: dict[str, Any]) -> tuple[str, str, str]:
    latest = load_latest_attempt(root, defect_id)
    attempt_id = (latest.attemptId if latest else "") or str(current.get("attemptId") or "")
    digest = ""
    note = ""
    if attempt_id:
        try:
            snapshot = load_analysis_snapshot(root, defect_id, attempt_id)
            digest = snapshot.digest
        except (OSError, ValueError, TypeError):
            note = "本票缺少可关联的分析快照，无法按历史版本核对反馈"
    elif current:
        note = "本票缺少可关联的分析快照，无法按历史版本核对反馈"
    return attempt_id, digest, note


def _original_description(ticket: Any) -> str:
    parts = []
    for label, value in (("现象", ticket.observed), ("预期", ticket.expected), ("步骤", ticket.steps)):
        text = str(value or "").strip()
        if text:
            parts.append(f"{label}：{text}")
    return "\n".join(parts) if parts else _MISSING


def _result_text(current: dict[str, Any], snapshot_note: str) -> str:
    if not current:
        return snapshot_note or "尚无本轮分析结果"
    return _status(current)[1]


def _analysis_text(current: dict[str, Any], snapshot_note: str) -> str:
    if not current:
        return snapshot_note or "尚无分析说明"
    chunks = []
    cause = (current.get("rootCause") or {}).get("summary")
    blockers = (current.get("blockers") or {}).get("detail")
    proposed = (current.get("proposedFix") or {}).get("summary")
    error = current.get("deliveryError")
    for value in (cause, blockers, proposed, error, snapshot_note):
        text = str(value or "").strip()
        if text and text not in chunks:
            chunks.append(text)
    files = (current.get("proposedFix") or {}).get("targetFiles") or []
    if files:
        chunks.append("涉及文件：" + "、".join(str(item) for item in files))
    if current.get("repairShas"):
        chunks.append("已记录隔离分支提交")
    return "\n".join(chunks) or "已记录当前处理结果"


def _need_info(current: dict[str, Any]) -> str:
    if not current:
        return ""
    blockers = current.get("blockers") or {}
    kind = blockers.get("kind") or current.get("outcome")
    missing = [str(item).strip() for item in blockers.get("missingInfo") or [] if str(item).strip()]
    questions = [
        str(item.get("requestedEvidence") or item.get("reason") or "").strip()
        for item in (current.get("rootCause") or {}).get("questions") or []
        if isinstance(item, dict) and item.get("status", "open") == "open"
    ]
    detail = str(blockers.get("detail") or "").strip()
    if kind == "needs_test_env":
        env = detail or "当前环境无法继续，请查看报告中的受阻原因"
        return f"环境故障：{env}"
    parts = [item for item in [*missing, *questions] if item]
    if current.get("outcome") in {"needs_ticket_info", "needs_design_input"} and detail and detail not in parts:
        parts.append(detail)
    return "\n".join(dict.fromkeys(parts))


def _write_text(cell: Any, value: Any) -> None:
    text = "" if value is None else str(value)
    cell.value = ILLEGAL_CHARACTERS_RE.sub("", text)
    cell.data_type = "s"
    cell.number_format = "@"


def _cell_text(cell: Any) -> str:
    value = cell.value
    if value is None:
        return ""
    if getattr(cell, "data_type", "") == "f":
        formula = str(value)
        return formula if formula.startswith("=") else f"={formula}"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _safe(value: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in value).strip("-")
    return cleaned or "batch"
