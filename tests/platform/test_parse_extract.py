"""改动 5：局部解析 — 多对象、完整前缀、尾部不完整、工具 JSON 混杂。"""

from __future__ import annotations

import json

from bugfix_platform.sdk.analyze import parse_analyze_payload
from bugfix_platform.sdk.match_payload import find_business_envelope, find_business_envelopes
from bugfix_platform.sdk.parse import extract_json_objects, recover_partial_object


def test_extract_keeps_multiple_complete_objects_and_skips_tool_json():
    text = "\n".join([
        json.dumps({"type": "tool_result", "content": "{}"}),
        json.dumps({"defectCodeMatches": [{"defectId": "D1", "ruledOut": ["pc"]}]}),
        json.dumps({"defectCodeMatches": [{"defectId": "D2", "openQuestions": ["model?"]}]}),
    ])
    objects = extract_json_objects(text)
    ids = []
    for item in objects:
        matches = item.value.get("defectCodeMatches") or []
        ids.extend(m.get("defectId") for m in matches if isinstance(m, dict))
    assert "D1" in ids and "D2" in ids


def test_recover_partial_keeps_complete_fields_and_trailing_clue():
    text = (
        '{"rootCause":{"summary":"state cleared","ruledOut":["race"],'
        '"openQuestions":["which retry?"]},"localization":{"candidates":'
        '[{"path":"a.ts","source":"grep"}],"notes":"half-written'
    )
    partial = recover_partial_object(text)
    assert partial is not None and partial.partial
    assert partial.value["rootCause"]["ruledOut"] == ["race"]
    assert partial.value["localization"]["candidates"][0]["path"] == "a.ts"
    assert "half-written" in (partial.trailing_clue or "")


def test_s5_multi_ticket_envelopes_are_all_kept():
    """S5：两段各一票时不得只留评分最高的 D1。"""
    texts = [
        json.dumps({"defectCodeMatches": [{"defectId": "D1", "ruledOut": ["pc"]}]}),
        json.dumps({"defectCodeMatches": [{"defectId": "D2", "openQuestions": ["device?"]}]}),
    ]
    envelopes = find_business_envelopes(structured=None, texts=texts)
    assert len(envelopes) == 2
    merged, ref = find_business_envelope(structured=None, texts=texts)
    assert merged is not None
    ids = [item["defectId"] for item in merged["defectCodeMatches"]]
    assert ids == ["D1", "D2"]
    assert "texts[0]" in ref and "texts[1]" in ref


def test_t04_partial_prefix_survives_analyze_domain_validation():
    """T04：半截 JSON 保留完整字段；坏 claim 不拖垮整票。"""
    notes: list[str] = []
    payload = {
        "outcome": "plan_only",
        "rootCause": {
            "summary": "ok",
            "ruledOut": ["A"],
            "claims": [
                {"claimId": "C1", "statement": "good", "role": "fact", "status": "unverified"},
                {"claimId": "C1", "statement": "dup", "role": "fact", "status": "unverified"},
                {"claimId": "C2", "statement": "bad", "role": "nope", "status": "unverified"},
            ],
            "questions": [],
        },
        "localization": {
            "candidates": [
                {"path": "src/a.ts"},
                {"path": ""},
                {"broken": True},
            ],
        },
        "confidence": "nope",
    }
    # 截断在 proposedFix 值中间，前面字段均完整。
    text = json.dumps(payload, ensure_ascii=False).rstrip("}") + ',"proposedFix":{"summary":"cut'
    parsed = parse_analyze_payload(text, notes)
    assert parsed is not None
    assert parsed["rootCause"]["summary"].endswith("ok")
    assert parsed["rootCause"]["ruledOut"] == ["A"]
    claim_ids = [c["claimId"] for c in parsed["rootCause"]["claims"]]
    assert claim_ids == ["C1"]
    assert parsed["localization"]["candidates"] == [{"path": "src/a.ts"}]
    assert "confidence" not in parsed
    assert "proposedFix" not in parsed
    assert any("duplicate claimId" in note for note in notes)
    assert any("partial JSON" in note for note in notes)


def test_escaped_braces_inside_strings_do_not_break_scanner():
    payload = {"defectCodeMatches": [{"defectId": "A", "facts": [{"claim": 'value == "}"'}]}]}
    text = (
        "prefix " + json.dumps(payload)
        + ' trailing {"ruledOut":["pc"],"openQuestions":["device?"'
    )
    objects = extract_json_objects(text)
    complete_ids = []
    for item in objects:
        if item.partial:
            continue
        for match in item.value.get("defectCodeMatches") or []:
            complete_ids.append(match.get("defectId"))
    assert "A" in complete_ids
    partials = [item for item in objects if item.partial]
    assert partials and partials[0].value["ruledOut"] == ["pc"]
    assert partials[0].value.get("openQuestions") == ["device?"] or "device?" in (
        partials[0].trailing_clue or ""
    )
