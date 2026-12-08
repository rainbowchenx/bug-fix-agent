"""改动 6：多段证据合并与本地补齐，避免后段覆盖前段。"""

from __future__ import annotations

from bugfix_platform.sdk.analyze import (
    merge_analysis_fragments,
    missing_analysis_quality_fields,
    _parse_session_json,
)


def test_s2_merges_ruled_out_and_questions_across_segments():
    first = {
        "outcome": "plan_only",
        "rootCause": {
            "summary": "first",
            "ruledOut": ["pc-entry"],
            "openQuestions": [],
            "claims": [{"claimId": "C1", "statement": "mobile path", "role": "fact", "status": "unverified"}],
            "questions": [],
        },
    }
    second = {
        "outcome": "plan_only",
        "rootCause": {
            "summary": "second",
            "ruledOut": ["race"],
            "openQuestions": ["which device?"],
            "claims": [{"claimId": "C2", "statement": "shared mixin", "role": "fact", "status": "unverified"}],
            "questions": [{
                "id": "q1", "kind": "verification", "reason": "which device?",
                "relatedClaimIds": ["C2"], "requestedEvidence": "model",
                "category": "fact", "status": "open",
            }],
        },
    }
    notes: list[str] = []
    merged = merge_analysis_fragments([first, second], notes=notes)
    root = merged["rootCause"]
    assert root["ruledOut"] == ["pc-entry", "race"]
    assert root["openQuestions"] == ["which device?"]
    assert [c["claimId"] for c in root["claims"]] == ["C1", "C2"]
    assert [q["id"] for q in root["questions"]] == ["q1"]
    assert root["summary"] == "first"
    assert any("summary conflict" in note for note in notes)


def test_parse_session_json_merges_all_texts_not_first_only():
    texts = [
        '{"outcome":"plan_only","rootCause":{"summary":"a","ruledOut":["A"],"claims":[],"questions":[]}}',
        '{"rootCause":{"summary":"b","ruledOut":["B"],"openQuestions":["Q"],"claims":[],"questions":[]}}',
    ]
    parsed = _parse_session_json(None, texts)
    assert parsed is not None
    assert parsed["rootCause"]["ruledOut"] == ["A", "B"]
    assert parsed["rootCause"]["openQuestions"] == ["Q"]
    assert parsed["rootCause"]["summary"] == "a"


def test_missing_quality_fields_can_be_filled_locally():
    payload = {"rootCause": {"summary": "x", "ruledOut": ["A"]}}
    assert missing_analysis_quality_fields(payload) == ["rootCause.claims"]
    payload["rootCause"]["claims"] = []
    payload["rootCause"]["questions"] = None
    assert missing_analysis_quality_fields(payload) == []
