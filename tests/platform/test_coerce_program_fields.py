"""改动 7 / S6：仅模型字段非法时保留程序账本与预算。"""

from __future__ import annotations

from bugfix_platform.agents.analyst.attempt import _coerce_ticket_entry
from tests.platform.test_analyze_sdk import _sdk_routed


def test_s6_invalid_confidence_keeps_program_ledger_and_budget():
    entry = {
        **_sdk_routed(),
        "defectId": "D1",
        "attemptId": "attempt-1",
        "confidence": "bad",
        "decisionLedger": {"elapsedByKind": {"analyze": 1.5}, "events": 3},
        "sdkTurnBudget": {"ticketLimit": 24, "used": 15, "remaining": 9, "calls": [{"stage": "analysis"}]},
        "followupRequest": {"question": "which consumer?", "parentAttemptId": "attempt-1"},
        "localization": {
            "candidates": [{"path": "state.py", "snippet": "state = None"}],
        },
        "rootCause": {
            "summary": "state cleared early",
            "ruledOut": ["pc"],
            "claims": [{"claimId": "C1", "statement": "cleared", "role": "fact", "status": "unverified"}],
            "questions": [],
        },
    }
    coerced = _coerce_ticket_entry(entry)
    assert coerced["outcome"] == "other_blocked"
    assert coerced["analysisStatus"] == "incomplete"
    assert coerced["actionability"]["allowed"] is False
    assert coerced["attemptId"] == "attempt-1"
    assert coerced["decisionLedger"]["elapsedByKind"]["analyze"] == 1.5
    assert coerced["sdkTurnBudget"]["used"] == 15
    assert coerced["followupRequest"]["question"] == "which consumer?"
    assert "state cleared early" in coerced["rootCause"]["summary"]
    assert "pc" in coerced["rootCause"]["ruledOut"]
    assert any(note.startswith("known:") for note in coerced["rootCause"]["openQuestions"])
    assert any(note.startswith("next:") for note in coerced["rootCause"]["openQuestions"])
