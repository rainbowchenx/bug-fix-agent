"""旧产物穿过当前读取器：摘要、报告重建与提交预检必须原样成立。

计划任务 05 的验收要求「用旧 JSON 经实际读取器重算 snapshot_digest，走报告重建和
commit 预检。新增空字段不得改变历史摘要或旧报告相等性」。
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest

from bugfix_contracts.analysis_report import AnalysisSnapshot, TicketReport
from bugfix_contracts.repair import REPAIR_SCHEMA_VERSION, AttemptRecord, WorkspaceSnapshot
from bugfix_platform.agents.analyst.analysis_store import (
    build_snapshot_from_entry,
    load_analysis_snapshot,
    save_analysis_snapshot,
    snapshot_digest,
)
from bugfix_platform.agents.analyst.report_store import (
    load_or_rebuild_analysis_report,
    rebuild_analysis_report_from_snapshots,
)

# 33201ce 引入的字段。旧写入器的产物里没有它们。
ADAPTIVE_TICKET_REPORT_FIELDS = ("routeDecision",)
ADAPTIVE_TICKET_INPUT_FIELDS = ("acceptanceCriteria", "searchHints", "hintReasons")


def _legacy_entry(defect_id: str = "D1") -> dict:
    """一份不含任何 adaptive 新字段的旧 TicketReport。"""
    return {
        "defectId": defect_id,
        "attemptId": "a1",
        "outcome": "plan_only",
        "proposedFix": {"summary": "change arg order", "steps": [], "targetFiles": ["src/add.py"]},
        "rootCause": {
            "summary": "add(a,b) swapped",
            "ruledOut": ["ui"],
            "openQuestions": [],
            "claims": [{
                "claimId": "c1", "statement": "add swapped", "role": "conclusion",
                "status": "unverified", "evidenceRefs": [], "assumptions": [],
            }],
            "questions": [],
        },
        "localization": {"candidates": [{"path": "src/add.py", "why": "add", "snippet": "return a-b"}]},
        "confidence": "medium",
        "verifyStatus": "skipped",
    }


def _strip_adaptive_fields(report: dict) -> dict:
    """把当前序列化结果还原成旧写入器的形态：只删 adaptive 新字段。"""
    report = {k: v for k, v in report.items() if k not in ADAPTIVE_TICKET_REPORT_FIELDS}
    ticket = report.get("ticket")
    if isinstance(ticket, dict):
        report["ticket"] = {k: v for k, v in ticket.items() if k not in ADAPTIVE_TICKET_INPUT_FIELDS}
    return report


def _legacy_digest(payload: dict) -> str:
    """按基线 01df696 的规范化规则独立算摘要，不调用当前实现。

    与 ``analysis_store.snapshot_digest`` 相互独立：当前实现若改变了旧载荷的
    摘要行为，这里的断言会失败。
    """
    body = {k: v for k, v in payload.items() if k != "digest"}
    ticket = body["ticketReport"]
    baseline_optional = {
        "baselineShas", "repairShas", "diagnosticPatch", "deliveryError", "repairUsage",
        "fastPath", "escalation", "followupRequest",
        "routeDecision", "sdkTurnBudget", "decisionLedger",
    }
    ticket = {k: v for k, v in ticket.items() if k not in baseline_optional or v is not None}
    if isinstance(usage := ticket.get("analysisUsage"), dict):
        added_counts = {
            "duplicateSearchesBlocked", "upstreamReadsBlocked",
            "upstreamSearchesReused", "upstreamReferencesUsed",
        }
        ticket["analysisUsage"] = {k: v for k, v in usage.items() if k not in added_counts or v}
    if isinstance(loc := ticket.get("localization"), dict) and isinstance(loc.get("candidates"), list):
        ticket["localization"] = {**loc, "candidates": [
            {k: v for k, v in c.items() if k != "evidenceId" or v is not None}
            for c in loc["candidates"]
        ]}
    body["ticketReport"] = ticket
    return sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _legacy_snapshot_payload(entry: dict, *, workspace: dict | None = None) -> dict:
    """造一份旧写入器形态的快照载荷：其余字段齐全，只缺 adaptive 新字段。"""
    payload = {
        "ticketReport": _strip_adaptive_fields(TicketReport.model_validate(entry).model_dump()),
        "effectiveRevision": None,
        "workspaceSnapshot": workspace,
        "questionResolutions": [],
        "questionLedger": [],
        "parentAttemptId": None,
        "baseRevisionId": None,
    }
    payload["digest"] = _legacy_digest(payload)
    return payload


def _write_legacy_root(root: Path, entry: dict, attempt_id: str = "a1") -> str:
    """落一份旧写入器形态的产物树：analysis.json + attempt.json + latest.json。"""
    attempt_dir = root / "defects" / entry["defectId"] / "attempts" / attempt_id
    attempt_dir.mkdir(parents=True, exist_ok=True)
    payload = _legacy_snapshot_payload({**entry, "attemptId": attempt_id})
    (attempt_dir / "analysis.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    attempt = AttemptRecord(
        schemaVersion=REPAIR_SCHEMA_VERSION, attemptId=attempt_id,
        defectId=entry["defectId"], execution="completed", resolution="analysis_only",
        analysisDigest=payload["digest"],
    )
    (attempt_dir / "attempt.json").write_text(
        json.dumps(attempt.model_dump(), ensure_ascii=False), encoding="utf-8"
    )
    latest_dir = root / "defects" / entry["defectId"]
    (latest_dir / "latest.json").write_text(
        json.dumps({"attemptId": attempt_id, "path": str(attempt_dir / "attempt.json")}),
        encoding="utf-8",
    )
    return payload["digest"]


def test_legacy_snapshot_digest_is_reproducible_after_reading(tmp_path: Path):
    """旧快照读进来再算摘要必须等于落盘摘要——新增空字段不得改变历史摘要。"""
    digest = _write_legacy_root(tmp_path, _legacy_entry())
    loaded = load_analysis_snapshot(tmp_path, "D1", "a1")
    assert snapshot_digest(loaded.model_dump()) == digest
    assert loaded.digest == digest


def test_legacy_snapshot_omits_new_optional_fields_on_reload(tmp_path: Path):
    """读回后序列化不得凭空长出 routeDecision / 验收目标等字段。"""
    _write_legacy_root(tmp_path, _legacy_entry())
    loaded = load_analysis_snapshot(tmp_path, "D1", "a1")
    dumped = loaded.ticketReport.model_dump()
    assert "routeDecision" not in dumped
    for field in ("acceptanceCriteria", "searchHints", "hintReasons"):
        assert field not in dumped["ticket"]


def test_report_rebuild_from_legacy_snapshots_matches_stored_report(tmp_path: Path):
    """报告重建后逐票相等——commit 预检靠这个相等性判断报告是否过期。"""
    entry = _legacy_entry()
    _write_legacy_root(tmp_path, entry)
    stored = load_analysis_snapshot(tmp_path, "D1", "a1").ticketReport

    rebuilt = rebuild_analysis_report_from_snapshots(
        tmp_path, product_line="hc", work_dir=str(tmp_path / "repo")
    )
    assert rebuilt is not None
    assert len(rebuilt.tickets) == 1
    assert rebuilt.tickets[0] == stored


def test_rebuilt_legacy_report_passes_reader_gate_and_stays_readable(tmp_path: Path):
    """重建出的旧报告不得带 minReaderVersion，否则旧写入器会被自己产物挡住。"""
    _write_legacy_root(tmp_path, _legacy_entry())
    rebuilt = rebuild_analysis_report_from_snapshots(tmp_path)
    assert rebuilt is not None
    assert "minReaderVersion" not in rebuilt.model_dump()
    from bugfix_contracts.analysis_report import validate_analysis_report

    assert validate_analysis_report(json.loads(rebuilt.model_dump_json())) == rebuilt


def test_legacy_report_merge_preserves_untouched_tickets(tmp_path: Path):
    """load_or_rebuild 必须保留没有快照的既有条目，不因新增字段丢票。"""
    _write_legacy_root(tmp_path, _legacy_entry())
    from bugfix_contracts.analysis_report import AnalysisReport

    existing = AnalysisReport.model_validate({
        "schemaVersion": "0.4.0", "productLine": "hc", "workDir": str(tmp_path / "repo"),
        "generatedAt": "2026-11-19",
        "tickets": [{
            "defectId": "D2", "attemptId": "b1", "outcome": "other_blocked",
            "blockers": {"kind": "unlocalized", "detail": "no candidates"},
        }],
    })
    (tmp_path / "analysis-report.json").write_text(
        json.dumps(existing.model_dump(), ensure_ascii=False), encoding="utf-8"
    )
    merged = load_or_rebuild_analysis_report(tmp_path, product_line="hc")
    assert merged is not None
    assert {t.defectId for t in merged.tickets} == {"D1", "D2"}


def test_new_snapshot_with_optional_fields_does_not_change_legacy_digest(tmp_path: Path):
    """当前写入器为同一份内容生成快照，摘要必须等于旧写入器算出的摘要。

    当前实现把新增空字段排除在摘要外，因此两条独立实现的摘要应当一致。
    """
    legacy = _legacy_snapshot_payload(_legacy_entry())
    current = build_snapshot_from_entry(_legacy_entry())
    assert current.digest == legacy["digest"]
    assert snapshot_digest(current.model_dump()) == legacy["digest"]


def test_legacy_snapshot_with_workspace_survives_commit_precheck_inputs(tmp_path: Path):
    """带工作区与补丁摘要的旧快照，读回后 commit 预检依赖的等式仍成立。"""
    entry = {
        **_legacy_entry(), "outcome": "patch_ready",
        "patch": {"path": "bundle.diff", "commitMessage": "fix: swap args",
                  "bundleDigest": sha256(b"patch").hexdigest()},
    }
    payload = _legacy_snapshot_payload(
        entry,
        workspace={
            "repoId": str(tmp_path / "repo"), "head": "abc123",
            "dirty": [], "untracked": [], "contentDigest": None,
            "capturedAt": "2026-11-19T00:00:00Z", "freezeRoot": None,
        },
    )
    attempt_dir = tmp_path / "defects" / "D1" / "attempts" / "a1"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    (attempt_dir / "analysis.json").write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_analysis_snapshot(tmp_path, "D1", "a1")
    assert snapshot_digest(loaded.model_dump()) == loaded.digest == payload["digest"]
    assert loaded.workspaceSnapshot is not None
    assert loaded.ticketReport.patch is not None
    assert loaded.ticketReport.patch.bundleDigest == sha256(b"patch").hexdigest()


def test_saving_legacy_equivalent_snapshot_is_idempotent(tmp_path: Path):
    """当前写入器重存一份旧内容，同 attempt 不得因摘要变化被拒。"""
    _write_legacy_root(tmp_path, _legacy_entry())
    loaded = load_analysis_snapshot(tmp_path, "D1", "a1")
    attempt = AttemptRecord(
        schemaVersion=REPAIR_SCHEMA_VERSION, attemptId="a1", defectId="D1",
        execution="completed", resolution="analysis_only",
    )
    ref = save_analysis_snapshot(tmp_path, attempt, loaded)
    assert ref.digest == loaded.digest


def test_snapshot_digest_ignores_only_none_optional_inputs():
    """新字段为 None 时摘要不变；一旦有值就参与摘要。"""
    base = build_snapshot_from_entry(_legacy_entry())
    empty = base.model_dump()
    assert snapshot_digest(empty) == base.digest

    filled = build_snapshot_from_entry({
        **_legacy_entry(),
        "ticket": {"acceptanceCriteria": [{
            "criterionId": "k1", "expected": "保存成功",
            "source": "expected", "certainty": "explicit",
        }]},
    })
    assert snapshot_digest(filled.model_dump()) != base.digest
    assert AnalysisSnapshot.model_validate(filled.model_dump()).digest == filled.digest
