"""E·17 尾项：workflow 里的补查往返——一次请求、一次返回、旧证据不丢。"""

from __future__ import annotations

from bugfix_contracts import CodeKnowledge


def _knowledge(*matches: dict) -> CodeKnowledge:
    return CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": ".",
        "generatedAt": "2026-01-01T00:00:00Z", "partial": False,
        "defectCodeMatches": list(matches),
    })


class _Ticket:
    def __init__(self, defect_id, request=None):
        self.defectId = defect_id
        self.followupRequest = request


class _Report:
    def __init__(self, tickets):
        self.tickets = tickets


def _request(defect_id="D1", question="哪个入口？"):
    return {
        "policyVersion": "reentry/1", "defectId": defect_id, "parentAttemptId": "a1",
        "level": "L2", "reasonCodes": ["entry_unknown"], "question": question,
        "scopes": ["src"], "focusPaths": ["src/a.ts"], "triggerRefs": ["E1"],
        "budget": {"maxTurns": 4, "maxReads": 10},
    }


def test_no_request_means_no_call():
    from bugfix_platform.workflow.followup import run_followup_round

    called = {"n": 0}

    def cartographer(**kwargs):
        called["n"] += 1
        raise AssertionError("不该被调用")

    outcome = run_followup_round(
        knowledge=_knowledge({"defectId": "D1", "confidence": "low"}),
        report=_Report([_Ticket("D1")]), cartographer=cartographer,
    )
    assert outcome.merged is None and called["n"] == 0


def test_one_round_trip_merges_and_keeps_old_evidence():
    from bugfix_platform.workflow.followup import run_followup_round

    old = _knowledge({"defectId": "D1", "confidence": "low",
                      "candidates": [{"repoPath": ".", "path": "src/old.ts", "source": "grep"}],
                      "ruledOut": ["src/nope.ts"]},
                     {"defectId": "D2", "confidence": "high",
                      "candidates": [{"repoPath": ".", "path": "src/d2.ts", "source": "grep"}]})
    fresh = _knowledge({"defectId": "D1", "confidence": "medium",
                        "candidates": [{"repoPath": ".", "path": "src/new.ts", "source": "grep"}]})
    calls: list[dict] = []

    def cartographer(**kwargs):
        calls.append(kwargs)
        return fresh

    outcome = run_followup_round(
        knowledge=old, report=_Report([_Ticket("D1", _request())]),
        cartographer=cartographer, work_dir=".", defect_batch=None,
    )
    assert outcome.ran and len(calls) == 1, "只允许一次往返"
    assert calls[0]["ticket_ids"] == ["D1"], "只查请求里的票"
    merged = outcome.merged
    by_id = {m.defectId: m for m in merged.defectCodeMatches}
    assert {c.path for c in by_id["D1"].candidates} == {"src/old.ts", "src/new.ts"}
    assert by_id["D1"].ruledOut == ["src/nope.ts"]
    assert [c.path for c in by_id["D2"].candidates] == ["src/d2.ts"], "其他票保持不变"
    assert merged.investigationProgress["reentry"][0]["parentAttemptId"] == "a1"


def test_second_round_is_refused_not_retried():
    from bugfix_platform.workflow.followup import run_followup_round

    def cartographer(**kwargs):
        raise AssertionError("到上限后不该再调用")

    outcome = run_followup_round(
        knowledge=_knowledge({"defectId": "D1", "confidence": "low"}),
        report=_Report([_Ticket("D1", _request())]),
        cartographer=cartographer, rounds_done=1,
    )
    assert outcome.merged is None
    assert outcome.skipped == [{"defectId": "D1", "reason": "rounds_exhausted"}]


def test_cartographer_failure_keeps_original_knowledge():
    from bugfix_platform.workflow.followup import run_followup_round

    def cartographer(**kwargs):
        raise RuntimeError("sdk down")

    outcome = run_followup_round(
        knowledge=_knowledge({"defectId": "D1", "confidence": "low"}),
        report=_Report([_Ticket("D1", _request())]), cartographer=cartographer,
    )
    assert outcome.merged is None, "补查失败不能把原 knowledge 换成半成品"
    assert "cartographer_failed" in outcome.skipped[0]["reason"]


def test_requests_are_deduplicated_per_ticket():
    from bugfix_platform.workflow.followup import collect_requests

    requests = collect_requests(_Report([
        _Ticket("D1", _request()), _Ticket("D1", _request()), _Ticket("D2"),
    ]))
    assert [item["defectId"] for item in requests] == ["D1"]
