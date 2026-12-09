"""F11：补查缺口必须进入 Agent-2 最终请求，且只影响被请求的票。"""

from types import SimpleNamespace

from bugfix_contracts import CodeKnowledge, DefectBatch
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_platform.agents.analyst.attempt import _followup_request_for
from bugfix_platform.agents.analyst.continuation import target_digest
from bugfix_platform.agents.cartographer.investigation import (
    followup_requests_by_ticket,
    investigate_groups,
)
from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResult, _build_prompt
from bugfix_platform.workflow.followup import run_followup_round

FEEDBACK = "保留控件改成移除，禁止修改公共库"


def _batch(ids=("D1", "D2")):
    return DefectBatch.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": len(ids), "strict": len(ids)},
        "clusters": [],
        "tickets": [
            {"defectId": i, "title": "按钮异常", "pool": "strict", "expectQuality": "explicit",
             "observed": "按钮仍显示", "expected": "移除按钮"}
            for i in ids
        ],
    })


def _knowledge(tmp_path, ids=("D1", "D2"), candidates=None):
    return CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0", "productLine": "p", "workDir": str(tmp_path),
        "generatedAt": "2026-01-01T00:00:00Z", "partial": False,
        "defectCodeMatches": [
            {"defectId": i, "candidates": (candidates or {}).get(i, []), "confidence": "low"}
            for i in ids
        ],
    })


def _probe(**extra):
    return {
        "policyVersion": "reentry/1",
        "requests": [{
            "defectId": "D1", "parentAttemptId": "a1", "question": "按钮在哪里渲染？",
            "scopes": ["src/page"], "focusPaths": ["src/page/Toolbar.tsx"],
            "triggerRefs": ["ev-1"], "budget": {"maxTurns": 4, "maxReads": 10},
            "target": "移除按钮", "targetVersion": target_digest("移除按钮"),
            "ruledOut": ["src/common/Button.tsx"], "constraints": ["禁止修改公共库"],
            **extra,
        }],
    }


def test_requests_dedupe_by_signature_and_merge_per_ticket():
    probe = _probe()
    probe["requests"].append(dict(probe["requests"][0]))
    probe["requests"].append({**probe["requests"][0], "question": "谁控制显隐？",
                              "focusPaths": ["src/page/Bar.tsx"], "budget": {"maxTurns": 2}})
    probe["requests"].append({"defectId": "D9", "question": "无关票"})

    merged = followup_requests_by_ticket(probe, ["D1", "D2"])

    assert set(merged) == {"D1"}
    item = merged["D1"]
    assert item["questions"] == ["按钮在哪里渲染？", "谁控制显隐？"]
    assert item["focusPaths"] == ["src/page/Toolbar.tsx", "src/page/Bar.tsx"]
    assert item["budget"] == {"maxTurns": 2, "maxReads": 10}
    assert item["constraints"] == ["禁止修改公共库"]


def test_final_sdk_prompt_carries_request_and_other_ticket_unchanged(tmp_path):
    seen = []

    def runner(req):
        seen.append(req)
        matches = [m.model_copy(update={"investigationStatus": "complete", "searchedScopes": ["src"]})
                   for m in req.baseline.defectCodeMatches]
        return CartographyResult(True, req.baseline.model_copy(update={"defectCodeMatches": matches}), "sdk")

    req = CartographyRequest(str(tmp_path), _batch(), _knowledge(tmp_path))
    investigate_groups(req, runner, ticket_ids=["D1", "D2"], probe_evidence=_probe())

    assert len(seen) == 1
    final = seen[0]
    assert set(final.followup_requests) == {"D1"}
    prompt = _build_prompt(final, prompt_pairs=[(t, None) for t in final.defect_batch.tickets])
    assert "followup.target" in prompt
    assert "按钮在哪里渲染？" in prompt and "禁止修改公共库" in prompt
    assert "src/common/Button.tsx" in prompt and '"maxTurns": 4' in prompt
    assert prompt.count('"followup"') == 1

    plain = _build_prompt(
        CartographyRequest(str(tmp_path), _batch(), _knowledge(tmp_path)),
        prompt_pairs=[(t, None) for t in _batch().tickets],
    )
    assert "followup" not in plain


def test_followup_request_changes_cache_identity(tmp_path):
    calls = []

    def runner(req):
        calls.append(req)
        matches = [m.model_copy(update={"investigationStatus": "complete", "searchedScopes": ["src"]})
                   for m in req.baseline.defectCodeMatches]
        return CartographyResult(True, req.baseline.model_copy(update={"defectCodeMatches": matches}), "sdk")

    req = CartographyRequest(str(tmp_path / "repo"), _batch(), _knowledge(tmp_path / "repo"))
    cache = tmp_path / "cache"
    investigate_groups(req, runner, ticket_ids=["D1"], cache_dir=cache)
    investigate_groups(req, runner, ticket_ids=["D1"], cache_dir=cache, probe_evidence=_probe())
    assert len(calls) == 2 and calls[1].followup_requests


def test_feedback_becomes_target_constraints_and_focus_paths():
    ticket = BatchTicket.model_validate({
        "defectId": "D1", "title": "按钮异常", "pool": "strict", "expectQuality": "explicit",
        "observed": f"按钮仍显示\nUser feedback: {FEEDBACK}", "expected": "移除按钮",
    })
    entry = {
        "attemptId": "a1",
        "routeDecision": {"level": "L2", "reasonCodes": ["target_changed"]},
        "rootCause": {"openQuestions": ["按钮在哪里渲染？", "是否有权限开关？"],
                      "ruledOut": ["src/common/Button.tsx"]},
        "localization": {"candidates": [{"path": "src/page/Toolbar.tsx", "repoPath": "."}]},
    }
    payload = _followup_request_for(ticket, entry, None, SimpleNamespace(remaining=6))

    assert payload["question"] == "按钮在哪里渲染？"
    assert payload["openQuestions"] == ["是否有权限开关？"]
    assert payload["target"] == "移除按钮"
    assert payload["targetVersion"] == target_digest("移除按钮")
    assert payload["constraints"] == [FEEDBACK]
    assert payload["ruledOut"] == ["src/common/Button.tsx"]
    assert payload["focusPaths"] == ["src/page/Toolbar.tsx"]


def test_followup_round_passes_full_request_and_withdraws_old_candidate(tmp_path):
    knowledge = _knowledge(tmp_path, candidates={
        "D1": [{"path": "src/common/Button.tsx"}],
        "D2": [{"path": "src/other/Keep.tsx"}],
    })
    request = {**_probe()["requests"][0], "level": "L2", "reasonCodes": ["target_changed"]}
    report = SimpleNamespace(tickets=[SimpleNamespace(defectId="D1", followupRequest=request)])
    captured = {}

    def cartographer(**kwargs):
        captured.update(kwargs)
        fresh = _knowledge(tmp_path, ids=("D1",), candidates={"D1": [{"path": "src/page/Toolbar.tsx"}]})
        match = fresh.defectCodeMatches[0].model_copy(
            update={"ruledOut": ["src/common/Button.tsx: 公共库禁止修改"]}
        )
        return fresh.model_copy(update={"defectCodeMatches": [match]})

    outcome = run_followup_round(knowledge=knowledge, report=report, cartographer=cartographer)

    sent = captured["probe_evidence"]["requests"][0]
    assert captured["ticket_ids"] == ["D1"]
    assert sent["constraints"] == ["禁止修改公共库"] and sent["target"] == "移除按钮"
    assert sent["parentAttemptId"] == "a1" and sent["ruledOut"] == ["src/common/Button.tsx"]
    matches = {m.defectId: m for m in outcome.merged.defectCodeMatches}
    assert [c.path for c in matches["D1"].candidates] == ["src/page/Toolbar.tsx"]
    assert [c.path for c in matches["D2"].candidates] == ["src/other/Keep.tsx"]
