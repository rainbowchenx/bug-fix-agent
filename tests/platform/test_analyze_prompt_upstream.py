"""Agent-3 的 prompt 要以上游调查为起点，但不能把它当既定事实。

首轮实测撞 24 轮上限：5 次 codegraph 探索、3 次重读上游已点名的同一个文件，
全部是在重做 Agent-2 已经做过的事。三处根因：

1. codeGraph 那行写着 "MUST use codegraph_explore first" —— 无条件命令
2. softStartLocalization 与 upstreamInvestigation.candidates 逐字重复
3. 首轮 previousAttempt 为空，却仍输出一条指向它的指令
"""

from __future__ import annotations

from hashlib import sha256

from bugfix_platform.sdk.analyze import _SYSTEM_PROMPT, _build_prompt, _select_investigation, AnalyzeRequest
from bugfix_platform.sdk.codegraph import CodeGraphStatus


def _req(**overrides) -> AnalyzeRequest:
    base = dict(
        ticket=_ticket(),
        work_dir=".",
        routed={"outcome": "plan_only", "localization": {"candidates": [], "notes": ""}},
        investigation={},
        codegraph=None,
        cartography_profile="device_web",
        reading_playbook="",
        architecture={},
        spec_atlas={},
        injected_skills=[],
        apply_fix=False,
        previous_attempt=None,
    )
    base.update(overrides)
    return AnalyzeRequest(**base)


def _ticket():
    """复用真实契约，避免手搓字段和 ApplyRequest 定义漂移。"""
    from tests.helpers import ensure_git_repo  # noqa: F401  (保持导入路径一致)
    from bugfix_contracts.defect_batch import BatchTicket
    return BatchTicket(
        defectId="D1", title="t", pool="strict", testModule="m", titleTag="g",
        intent="ui_layout", intentRationale="r", observed="o", expected="e",
        steps="s", expectQuality="explicit", sourceDocument=None,
    )


def test_upstream_investigation_is_framed_as_starting_point():
    req = _req(investigation={"candidates": [{"path": "a.vue", "symbol": "save"}]})
    text = _build_prompt(req)
    assert "upstreamInvestigation:" in text
    assert "a.vue" in text and "save" in text
    assert "Heuristic paths and unverified claims are leads" in _SYSTEM_PROMPT


def test_empty_investigation_omits_the_block():
    assert "upstreamInvestigation:" not in _build_prompt(_req(investigation={}))


def test_soft_start_candidates_are_not_duplicated():
    """两个字段的 candidates 逐字相同，只应保留上游那一份。"""
    candidates = [{"path": "a.vue", "symbol": "save", "why": "w"}]
    req = _req(
        investigation={"candidates": candidates},
        routed={"outcome": "plan_only", "localization": {"candidates": candidates, "notes": "soft"}},
    )
    text = _build_prompt(req)
    assert "softStartLocalization:" not in text
    # 它独有的 notes 仍要保留
    assert "matchGap: soft" in text


def test_previous_attempt_block_only_when_present():
    assert "previousAttempt:" not in _build_prompt(_req(previous_attempt=None))
    text = _build_prompt(_req(previous_attempt={"analysisRef": {"path": "x.json"}}))
    assert "previousAttempt:" in text
    assert "x.json" in text
    assert "Only investigate evidence affected by the new feedback" in text
    assert "Carry forward unaffected conclusions" in text


def test_multiline_quote_matches_crlf_file(tmp_path):
    """模型抄的是 \\n，Windows 仓的文件是 \\r\\n；多行引文必须能命中。

    实测 9 条 fact 只有 2 条被判 reference_verified，全部落在多行 + CRLF 的组合上。
    单行 snippet 因为没有换行符，从来不受影响，所以这个问题一直没暴露。
    """
    from bugfix_contracts.code_knowledge import DefectCodeMatch
    from bugfix_platform.agents.cartographer.match_payload import verify_fact_references

    path = tmp_path / "widget.vue"
    path.write_bytes(b"<script>\r\n  save() {\r\n    return 1;\r\n  }\r\n</script>\r\n")
    match = DefectCodeMatch.model_validate({
        "defectId": "D1", "candidates": [], "confidence": "low",
        "facts": [{"claim": "save returns 1", "reference": {
            "repoId": ".", "path": "widget.vue", "snippet": "  save() {\n    return 1;\n  }",
        }}],
    })
    verified, = verify_fact_references(str(tmp_path), [match])
    assert verified.facts[0].validity == "reference_verified"
    # 摘要仍按原始字节算，不因归一化而改变
    assert verified.facts[0].reference.contentDigest == sha256(path.read_bytes()).hexdigest()


def test_agent2_verified_reference_is_reused_only_while_current(tmp_path):
    from bugfix_contracts.code_knowledge import DefectCodeMatch
    from bugfix_platform.agents.cartographer.match_payload import verify_fact_references

    repo = tmp_path / "app"
    repo.mkdir()
    path = repo / "store.py"
    snippet = "return state.pending"
    path.write_text(snippet, encoding="utf-8")
    match = DefectCodeMatch.model_validate({
        "defectId": "D1", "candidates": [], "confidence": "low",
        "facts": [{"claim": "Uses pending state", "reference": {
            "repoId": "app", "path": "store.py", "snippet": snippet,
        }}],
    })
    verified, = verify_fact_references(str(tmp_path), [match])
    assert verified.facts[0].validity == "reference_verified"
    assert verified.facts[0].reference.contentDigest == sha256(path.read_bytes()).hexdigest()
    req = _req(work_dir=str(tmp_path), investigation={
        "candidates": [
            {"path": f"heuristic{i}.py", "source": "heuristic"} for i in range(4)
        ] + [{"repoPath": "app", "path": "store.py", "symbol": "save", "source": "codegraph"}],
        "facts": [fact.model_dump() for fact in verified.facts],
        "nextChecks": ["Check who calls save"],
        "ruledOut": ["CSS"],
    }, architecture={"entryPoints": ["unrelated-entry.py"]}, spec_atlas={"bindings": ["unrelated-binding"]})
    packet = _select_investigation(req)
    assert len(packet["candidates"]) == 3
    assert packet["candidates"][0]["path"] == "store.py"
    assert packet["verifiedReferences"][0]["snippet"] == snippet
    assert packet["nextChecks"] == ["Check who calls save"]
    assert packet["ruledOut"] == ["CSS"]
    prompt = _build_prompt(req)
    assert "unrelated-entry.py" not in prompt
    assert "unrelated-binding" not in prompt
    path.write_text(f"# Changed since Agent2\n{snippet}", encoding="utf-8")
    moved, = _select_investigation(req)["verifiedReferences"]
    assert moved["startLine"] == 2 and moved["relocated"] and "hypothesis" in moved["claim"]
    assert moved["evidenceId"] != packet["verifiedReferences"][0]["evidenceId"]
    assert moved["contentDigest"] == sha256(path.read_bytes()).hexdigest()
    path.write_text(f"{snippet}\n{snippet}", encoding="utf-8")
    assert "verifiedReferences" not in _select_investigation(req)
    path.write_text(f"{snippet}Changed", encoding="utf-8")
    stale = _select_investigation(req)
    assert "verifiedReferences" not in stale
    assert stale["unverifiedClaims"] == ["Uses pending state"]


def test_agent3_codegraph_hint_lists_roots_without_repeating_search_policy():
    cg = CodeGraphStatus(ready=True, version="1.6.2", roots=["/repo", "/other"],
                         root_stats={"/repo": {"files": 10, "pending": 2}})
    prompt = _build_prompt(_req(codegraph=cg))
    assert 'projectPaths=["/repo", "/other"]' in prompt
    assert 'For the default root "/repo", omit projectPath.' in prompt
    assert "[files=" not in prompt
    assert "ALWAYS use codegraph_explore" not in prompt


def test_agent1_prompt_preserves_preconditions_and_current_target_without_repeating_original():
    from bugfix_agent1.defect_batch.source_quality import build_source_document
    from bugfix_contracts.defect_batch import RawDefect
    from bugfix_contracts.repair import InputRevision
    from bugfix_platform.agents.analyst.attempt import _ticket_with_revision

    raw = RawDefect(defectId="D1", title="Preview", description=(
        "前置条件：dual-monitor-only\n操作步骤：switch-source\n实际结果：shows-black\n预期结果：old-target"
    ), metadata={"版本": "v3", "attachments": ["shot.png"]})
    ticket = _ticket().model_copy(update={
        "sourceDocument": build_source_document(raw), "observed": "shows-black",
        "expected": "old-target", "steps": "switch-source", "attachmentRefs": ["shot.png"],
    })
    ticket = _ticket_with_revision(ticket, InputRevision(
        revisionId="new", defectId="D1", expected="new-target", feedbackText="new-feedback",
    ))
    prompt = _build_prompt(_req(ticket=ticket, previous_attempt={"latestFeedbackText": "new-feedback"}))
    assert "CURRENT ACCEPTANCE TARGET: new-target" in prompt
    for token in ("shows-black", "dual-monitor-only", "switch-source", "new-feedback", "shot.png", "v3"):
        assert prompt.count(token) == 1
    assert "old-target" not in prompt
    assert "old-target" in ticket.sourceDocument.description


def test_agent1_prompt_keeps_reproduction_conditions_before_the_first_heading():
    from bugfix_agent1.defect_batch.distill import distill_defect
    from bugfix_contracts.defect_batch import RawDefect

    raw = RawDefect(defectId="D1", title="Preview", description=(
        "仅在升级到 4.8.7 且启用双屏时复现\n"
        "操作步骤：切换信号源\n实际结果：预览黑屏\n预期结果：预览恢复"
    ))
    digest = distill_defect(raw)
    assert all((digest.observed, digest.expected, digest.steps))
    ticket = _ticket().model_copy(update={
        "sourceDocument": digest.sourceDocument, "observed": digest.observed,
        "expected": digest.expected, "steps": digest.steps,
    })
    prompt = _build_prompt(_req(ticket=ticket))
    assert prompt.count("仅在升级到 4.8.7 且启用双屏时复现") == 1
    assert "CURRENT ACCEPTANCE TARGET: 预览恢复" in prompt
    assert prompt.count("切换信号源") == 1
    assert prompt.count("预览黑屏") == 1
    assert "操作步骤：" not in prompt


def test_agent2_later_live_reference_survives_stale_prefix(tmp_path):
    facts = []
    for index in range(4):
        path = tmp_path / f"f{index}.py"
        snippet = f"value = {index}"
        path.write_text(snippet, encoding="utf-8")
        facts.append({"claim": snippet, "validity": "reference_verified", "reference": {
            "repoId": ".", "path": path.name, "snippet": snippet,
            "contentDigest": sha256(path.read_bytes()).hexdigest(),
        }})
        if index < 3:
            path.write_text(snippet + "  # changed", encoding="utf-8")
    packet = _select_investigation(_req(work_dir=str(tmp_path), investigation={"facts": facts}))
    assert [fact["path"] for fact in packet["verifiedReferences"]] == ["f3.py"]
    assert len(packet["unverifiedClaims"]) == 3


def test_prompt_catalog_retains_deferred_evidence_ids():
    from bugfix_platform.sdk.analyze_evidence import prompt_investigation

    refs = [{"evidenceId": f"a2:{index}", "path": f"stage{index}.py", "snippet": "x" * 2000}
            for index in range(5)]
    packet, deferred = prompt_investigation({"verifiedReferences": refs})
    all_refs = packet["verifiedReferences"]
    assert deferred
    assert [ref["evidenceId"] for ref in all_refs] == [ref["evidenceId"] for ref in refs]
    assert all_refs[4]["quotationAvailableById"] and "snippet" not in all_refs[4]
    assert len(refs[4]["snippet"]) == 2000


def test_same_file_new_quote_keeps_its_citation_when_another_candidate_is_removed(tmp_path):
    from bugfix_contracts.repair import Evidence, TaskContext
    from bugfix_platform.agents.analyst.attempt import _verify_current_code
    from bugfix_platform.agents.analyst.claims import bind_claims
    from bugfix_platform.sdk.analyze import _merge_with_routed

    old = "export const startup = 1;"
    new = "export const retry = 2;"
    (tmp_path / "preview.ts").write_text(f"{old}\n{new}\n", encoding="utf-8")
    reference = {
        "evidenceId": "a2:startup", "repoPath": ".", "path": "preview.ts", "claim": "Startup default",
        "snippet": old,
    }
    claims = [
        {"claimId": name, "statement": name, "status": "supported", "evidenceRefs": [ref]}
        for name, ref in (
            ("old", "a2:startup"), ("new", "candidate:2"), ("missing", "candidate:1"),
            ("ambiguous", "preview.ts"),
        )
    ]
    payload = _merge_with_routed({}, {
        "outcome": "plan_only",
        "localization": {"candidates": [
            {"path": "missing.ts", "snippet": "not present"},
            {"path": "preview.ts", "snippet": new, "source": "codegraph", "evidenceId": "a2:startup"},
        ]},
        "rootCause": {"claims": claims},
    }, work_dir=str(tmp_path), upstream={"a2:startup": reference})
    payload["defectId"] = "D1"
    candidates = payload["localization"]["candidates"]
    assert [(candidate["snippet"], candidate["source"]) for candidate in candidates] == [
        (new, "codegraph"), (old, "agent2"),
    ]
    ctx = TaskContext(defectId="D1", evidence=[
        Evidence(evidenceId="a2:startup", category="code_observation", validity="valid"),
    ])
    live = _verify_current_code(ctx, tmp_path, payload)
    bound = bind_claims(payload["rootCause"], live.evidence, candidates, "D1")
    assert [(claim["status"], claim["evidenceRefs"]) for claim in bound["claims"]] == [
        ("supported", ["a2:startup"]),
        ("supported", ["read-D1-1"]),
        ("unverified", ["removed-candidate:1"]),
        ("unverified", ["preview.ts"]),
    ]


def test_upstream_id_does_not_replace_a_quote_with_different_indentation():
    from bugfix_platform.sdk.analyze_evidence import bind_upstream_locations

    candidate = {"path": "preview.py", "snippet": "    commit()", "evidenceId": "a2:commit"}
    payload = {"outcome": "plan_only", "localization": {"candidates": [candidate]}}
    bind_upstream_locations(payload, {"a2:commit": {
        "evidenceId": "a2:commit", "path": "preview.py", "repoPath": ".", "snippet": "commit()",
    }})
    assert payload["localization"]["candidates"] == [{"path": "preview.py", "snippet": "    commit()"}]


def test_analysis_turn_offer_preserves_short_passes():
    from bugfix_platform.sdk.analyze import _analysis_turns

    req = _req()
    req.ticket = req.ticket.model_copy(update={"pool": "needs_info"})
    assert _analysis_turns(req) == 5
    req.previous_attempt = {"closingPass": True}
    assert _analysis_turns(req) == 2


def test_explicit_turn_budget_reaches_the_analysis_pass_even_when_applying_fix():
    """``apply_fix`` 曾把首轮分析写死 18 轮，显式 ``agent3_max_turns`` 被完全忽略。

    实测 7 张票全部撞 ``error_max_turns``：设 48 仍只给分析 18 轮，多出来的预算
    堆在池子里，分析一次都用不到。改码此后不占该预算，所以这里只剩「分析是否
    拿到所设轮次」一个约束。
    """
    from bugfix_platform.sdk.analyze import _analysis_turns
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    budget = TicketTurnBudget(configured_limit=48)
    req = _req(apply_fix=True, turn_budget=budget)
    assert _analysis_turns(req) == 48

    # 未显式设置时仍按默认 18 轮给首轮分析。
    default = _req(apply_fix=True, turn_budget=TicketTurnBudget())
    assert _analysis_turns(default) == 18


def test_focus_precedes_background_and_preserves_alternative_candidates():
    packet = {
        "candidates": [{"path": "unrelated.vue", "symbol": "lookup"}],
        "verifiedReferences": [{"evidenceId": "e-1", "path": "shared.ts", "snippet": "lookup(id)"}],
        "nextChecks": ["check the callback", "check the callback"],
        "openQuestions": ["which caller?"],
    }
    prompt = _build_prompt(_req(), investigation=packet)
    assert prompt.count("check the callback") == 1
    assert prompt.index("which caller?") < prompt.index("sourceDocument:")
    assert prompt.index("e-1") < prompt.index("unrelated.vue")
    assert "widen the search" in _SYSTEM_PROMPT
    assert len(packet["nextChecks"]) == 2


def test_repeated_handoff_guidance_and_checks_are_compacted():
    packet = {"gap": "trace callback", "nextChecks": ["trace callback", "check timeout"],
              "openQuestions": ["trace callback"], "observedScopes": ["a.py"]}
    text = _build_prompt(_req(investigation_packet=packet,
                             routed={"localization": {"notes": "trace callback"}}))
    assert text.count("trace callback") == 1
    assert "check timeout" in text and "a.py" in text
    assert packet["nextChecks"] == ["trace callback", "check timeout"]
    assert "StructuredOutput" in _SYSTEM_PROMPT
    assert "verification or follow_up" in _SYSTEM_PROMPT
    assert "suggestedVerify.commands" not in _SYSTEM_PROMPT
