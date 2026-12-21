"""首轮分析前的人工补充。只有原始运行参数可以决定选票和改码权限。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4

from bugfix_contracts.defect_batch import BatchTicket, DefectBatch, load_defect_batch
from bugfix_platform.agents.analyst.attempt_store import store_lock
from bugfix_platform.agents.analyst.feedback_images import feedback_images
from bugfix_platform.agents.analyst.feedback_workbook import (
    IDENTITY_FILE, export_feedback_workbook, load_run_identity, read_feedback_workbook,
)
from bugfix_platform.workflow.gates import ticket_selection
from bugfix_platform.workflow.resume import _require_file_id


def _fingerprint(params: dict) -> str:
    original = {k: v for k, v in params.items() if k != "supplement_id"}
    return hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()


def _selected(batch: DefectBatch, params: dict) -> list[BatchTicket]:
    wanted = set(ticket_selection(params.get("ticket_ids"), batch=batch) or [])
    tickets = [t for t in batch.tickets if not wanted or t.defectId in wanted]
    if not tickets or len({t.defectId for t in tickets}) != len(tickets):
        raise ValueError("待补充批次为空或含重复缺陷编号")
    for ticket in tickets:
        _require_file_id(ticket.defectId)
    return tickets


def _directory(work: Path, params: dict, token: str) -> Path:
    if params.get("artifact_dir"):
        return Path(params["artifact_dir"]).resolve()
    runs = work / ".bugfix-runs"
    root = runs / token
    if runs.resolve().parent != work or root.resolve().parent != runs.resolve():
        raise ValueError("补充批次目录不属于当前工作目录")
    return root


def prepare_supplement(work: Path, params: dict) -> tuple[str, Path]:
    batch = load_defect_batch(params["defect_batch"])
    tickets = _selected(batch, params)
    token = uuid4().hex
    root = _directory(work, params, token)
    root.mkdir(parents=True, exist_ok=True)
    with store_lock(root):
        if any(p.name != ".write.lock" for p in root.iterdir()):
            raise ValueError("请为补充批次指定空的产物目录")
        snapshot = batch.model_dump_json().encode()
        identity = {"batchId": token, "workDir": str(work), "round": 1,
                    "optionsDigest": _fingerprint(params), "snapshotDigest": hashlib.sha256(snapshot).hexdigest()}
        (root / IDENTITY_FILE).write_text(json.dumps(identity), encoding="utf-8")
        (root / "initial-defect-batch.json").write_bytes(snapshot)
        book = export_feedback_workbook(root, root / f"缺陷补充表-{token}.xlsx", supplement=tickets)
    return token, book


def consume_supplement(work: Path, params: dict) -> tuple[Path, DefectBatch]:
    token = params["supplement_id"]
    root = _directory(work, params, token)
    if not root.is_dir():
        raise ValueError("找不到待补充批次，请确认使用原工作目录")
    with store_lock(root):
        identity = load_run_identity(root)
        if identity.get("batchId") != token or identity.get("workDir") != str(work):
            raise ValueError("补充表与原批次或工作目录不一致")
        if _fingerprint(params) != identity.get("optionsDigest"):
            raise ValueError("请沿用生成补充表时的首跑参数和授权")
        marker = root / "supplement-started"
        if marker.exists():
            raise ValueError("该补充批次已启动，不能重复继续，请查看原批次结果")
        snapshot = (root / "initial-defect-batch.json").read_bytes()
        if hashlib.sha256(snapshot).hexdigest() != identity.get("snapshotDigest"):
            raise ValueError("原始缺陷快照已变更")
        batch = DefectBatch.model_validate_json(snapshot)
        tickets = {t.defectId: t for t in _selected(batch, params)}
        path = root / f"缺陷补充表-{token}.xlsx"
        parsed = read_feedback_workbook(path, supplement=True)
        if parsed.batch_id != token:
            raise ValueError("补充表批次不匹配")
        if parsed.errors:
            raise ValueError("、".join(f"{e.defect_id}：{e.reason}" for e in parsed.errors))
        if {row.defect_id for row in parsed.rows} != tickets.keys():
            raise ValueError("补充表缺陷编号与原批次不一致，请勿增删行")
        for row in parsed.rows:
            ticket = tickets[row.defect_id]
            if row.feedback:
                ticket.preAnalysisSupplement = row.feedback
            if row.embedded or row.image_refs:
                try:
                    images = feedback_images(root, path, work, row.defect_id, row.embedded, row.image_refs)
                except ValueError as err:
                    raise ValueError(f"{row.defect_id}：{err}") from err
                ticket.attachmentRefs = list(dict.fromkeys([*images, *(ticket.attachmentRefs or [])]))
        # Claim only after validating the entire workbook. Concurrent clicks cannot start a second run.
        marker.touch(exist_ok=False)
    return root, batch
