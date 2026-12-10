"""HEAD 审核 F1～F5 反例：多段输出、他票对象、坏候选、降级覆盖、跨段关系。"""

from __future__ import annotations

import json
import sys
import types

import pytest

from bugfix_contracts.defect_batch import BatchTicket
from bugfix_platform.sdk.analyze import (
    AnalyzeRequest,
    _parse_session_json,
    merge_analysis_fragments,
    parse_analyze_payload,
    run_claude_analyze,
)
from bugfix_platform.sdk.match_payload import find_business_envelope


def _claim(cid: str, statement: str, status: str = "unverified", refs=()) -> dict:
    return {"claimId": cid, "statement": statement, "role": "fact", "status": status, "evidenceRefs": list(refs)}


def _question(qid: str, claims: list[str], *, reason: str = "which device?", status: str = "open") -> dict:
    return {
        "id": qid, "kind": "verification", "reason": reason, "relatedClaimIds": claims,
        "requestedEvidence": "model", "category": "fact", "status": status,
    }


# ---- F1：同票多段不能只留第一段 -------------------------------------------------

def test_f1_same_ticket_later_segment_fields_are_merged():
    texts = [
        json.dumps({"defectCodeMatches": [{
            "defectId": "D1", "candidates": [{"path": "a.py"}], "openQuestions": ["A?"], "confidence": "high",
        }]}),
        json.dumps({"defectCodeMatches": [{
            "defectId": "D1", "candidates": [{"path": "b.py"}], "openQuestions": ["B?"],
            "ruledOut": ["race"], "confidence": "medium",
        }]}),
    ]
    envelope, ref = find_business_envelope(structured=None, texts=texts)
    [item] = envelope["defectCodeMatches"]
    assert item["openQuestions"] == ["A?", "B?"]
    assert [c["path"] for c in item["candidates"]] == ["a.py", "b.py"]
    assert item["ruledOut"] == ["race"]
    assert item["confidence"] == "medium"
    assert "texts[0]" in ref and "texts[1]" in ref


def test_f1_bad_field_in_one_segment_does_not_block_the_other():
    texts = [
        json.dumps({"defectCodeMatches": [{"defectId": "D1", "ruledOut": {"oops": 1}}]}),
        json.dumps({"defectCodeMatches": [{"defectId": "D1", "ruledOut": ["pc-entry"]}]}),
    ]
    envelope, _ = find_business_envelope(structured=None, texts=texts)
    assert envelope["defectCodeMatches"][0]["ruledOut"] == ["pc-entry"]


def test_f1_conflicting_disposition_becomes_pending_question():
    texts = [
        json.dumps({"defectCodeMatches": [{"defectId": "D1", "investigationDisposition": "handoff",
                                           "candidates": [{"path": "a.py"}]}]}),
        json.dumps({"defectCodeMatches": [{"defectId": "D1", "investigationDisposition": "waiting_feedback",
                                           "openQuestions": ["model?"]}]}),
    ]
    envelope, _ = find_business_envelope(structured=None, texts=texts)
    item = envelope["defectCodeMatches"][0]
    assert item["investigationDisposition"] is None
    assert any("Conflicting investigationDisposition" in q for q in item["openQuestions"])


# ---- 复验 F1：同键补证、同信封重复、非法置信 ----------------------------------------

_PA = {"defectId": "D1", "candidates": [{"path": "a.ts"}], "openQuestions": ["A"]}
_PB = {"defectId": "D1", "candidates": [{"path": "a.ts", "snippet": "B", "startLine": 17}], "openQuestions": ["B"]}


def _parse(*groups):
    return find_business_envelope(
        structured=None, texts=[json.dumps({"defectCodeMatches": list(g)}) for g in groups],
    )[0]


@pytest.mark.parametrize("groups", [([_PA], [_PB]), ([_PB], [_PA]), ([_PA, _PB],), ([_PB, _PA],)])
def test_recheck_same_key_candidate_keeps_later_snippet(groups):
    from bugfix_platform.agents.cartographer.match_payload import normalize_group_matches
    from bugfix_platform.sdk.match_payload import merged_matches_by_id

    parsed = _parse(*groups)
    [item] = merged_matches_by_id(parsed["defectCodeMatches"]).values()
    assert item["candidates"] == [{"path": "a.ts", "snippet": "B", "startLine": 17}]
    assert sorted(item["openQuestions"]) == ["A", "B"]
    group = normalize_group_matches(parsed, requested_ids={"D1"})
    [match] = group.accepted
    assert sorted(match.openQuestions) == ["A", "B"]


def test_recheck_same_file_different_ranges_both_kept():
    other = {"defectId": "D1", "candidates": [{"path": "a.ts", "snippet": "C", "startLine": 40}]}
    [item] = _parse([_PA, _PB], [other])["defectCodeMatches"]
    assert [(c["path"], c.get("startLine")) for c in item["candidates"]] == [("a.ts", 17), ("a.ts", 40)]


def test_recheck_same_key_fact_merges_refs():
    one = {"defectId": "D1", "facts": [{"claim": "x renders", "evidenceRefs": ["e1"]}]}
    two = {"defectId": "D1", "facts": [{"claim": "x renders", "evidenceRefs": ["e2"]}]}
    [item] = _parse([one], [two])["defectCodeMatches"]
    assert item["facts"] == [{"claim": "x renders", "evidenceRefs": ["e1", "e2"]}]


def test_recheck_duplicate_ticket_in_one_envelope_needs_no_closing():
    from bugfix_platform.sdk.cartography import tickets_needing_closing

    parsed = _parse([_PA, _PB])
    assert len(parsed["defectCodeMatches"]) == 2  # 原文保留，下标可回查
    assert tickets_needing_closing(parsed, ["D1"]) == []
    assert tickets_needing_closing({"defectCodeMatches": [{"defectId": "D1"}, {"defectId": "D1"}]}, ["D1"]) == ["D1"]


@pytest.mark.parametrize("bad", [[], {}, 3])
@pytest.mark.parametrize("bad_first", [True, False])
def test_recheck_illegal_confidence_does_not_break_merge(bad, bad_first):
    left, right = dict(_PA, confidence=bad), dict(_PB, confidence="high")
    groups = ([left], [right]) if bad_first else ([right], [left])
    [item] = _parse(*groups)["defectCodeMatches"]
    assert item["confidence"] == "high"
    assert item["candidates"][0]["snippet"] == "B"


def test_recheck_truncated_tail_segment_still_merges():
    full = json.dumps({"defectCodeMatches": [_PA]})
    tail = json.dumps({"defectCodeMatches": [_PB]})[:-2]
    envelope, _ = find_business_envelope(structured=None, texts=[full, tail])
    [item] = envelope["defectCodeMatches"]
    assert sorted(item["openQuestions"]) == ["A", "B"]


def test_recheck_analysis_candidate_same_key_fills_fields():
    merged = merge_analysis_fragments([
        {"localization": {"candidates": [{"path": "a.ts"}]}},
        {"localization": {"candidates": [{"path": "a.ts", "snippet": "B", "startLine": 17}]}},
        {"localization": {"candidates": [{"path": "a.ts", "snippet": "C", "startLine": 40}]}},
    ])
    cands = merged["localization"]["candidates"]
    assert [(c["path"], c.get("snippet")) for c in cands] == [("a.ts", "B"), ("a.ts", "C")]


# ---- F2：一条消息里的多个对象必须全部参与 ------------------------------------------

_A = {"outcome": "plan_only", "rootCause": {
    "summary": "a", "ruledOut": ["A"], "claims": [_claim("C1", "mobile path")], "questions": [],
}}
_B = {"rootCause": {"summary": "b", "ruledOut": ["B"], "openQuestions": ["Q"], "claims": [], "questions": []}}


def _essence(parsed: dict) -> tuple:
    root = parsed["rootCause"]
    return (
        parsed.get("outcome"), tuple(root["ruledOut"]), tuple(root["openQuestions"]),
        tuple(c["claimId"] for c in root["claims"]), root.get("summary"),
    )


@pytest.mark.parametrize("structured,texts", [
    (None, [json.dumps(_A), json.dumps(_B)]),
    (None, [json.dumps(_A) + " " + json.dumps(_B)]),
    (None, ["```json\n" + json.dumps(_A) + "\n```\n```json\n" + json.dumps(_B) + "\n```"]),
    (_A, [json.dumps(_A) + "\n" + json.dumps(_B)]),
    (None, [json.dumps(_A) + "\n" + json.dumps(_B)[:-2]]),
])
def test_f2_five_wrappings_are_equivalent(structured, texts):
    expected = _essence(_parse_session_json(None, [json.dumps(_A), json.dumps(_B)]))
    parsed = _parse_session_json(structured, texts)
    assert parsed is not None
    assert _essence(parsed) == expected
    assert expected == ("plan_only", ("A", "B"), ("Q",), ("C1",), "[Conditional / unverified] a")


def test_f2_parse_analyze_payload_merges_objects_in_one_text():
    parsed = parse_analyze_payload(json.dumps(_A) + " " + json.dumps(_B))
    assert parsed["rootCause"]["ruledOut"] == ["A", "B"]


# ---- F3：显式他票对象要隔离 -----------------------------------------------------

def test_f3_foreign_defect_object_is_isolated():
    foreign = {"defectId": "D2", "outcome": "patch_ready", "rootCause": {
        "summary": "other", "ruledOut": ["X"], "claims": [], "questions": [],
    }}
    notes: list[str] = []
    parsed = _parse_session_json(None, [json.dumps(_A), json.dumps(foreign)], notes, expected_id="D1")
    assert parsed["outcome"] == "plan_only"
    assert parsed["rootCause"]["ruledOut"] == ["A"]
    assert any("D2" in note for note in notes)
    assert parse_analyze_payload(json.dumps(foreign), expected_id="D1") is None


# ---- F4：坏候选先隔离；降级不被自报交付决策覆盖 ------------------------------------

def test_f4_null_candidate_is_isolated_and_refs_remapped():
    payload = {
        "outcome": "plan_only",
        "rootCause": {"summary": "s", "claims": [
            _claim("C1", "real", "supported", ["candidate:2"]),
            _claim("C2", "gone", "supported", ["candidate:1"]),
        ], "questions": []},
        "localization": {"candidates": [None, {"path": "a.py"}]},
    }
    parsed = parse_analyze_payload(payload)
    assert parsed is not None
    assert [c["path"] for c in parsed["localization"]["candidates"]] == ["a.py"]
    claims = {c["claimId"]: c for c in parsed["rootCause"]["claims"]}
    assert claims["C1"]["evidenceRefs"] == ["candidate:1"]
    assert claims["C1"]["status"] == "supported"
    assert claims["C2"]["evidenceRefs"] == [] and claims["C2"]["status"] != "supported"


def _install_fake_sdk(monkeypatch, query_fn):
    class ResultMessage:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    fake = types.ModuleType("claude_agent_sdk")
    fake.ClaudeAgentOptions = dict
    fake.ResultMessage = ResultMessage
    fake.query = query_fn
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake)
    return ResultMessage


def _routed() -> dict:
    return {
        "outcome": "plan_only",
        "proposedFix": {"summary": "inspect", "steps": [], "targetFiles": []},
        "rootCause": {"summary": "pending", "ruledOut": [], "openQuestions": [], "questions": [], "claims": []},
        "localization": {"candidates": [], "notes": ""},
        "confidence": "low", "verifyStatus": "skipped",
        "suggestedVerify": {"steps": [], "executed": False}, "blockers": None, "patch": None,
    }


def test_f4_degraded_result_keeps_block_over_self_reported_decision(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    claimed = {
        "outcome": "patch_ready", "confidence": "high", "blockers": None,
        "rootCause": {"summary": "fixed", "ruledOut": ["race"], "claims": [], "questions": []},
        "proposedFix": {"summary": "edit a.py", "steps": ["edit"], "targetFiles": ["a.py"]},
    }
    foreign = {"defectId": "D2", "rootCause": {"summary": "x", "ruledOut": ["foreign"]}}
    holder: dict = {}

    async def query(*, prompt, options):
        yield holder["cls"](
            session_id="s", structured_output=None,
            result=json.dumps(claimed) + "\n" + json.dumps(foreign),
            subtype="error_during_execution", terminal_reason="", is_error=True,
            errors=["service rejected"], num_turns=1, total_cost_usd=None,
        )

    holder["cls"] = _install_fake_sdk(monkeypatch, query)
    ticket = BatchTicket(defectId="D1", title="t", pool="strict", expectQuality="explicit", observed="x")
    result = run_claude_analyze(AnalyzeRequest(str(tmp_path), ticket, _routed(), artifact_dir=str(tmp_path)))
    assert result.source == "sdk_fallback"
    assert result.payload["outcome"] == "other_blocked"
    assert result.payload["confidence"] == "low"
    assert result.payload["blockers"]
    assert result.payload.get("patch") is None
    root = result.payload["rootCause"]
    assert "race" in root["ruledOut"] and "foreign" not in root["ruledOut"]
    assert result.payload["proposedFix"]["summary"] == "edit a.py"


# ---- F5：跨段关系、显式关闭、冲突待定 --------------------------------------------

def test_f5_cross_segment_question_and_candidate_refs_survive():
    first = {"rootCause": {"summary": "s", "claims": [_claim("C1", "mobile path")], "questions": []},
             "localization": {"candidates": [{"path": "a.py"}]}}
    second = {"rootCause": {"summary": "s", "claims": [_claim("C2", "mixin", "supported", ["candidate:1"])],
                            "questions": [_question("q1", ["C1"])]},
              "localization": {"candidates": [{"path": "b.py"}]}}
    parsed = _parse_session_json(None, [json.dumps(first), json.dumps(second)])
    root = parsed["rootCause"]
    assert [q["id"] for q in root["questions"]] == ["q1"]
    paths = [c["path"] for c in parsed["localization"]["candidates"]]
    assert paths == ["a.py", "b.py"]
    c2 = next(c for c in root["claims"] if c["claimId"] == "C2")
    assert c2["evidenceRefs"] == ["candidate:2"]


def test_f5_later_resolution_closes_earlier_question():
    first = {"rootCause": {"summary": "s", "claims": [_claim("C1", "p")],
                           "questions": [_question("q1", ["C1"])], "openQuestions": ["which device?"]}}
    second = {"rootCause": {"summary": "s", "claims": [_claim("C1", "p")],
                            "questions": [_question("q1", ["C1"], status="resolved")]}}
    merged = merge_analysis_fragments([first, second])
    [question] = merged["rootCause"]["questions"]
    assert question["status"] == "resolved"
    assert "which device?" not in merged["rootCause"]["openQuestions"]


def test_f5_conflicting_claim_is_pending_and_traceable():
    first = {"rootCause": {"summary": "s", "claims": [_claim("C1", "pc path", "supported", ["a.py"])]}}
    second = {"rootCause": {"summary": "s", "claims": [_claim("C1", "mobile path", "supported", ["b.py"])]}}
    notes: list[str] = []
    merged = merge_analysis_fragments([first, second], notes=notes)
    [claim] = merged["rootCause"]["claims"]
    assert claim["status"] == "unverified"
    conflict = [q for q in merged["rootCause"]["openQuestions"] if "Conflicting claim C1" in q]
    assert conflict and "pc path" in conflict[0] and "mobile path" in conflict[0]
