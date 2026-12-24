from bugfix_platform.agents.analyst.claims import normalize_root

def test_unobserved_assumption_not_promoted_by_valid_quote():
    root=normalize_root({'summary':'candidate','questions':[{'id':'q','kind':'verification','reason':'need device logs'}],
      'claims':[{'claimId':'c','statement':'init resets device red','role':'conclusion','status':'supported','evidenceRefs':['candidate:1'],'assumptions':['device returns red after init']}]})
    assert root['claims'][0]['status']=='conditional'
    assert root['openQuestions']==['need device logs']

def test_static_supported_claim_can_remain_supported():
    root=normalize_root({'claims':[{'claimId':'c','statement':'arguments reversed','role':'fact','status':'supported','evidenceRefs':['candidate:1']}]})
    assert root['claims'][0]['status']=='supported'


def test_missing_claims_not_silently_defaulted_before_sdk_gate():
    from bugfix_platform.sdk.analyze import parse_analyze_payload
    assert 'claims' not in parse_analyze_payload({'rootCause':{'summary':'incomplete','questions':[]}})['rootCause']


def test_forged_claim_reference_not_supported():
    from bugfix_platform.sdk.analyze import parse_analyze_payload
    parsed=parse_analyze_payload({'rootCause':{'summary':'definitely fixed','questions':[],
        'claims':[{'claimId':'c','statement':'cause','role':'conclusion','status':'supported','evidenceRefs':['nonexistent']}]}})
    assert parsed['rootCause']['claims'][0]['status']=='unverified'
    assert parsed['rootCause']['summary'].startswith('[Conditional')


def test_reference_must_resolve_to_current_valid_code():
    from bugfix_platform.agents.analyst.claims import bind_claims
    from bugfix_contracts.repair import Evidence
    root={'summary':'swap args','claims':[{'claimId':'c','statement':'args reversed','role':'conclusion','status':'supported','evidenceRefs':['candidate:1']}]}
    evidence=[Evidence(evidenceId='read-D-1',category='code_observation',validity='valid')]
    assert bind_claims(root,evidence,[{'path':'a.ts'}],'D')['claims'][0]['status']=='supported'
    assert bind_claims(root,evidence,[{'path':'a.ts'}],'D',drifted=True)['claims'][0]['status']=='unverified'
    assert bind_claims(root,[],[{'path':'a.ts'}],'D')['claims'][0]['status']=='unverified'



def test_analysis_output_schema_is_small_and_self_consistent():
    """模型侧 schema 只留它该产出的字段，且引用全部可解析。"""
    from bugfix_platform.sdk.analyze import analysis_output_schema

    schema = analysis_output_schema("BGCM2026091602416")
    props = schema["properties"]
    # 程序填充的字段不能出现在模型 schema 里
    for filled in ("attemptId", "baselineShas", "repairShas", "patch", "analysisUsage", "ticket"):
        assert filled not in props
    assert props["defectId"]["const"] == "BGCM2026091602416"
    assert schema["required"] == ["defectId", "outcome", "rootCause"]

    refs: set[str] = set()

    def collect(node):
        if isinstance(node, dict):
            if isinstance(node.get("$ref"), str):
                refs.add(node["$ref"].rsplit("/", 1)[-1])
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(props)
    # $defs 互相引用也要能落到
    while True:
        before = len(refs)
        for name in list(refs):
            if name in schema["$defs"]:
                collect(schema["$defs"][name])
        if len(refs) == before:
            break
    assert all(name in schema["$defs"] for name in refs)
    # 剪枝后应该明显小于完整契约（12 KB）
    import json
    assert len(json.dumps(schema, ensure_ascii=False)) < 8000


def test_schema_constrains_ruled_out_to_strings():
    """ruledOut 写成对象在生成阶段就会被 schema 拒绝，不需要事后穷举。"""
    from bugfix_platform.sdk.analyze import analysis_output_schema

    schema = analysis_output_schema("D1")
    ruled = schema["$defs"]["RootCause"]["properties"]["ruledOut"]
    assert ruled["type"] == "array"
    assert ruled["items"] == {"type": "string"}


def test_analysis_schema_requires_claims_even_when_questions_are_optional():
    from bugfix_platform.sdk.analyze import analysis_output_schema

    root = analysis_output_schema("D1")["$defs"]["RootCause"]
    assert "claims" in root["required"]
    assert root["properties"]["claims"]["type"] == "array"
    assert "questions" not in root["required"]


def test_missing_claims_repair_only_accepts_empty_arrays():
    from bugfix_platform.sdk.analyze_validate import _quality_errors, repair_weakened

    before = {"rootCause": {"summary": "partial"}}
    errors = _quality_errors(before["rootCause"])
    root = {"summary": "partial", "claims": [], "questions": []}
    assert not repair_weakened(before, {"rootCause": root}, errors)
    claim = {"claimId": "c", "statement": "added", "status": "supported"}
    assert repair_weakened(before, {"rootCause": dict(root, claims=[claim])}, errors)
    for empty in (None, []):
        original = {"rootCause": {"summary": "partial", "questions": empty}}
        assert not repair_weakened(original, {"rootCause": {"summary": "partial", "claims": []}}, errors)
    before["rootCause"]["questions"] = [{"kind": "blocking", "reason": "missing input"}]
    assert repair_weakened(before, {"rootCause": root}, errors)


def test_schema_allows_null_questions_like_the_contract_does():
    """``questions`` 契约是 ``list | None``，schema 必须同样放行 null。

    放宽的不是校验而是对齐：模型没有未决问题时返回 ``null`` 是合规输出，
    早先的代码要求必须是 list，把 2514 那份完整分析判成了 incomplete。
    """
    from bugfix_contracts.analysis_report import RootCause
    from bugfix_platform.sdk.analyze import analysis_output_schema

    assert RootCause(claims=[], questions=None).questions is None

    questions = analysis_output_schema("D1")["$defs"]["RootCause"]["properties"]["questions"]
    assert questions["anyOf"][-1] == {"type": "null"}


def test_schema_and_contract_accept_a_bare_string_for_string_lists():
    """模型把单元素列表写成裸字符串时，CLI schema 与契约都要放行并归一成列表。

    2026-12-08 实测：4 次补救全部因为 ``claims[].assumptions: must be array`` 被
    StructuredOutput 拒收，其中 11426 整份分析丢失。
    """
    from bugfix_contracts.repair import Claim, Question
    from bugfix_platform.sdk.analyze import analysis_output_schema

    schema = analysis_output_schema("D1")
    for name, field in (("Claim", "assumptions"), ("Claim", "evidenceRefs"),
                        ("Question", "newEvidenceRefs"), ("Question", "relatedClaimIds")):
        variants = schema["$defs"][name]["properties"][field]["anyOf"]
        assert {"type": "string"} in variants, (name, field)
        assert {"type": "array", "items": {"type": "string"}} in variants, (name, field)

    claim = Claim(claimId="c", statement="s", assumptions="device returns red", evidenceRefs="candidate:1")
    assert claim.assumptions == ["device returns red"]
    assert claim.evidenceRefs == ["candidate:1"]
    question = Question(id="q", kind="verification", reason="r", newEvidenceRefs="candidate:2", relatedClaimIds="c")
    assert question.newEvidenceRefs == ["candidate:2"]
    assert question.relatedClaimIds == ["c"]
    assert Claim(claimId="c", statement="s", assumptions="  ").assumptions == []
    # 完整解析路径：字符串不再被判成「JSON 合法但不合契约」。
    root = normalize_root({"summary": "s", "claims": [
        {"claimId": "c", "statement": "s", "role": "fact", "status": "supported",
         "evidenceRefs": "candidate:1", "assumptions": "assumed"},
    ]})
    assert root["claims"][0]["assumptions"] == ["assumed"]
    assert root["claims"][0]["evidenceRefs"] == ["candidate:1"]


def test_native_analysis_only_requests_regression_steps():
    from bugfix_contracts.analysis_report import SuggestedVerify
    from bugfix_platform.sdk.analyze import analysis_output_schema
    schema = analysis_output_schema("D1")["$defs"]
    assert set(schema["SuggestedVerify"]["properties"]) == {"steps", "behavior"}
    assert "openQuestions" not in schema["RootCause"]["properties"]
    assert SuggestedVerify(commands=[{"cmd": "legacy"}]).commands == [{"cmd": "legacy"}]
