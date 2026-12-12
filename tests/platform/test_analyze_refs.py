
def test_comma_joined_claim_ids_split_when_all_exist():
    from bugfix_platform.sdk.analyze_refs import normalize_id_list
    assert normalize_id_list("C5,C7", available={"C5", "C7"}) == ["C5", "C7"]


def test_comma_joined_claim_ids_kept_when_any_segment_unknown():
    from bugfix_platform.sdk.analyze_refs import normalize_id_list
    assert normalize_id_list("C5,C9", available={"C5", "C7"}) == ["C5,C9"]


def test_exact_match_beats_comma_split():
    from bugfix_platform.sdk.analyze_refs import normalize_id_list
    available = {"C5,C7", "C5", "C7"}
    assert normalize_id_list("C5,C7", available=available) == ["C5,C7"]


def test_string_evidence_ref_not_iterated_as_characters():
    from bugfix_platform.sdk.analyze import parse_analyze_payload
    payload = {
        "outcome": "plan_only",
        "localization": {"candidates": [{"path": "a.py", "why": "x", "repoPath": "."}]},
        "rootCause": {
            "summary": "found",
            "claims": [{
                "claimId": "C1", "statement": "bug", "role": "conclusion",
                "status": "supported", "evidenceRefs": "candidate:1",
            }],
            "questions": None,
        },
        "proposedFix": {"summary": "fix it"},
    }
    parsed = parse_analyze_payload(payload)
    assert parsed is not None
    claim = parsed["rootCause"]["claims"][0]
    assert claim["evidenceRefs"] == ["candidate:1"]
    assert claim["status"] == "supported"


def test_comma_joined_related_claims_normalized_before_contract_check():
    from bugfix_platform.sdk.analyze import parse_analyze_payload
    payload = {
        "outcome": "plan_only",
        "localization": {"candidates": []},
        "rootCause": {
            "summary": "found",
            "claims": [
                {"claimId": "C5", "statement": "a", "role": "fact", "status": "unverified"},
                {"claimId": "C7", "statement": "b", "role": "fact", "status": "unverified"},
            ],
            "questions": [{
                "id": "q1", "kind": "blocking", "reason": "which?",
                "relatedClaimIds": "C5,C7", "category": "product",
            }],
        },
        "proposedFix": {"summary": "ask"},
    }
    parsed = parse_analyze_payload(payload)
    assert parsed is not None
    assert parsed["rootCause"]["questions"][0]["relatedClaimIds"] == ["C5", "C7"]


def test_path_with_comma_not_split_as_evidence_ref():
    from bugfix_platform.sdk.analyze_refs import normalize_id_list
    path = "src/a, b.ts"
    assert normalize_id_list(path, available={path, "other"}) == [path]
def test_validate_analysis_reports_unknown_claim_with_available_ids():
    from bugfix_platform.sdk.analyze_validate import validate_analysis_candidate
    from bugfix_contracts.defect_batch import BatchTicket

    ticket = BatchTicket(defectId="D1", title="t", pool="strict", expectQuality="explicit")
    payload = {
        "outcome": "plan_only",
        "localization": {"candidates": []},
        "rootCause": {
            "summary": "x",
            "claims": [
                {"claimId": "C5", "statement": "a", "role": "fact", "status": "unverified"},
                {"claimId": "C7", "statement": "b", "role": "fact", "status": "unverified"},
            ],
            "questions": [{
                "id": "q1", "kind": "blocking", "reason": "which?",
                "relatedClaimIds": ["C5", "C9"], "category": "product",
            }],
        },
        "proposedFix": {"summary": "ask"},
    }
    result = validate_analysis_candidate(ticket, payload, routed={
        "outcome": "plan_only",
        "proposedFix": {"summary": "inspect"},
        "rootCause": {"summary": "pending", "claims": [], "questions": []},
        "localization": {"candidates": []},
        "confidence": "low",
    })
    assert result.valid is False
    err = result.errors[0]
    assert err.path.endswith("relatedClaimIds") or "relatedClaimIds" in err.path or "unknown claim" in err.message
    assert "C5" in err.availableIds and "C7" in err.availableIds
    assert "C9" not in err.availableIds or err.actual == "C9"


def test_unknown_claim_gets_directed_format_repair(tmp_path, monkeypatch):
    import json
    from bugfix_platform.sdk.analyze import AnalyzeRequest, run_claude_analyze
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget
    from tests.platform.test_analyze_sdk import _sdk_ticket, _sdk_routed, _install_fake_sdk

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    bad = {
        "outcome": "plan_only",
        "localization": {"candidates": []},
        "rootCause": {
            "summary": "need choice",
            "claims": [
                {"claimId": "C5", "statement": "opt a", "role": "fact", "status": "unverified"},
                {"claimId": "C7", "statement": "opt b", "role": "fact", "status": "unverified"},
            ],
            "questions": [{
                "id": "q1", "kind": "blocking", "reason": "which product target?",
                "relatedClaimIds": ["C5", "C9"], "category": "product",
            }],
        },
        "proposedFix": {"summary": "ask user"},
        "confidence": "low",
    }
    good = json.loads(json.dumps(bad))
    good["rootCause"]["questions"][0]["relatedClaimIds"] = ["C5", "C7"]
    prompts = []
    options = []
    class ResultMessage: pass
    class Result(ResultMessage):
        def __init__(self, payload):
            self.session_id = "s"
            self.structured_output = payload
            self.result = ""
            self.is_error = False
            self.errors = []
            self.subtype = "success"
            self.terminal_reason = ""
            self.num_turns = 2
            self.total_cost_usd = 0.01
            self.usage = {}
    class Opts:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            options.append(kwargs)
    payloads = [bad, good]
    async def query(*, prompt, options):
        prompts.append(prompt)
        yield Result(payloads.pop(0) if payloads else good)
    _install_fake_sdk(monkeypatch, Opts, query, ResultMessage)
    budget = TicketTurnBudget(configured_limit=24)
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(), turn_budget=budget,
    ))
    assert result.ok and result.source == "sdk"
    assert result.payload["rootCause"]["questions"][0]["relatedClaimIds"] == ["C5", "C7"]
    assert len(prompts) == 2
    assert "C9" in prompts[1] and "availableIds" in prompts[1]
    assert options[1].get("max_turns") == 3 or options[1].get("max_turns") <= 3
    # format repair must not consume analysis budget beyond the first exploration call
    assert budget.used <= 18 + 1  # first pass offer+overflow only
    assert getattr(result, "format_repair_usage", None) is not None or (result.payload.get("formatRepairUsage") or {}).get("attempts") == 1

def test_format_repair_works_when_analysis_budget_exhausted(tmp_path, monkeypatch):
    """P1-1: 已有完整候选时，分析余额为零仍可定向纠错。"""
    import json
    from bugfix_platform.sdk.analyze import AnalyzeRequest, run_claude_analyze
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget
    from tests.platform.test_analyze_sdk import _sdk_ticket, _sdk_routed, _install_fake_sdk

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    bad = {
        "outcome": "plan_only",
        "localization": {"candidates": []},
        "rootCause": {
            "summary": "need choice",
            "claims": [
                {"claimId": "C5", "statement": "a", "role": "fact", "status": "unverified"},
                {"claimId": "C7", "statement": "b", "role": "fact", "status": "unverified"},
            ],
            "questions": [{
                "id": "q1", "kind": "blocking", "reason": "which?",
                "relatedClaimIds": ["C5", "C9"], "category": "product",
            }],
        },
        "proposedFix": {"summary": "ask"},
        "confidence": "low",
    }
    good = json.loads(json.dumps(bad))
    good["rootCause"]["questions"][0]["relatedClaimIds"] = ["C5", "C7"]
    prompts = []
    class ResultMessage: pass
    class Result(ResultMessage):
        def __init__(self, payload):
            self.session_id = "s"
            self.structured_output = payload
            self.result = ""
            self.is_error = False
            self.errors = []
            self.subtype = "success"
            self.terminal_reason = ""
            self.num_turns = 18
            self.total_cost_usd = 0.1
            self.usage = {"input_tokens": 10, "output_tokens": 5}
    class Opts:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
    payloads = [bad, good]
    async def query(*, prompt, options):
        prompts.append((prompt[:40], options.kwargs.get("max_turns")))
        yield Result(payloads.pop(0) if payloads else good)
    _install_fake_sdk(monkeypatch, Opts, query, ResultMessage)
    budget = TicketTurnBudget(configured_limit=24)
    # 人为耗尽分析预算：首轮仍能跑（offer 会给），扣完后纠错不依赖 remaining。
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(), turn_budget=budget, max_turns=18,
    ))
    assert result.source == "sdk"
    assert len(prompts) == 2
    assert prompts[1][1] == 3
    assert budget.used <= 19  # 只有探索轮计入
    assert result.usage is not None
    assert result.usage.turns == 18  # 纠错轮次已从 analysisUsage 剥离
    assert result.format_repair_usage["attempts"] == 1
    assert result.format_repair_usage["recovered"] is True
    assert result.format_repair_usage["turns"] == 3  # 按 offer 的独立上限计
