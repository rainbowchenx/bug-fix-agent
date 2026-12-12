"""报告里的 actionability：真实阻塞原因优先于证据门槛的通用抱怨。

SDK 崩溃 / 契约拒收这类「分析根本没跑完」的情况，证据门槛必然报
``open questions unresolved`` / ``missing evidenceRefs`` —— 那是症状不是原因，
会把基础设施故障伪装成证据不足（见 2026-12-11 hitoolsdelivery 运行分析 ⑦）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bugfix_platform.agents.analyst.analysis_store import SnapshotConflict


def _decision(reason: str, allowed: bool = True):
    return SimpleNamespace(reason=reason, allowed=allowed)


def test_blocker_detail_leads_the_reason():
    from bugfix_platform.agents.analyst.attempt import _actionability

    entry = {
        "outcome": "other_blocked",
        "blockers": {"kind": "other_blocked", "detail": "sdk analyze failed: transport[stdout_buffer]: ..."},
    }
    out = _actionability(entry, _decision("open questions unresolved; missing evidenceRefs"))

    assert out["reason"].startswith("sdk analyze failed: transport[stdout_buffer]")
    # 症状仍保留在后面，不丢信息。
    assert "missing evidenceRefs" in out["reason"]
    # other_blocked 不可能「允许进入编辑」。
    assert out["allowed"] is False


def test_evidence_reason_is_kept_without_blockers():
    from bugfix_platform.agents.analyst.attempt import _actionability

    out = _actionability({"outcome": "plan_only"}, _decision("missing evidenceRefs"))
    assert out == {"allowed": True, "reason": "missing evidenceRefs"}


def test_missing_decision_uses_the_blocker_detail_alone():
    from bugfix_platform.agents.analyst.attempt import _actionability

    out = _actionability({"outcome": "other_blocked", "blockers": {"detail": "contract rejected"}}, None)
    assert out == {"allowed": False, "reason": "contract rejected"}


def test_blank_or_non_mapping_blockers_are_ignored():
    from bugfix_platform.agents.analyst.attempt import _actionability

    assert _actionability({"outcome": "plan_only", "blockers": None}, _decision("ok"))["reason"] == "ok"
    assert _actionability({"outcome": "plan_only", "blockers": {"detail": "   "}}, _decision("ok"))["reason"] == "ok"
    assert _actionability({"outcome": "plan_only", "blockers": "oops"}, _decision("ok"))["reason"] == "ok"


def test_allowed_stays_true_for_non_blocked_outcomes():
    from bugfix_platform.agents.analyst.attempt import _actionability

    out = _actionability({"outcome": "patch_ready"}, _decision("ok", allowed=True))
    assert out["allowed"] is True
    assert _actionability({"outcome": "patch_ready"}, _decision("ok", allowed=False))["allowed"] is False


def _blocked_entry(detail: str, **extra: object) -> dict:
    return {
        "defectId": "D1",
        "outcome": "other_blocked",
        "analysisStatus": "completed",
        "blockers": {"kind": "other_blocked", "detail": detail},
        "rootCause": {"summary": "blocked", "ruledOut": [], "openQuestions": [detail]},
        "localization": {"candidates": [], "notes": ""},
        "suggestedVerify": {"steps": [], "executed": False},
        "confidence": "low",
        "verifyStatus": "skipped",
        **extra,
    }


def _patch_ready_entry(**extra: object) -> dict:
    return {
        "defectId": "D1",
        "outcome": "patch_ready",
        "analysisStatus": "completed",
        "repairShas": {"demo-repo": "deadbeef"},
        "proposedFix": {"summary": "fix it", "steps": [], "targetFiles": ["src/a.ts"]},
        "rootCause": {"summary": "root", "ruledOut": [], "openQuestions": []},
        "localization": {"candidates": [{"path": "src/a.ts", "why": "x"}], "notes": ""},
        "suggestedVerify": {"steps": [], "executed": False},
        "confidence": "medium",
        "verifyStatus": "passed",
        **extra,
    }


def _analysis_attempt(*, allowed: bool = True, reason: str = "missing evidenceRefs") -> object:
    from bugfix_contracts.repair import REPAIR_SCHEMA_VERSION, AttemptRecord, EditDecision

    return AttemptRecord(
        schemaVersion=REPAIR_SCHEMA_VERSION,
        attemptId="a1",
        defectId="D1",
        execution="completed",
        resolution="analysis_only",
        editDecision=EditDecision(allowed=allowed, reason=reason),
    )


@pytest.mark.parametrize(
    ("detail", "err"),
    [
        (
            "sdk analyze failed: transport[stdout_buffer]: overflow",
            OSError("disk full"),
        ),
        (
            "contract rejected: question references unknown claim",
            OSError("write failed"),
        ),
        (
            "sdk analyze failed: transport[stdout_buffer]: overflow",
            SnapshotConflict("digest mismatch"),
        ),
    ],
)
def test_persist_failure_keeps_real_blocker_reason(detail, err, tmp_path, monkeypatch):
    from bugfix_platform.agents.analyst import analysis_store
    from bugfix_platform.agents.analyst.attempt import _persist_ticket_entry

    def boom(*_a, **_k):
        raise err

    monkeypatch.setattr(analysis_store, "save_analysis_snapshot", boom)
    entry = _blocked_entry(detail)
    attempt = _analysis_attempt(allowed=True, reason="open questions unresolved; missing evidenceRefs")
    out = _persist_ticket_entry(str(tmp_path), entry, attempt)

    assert out["outcome"] == "other_blocked"
    assert out["analysisStatus"] == "incomplete"
    assert out["actionability"]["allowed"] is False
    assert out["actionability"]["reason"].startswith(detail)
    assert "persist failed" in out["blockers"]["detail"]
    assert out.get("repairShas") is None
    assert out.get("patch") is None
    assert out.get("proposedFix") is None


def test_persist_write_failure_clears_false_delivery_fields(tmp_path, monkeypatch):
    from bugfix_platform.agents.analyst import analysis_store
    from bugfix_platform.agents.analyst.attempt import _persist_ticket_entry

    monkeypatch.setattr(
        analysis_store,
        "save_analysis_snapshot",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("simulated write failure")),
    )
    entry = _patch_ready_entry()
    attempt = _analysis_attempt(allowed=True, reason="ok")
    out = _persist_ticket_entry(str(tmp_path), entry, attempt)

    assert out["outcome"] == "other_blocked"
    assert out["analysisStatus"] == "incomplete"
    assert out["actionability"]["allowed"] is False
    assert out["actionability"]["reason"].startswith("persist failed")
    assert out.get("repairShas") is None
    assert out.get("patch") is None
    assert out.get("proposedFix") is None


def test_persist_success_leaves_patch_ready_unchanged(tmp_path):
    from bugfix_contracts.repair import REPAIR_SCHEMA_VERSION, AttemptRecord, EditDecision
    from bugfix_platform.agents.analyst.attempt import _persist_ticket_entry

    entry = _patch_ready_entry()
    attempt = AttemptRecord(
        schemaVersion=REPAIR_SCHEMA_VERSION,
        attemptId="a1",
        defectId="D1",
        execution="completed",
        resolution="patch_produced",
        patchDelivery="candidate",
        editDecision=EditDecision(allowed=True, reason="ok"),
    )
    out = _persist_ticket_entry(str(tmp_path), entry, attempt)

    assert out["outcome"] == "patch_ready"
    assert out["repairShas"] == {"demo-repo": "deadbeef"}
    assert out["actionability"]["allowed"] is True


def test_plan_only_persist_success_keeps_edit_allowed(tmp_path):
    from bugfix_platform.agents.analyst.attempt import _persist_ticket_entry

    entry = {
        "defectId": "D1",
        "outcome": "plan_only",
        "analysisStatus": "completed",
        "proposedFix": {"summary": "inspect", "steps": [], "targetFiles": ["src/a.ts"]},
        "rootCause": {"summary": "root", "ruledOut": [], "openQuestions": []},
        "localization": {"candidates": [{"path": "src/a.ts", "why": "x"}], "notes": ""},
        "suggestedVerify": {"steps": [], "executed": False},
        "confidence": "medium",
        "verifyStatus": "skipped",
    }
    attempt = _analysis_attempt(allowed=True, reason="missing evidenceRefs")
    out = _persist_ticket_entry(str(tmp_path), entry, attempt)

    assert out["outcome"] == "plan_only"
    assert out["actionability"]["allowed"] is True
    assert out["actionability"]["reason"] == "missing evidenceRefs"
