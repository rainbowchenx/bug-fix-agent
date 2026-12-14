"""entryPoints 形状容错 + 共享字段丢内容必须记为 partial。

回归来源：hcp 2026-12-14（`.bugfix-runs/20261214T020914Z-8450`）。模型把
``architecture.entryPoints`` 写成 9 个 ``{path, role, notes}`` 对象，解析层逐个判
``bad_string_element`` 丢掉，合并层又用空 list 覆盖掉 baseline，最终
``code-knowledge.partial`` 仍是 false —— 产物与 attempt 层（parse-result / manifest /
progress 都写 partial）互相矛盾。
"""

from __future__ import annotations

from bugfix_contracts import CodeKnowledge, validate_code_knowledge
from bugfix_contracts.code_knowledge import ParseIssue
from bugfix_platform.agents.cartographer.handoff import _merge_enrichment, _shared_content_loss
from bugfix_platform.agents.cartographer.match_payload import GroupParseResult, _normalize_shared


def _baseline(entry_points: list[str] | None = None) -> CodeKnowledge:
    return CodeKnowledge.model_validate({
        "schemaVersion": "0.4.0",
        "productLine": "hc",
        "workDir": ".",
        "generatedAt": "2026-01-01T00:00:00Z",
        "cartographyProfile": "micro_frontend",
        "architecture": {
            "summary": "baseline",
            "entryPoints": entry_points if entry_points is not None else ["src/main.js"],
            "modules": [],
        },
    })


def _issues(reason: str, action: str = "isolate", path: str = "r.architecture.entryPoints[0]") -> list[ParseIssue]:
    return [ParseIssue(fieldPath=path, reason=reason, action=action, rawRef=path)]


# --- 解析层：对象入口收敛成路径 ----------------------------------------------


def test_entry_point_objects_are_coerced_to_paths():
    issues: list[ParseIssue] = []
    shared = _normalize_shared(
        {
            "architecture": {
                "entryPoints": [
                    {"path": "src/index.html", "role": "host_page", "notes": "唯一挂载点 #body"},
                    "src/main.js",
                ]
            }
        },
        issues,
        "r",
    )

    assert shared["architecture"]["entryPoints"] == ["src/index.html", "src/main.js"]
    coerced = [i for i in issues if i.reason == "entry_point_coerced"]
    assert [i.action for i in coerced] == ["coerce"]
    assert not [i for i in issues if i.reason == "bad_string_element"]


def test_entry_point_without_usable_path_is_still_isolated():
    issues: list[ParseIssue] = []
    shared = _normalize_shared(
        {"architecture": {"entryPoints": [{"role": "host_page"}, 3, "   "]}},
        issues,
        "r",
    )

    assert shared["architecture"]["entryPoints"] == []
    assert [i.reason for i in issues] == ["bad_string_element"] * 3
    assert {i.action for i in issues} == {"isolate"}


def test_other_string_lists_stay_strict():
    """容错只给 entryPoints；secondaryHints 等仍然拒绝非字符串元素。"""
    issues: list[ParseIssue] = []
    shared = _normalize_shared({"secondaryHints": [{"path": "src/index.html"}]}, issues, "r")

    assert shared["secondaryHints"] == []
    assert [i.reason for i in issues] == ["bad_string_element"]


def test_entry_points_must_still_be_a_list():
    issues: list[ParseIssue] = []
    shared = _normalize_shared({"architecture": {"entryPoints": "src/index.html"}}, issues, "r")

    assert shared["architecture"]["entryPoints"] == []
    assert [i.reason for i in issues] == ["bad_type"]


# --- 合并层：空 list 不能清空 baseline ----------------------------------------


def test_empty_entry_points_do_not_wipe_baseline():
    merged = _merge_enrichment(
        _baseline(["src/main.js", "src/index.html"]),
        {"architecture": {"entryPoints": []}},
        tickets=[],
        group=GroupParseResult(shared={"architecture": {"entryPoints": []}}),
    )

    assert merged["architecture"]["entryPoints"] == ["src/main.js", "src/index.html"]


def test_non_empty_entry_points_still_override_baseline():
    merged = _merge_enrichment(
        _baseline(["src/main.js"]),
        {"architecture": {"entryPoints": ["src/root-application.js"]}},
        tickets=[],
        group=GroupParseResult(shared={"architecture": {"entryPoints": ["src/root-application.js"]}}),
    )

    assert merged["architecture"]["entryPoints"] == ["src/root-application.js"]


# --- 内容丢失必须让最终 knowledge 记为 partial --------------------------------


def test_shared_content_loss_only_counts_isolate_on_shared_fields():
    assert _shared_content_loss(_issues("bad_string_element")) == [
        "r.architecture.entryPoints[0]:bad_string_element"
    ]
    # record / coerce 不丢内容
    assert _shared_content_loss(_issues("entry_point_coerced", "coerce")) == []
    assert _shared_content_loss(_issues("unknown_field", "record")) == []
    # 票级字段的 isolate 不算仓图内容丢失
    assert _shared_content_loss(
        _issues("bad_reference", "isolate", "r.defectCodeMatches[0].candidates[1].path")
    ) == []
    # rawRef 前缀（``file#...``）在记录里被去掉，只留字段路径
    assert _shared_content_loss(
        _issues("bad_string_element", "isolate", "repair.json#parse_candidates[0].objects[0].verifyCommands[1]")
    ) == ["parse_candidates[0].objects[0].verifyCommands[1]:bad_string_element"]


def test_merge_records_content_loss_and_keeps_baseline_loss():
    baseline = _baseline().model_copy(update={"contentLoss": ["old.architecture.modules[2]:bad_module"]})
    merged = _merge_enrichment(
        baseline,
        {},
        tickets=[],
        group=GroupParseResult(
            shared={},
            issues=_issues("invalid_verify_command", "isolate", "r.verifyCommands[1]"),
        ),
    )

    assert merged["contentLoss"] == [
        "old.architecture.modules[2]:bad_module",
        "r.verifyCommands[1]:invalid_verify_command",
    ]
    knowledge = validate_code_knowledge(merged)
    assert knowledge.contentLoss == merged["contentLoss"]


def test_merge_without_issues_keeps_content_loss_empty():
    merged = _merge_enrichment(_baseline(), {}, tickets=[], group=GroupParseResult(shared={}))

    assert merged.get("contentLoss") in (None, [])
    assert validate_code_knowledge(merged).contentLoss == []


def test_old_artifact_without_content_loss_still_validates():
    knowledge = validate_code_knowledge({
        "schemaVersion": "0.4.0",
        "productLine": "hc",
        "workDir": ".",
        "generatedAt": "2026-01-01T00:00:00Z",
        "partial": False,
    })

    assert knowledge.contentLoss == []
    assert knowledge.partial is False


# --- 提示词：入口必须是路径字符串 --------------------------------------------


def test_prompts_state_entry_points_are_path_strings():
    from bugfix_platform.sdk.cartography import _MAP_SYSTEM_PROMPT, _SYSTEM_PROMPT

    assert "entryPoints is an array of repo-relative path strings" in _MAP_SYSTEM_PROMPT
    assert "entryPoints (array of repo-relative path strings)" in _SYSTEM_PROMPT


# --- 端到端：丢内容时产物 partial 必须与 attempt 层一致 ------------------------


def _empty_batch():
    from bugfix_contracts import DefectBatch

    return DefectBatch.model_validate({
        "schemaVersion": "0.5.0",
        "productLine": "hc",
        "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z",
        "funnel": {"total": 0, "strict": 0},
        "tickets": [],
    })


def test_content_loss_forces_partial_and_matches_stop_reason(monkeypatch, tmp_path):
    """模型自述 partial=false，但共享字段被 isolate → 产物必须 partial，stop_reason 同步。"""
    from bugfix_platform.agents.cartographer import handoff
    from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResponse

    monkeypatch.setattr(handoff, "has_credentials", lambda: True)
    monkeypatch.setattr(
        handoff,
        "query_cartography",
        lambda req, create_recorder=None: CartographyResponse(
            parsed={
                "architecture": {
                    "summary": "s",
                    "entryPoints": ["src/main.js"],
                    "modules": [{"path": "src/x.js"}],  # 缺 id -> bad_module（isolate）
                },
                "partial": False,
                "defectCodeMatches": [],
            },
            terminal="completed",
            turns=3,
            cost=0.1,
        ),
    )

    result = handoff.run_claude_cartography(CartographyRequest(
        work_dir=str(tmp_path),
        defect_batch=_empty_batch(),
        baseline=_baseline(),
        map_only=True,
    ))

    assert result.knowledge.contentLoss, "共享字段被 isolate 必须留下记录"
    assert result.knowledge.partial is True
    assert result.stop_reason == "partial"


def test_no_content_loss_keeps_model_partial(monkeypatch, tmp_path):
    """没有丢内容时，partial 仍由模型自述决定（不改变正常流程）。"""
    from bugfix_platform.agents.cartographer import handoff
    from bugfix_platform.sdk.cartography import CartographyRequest, CartographyResponse

    monkeypatch.setattr(handoff, "has_credentials", lambda: True)
    monkeypatch.setattr(
        handoff,
        "query_cartography",
        lambda req, create_recorder=None: CartographyResponse(
            parsed={
                "architecture": {
                    "summary": "s",
                    "entryPoints": ["src/main.js"],
                    "modules": [{"id": "m1", "path": "src/x.js"}],
                },
                "partial": False,
                "defectCodeMatches": [],
            },
            terminal="completed",
            turns=3,
            cost=0.1,
        ),
    )

    result = handoff.run_claude_cartography(CartographyRequest(
        work_dir=str(tmp_path),
        defect_batch=_empty_batch(),
        baseline=_baseline(),
        map_only=True,
    ))

    assert result.knowledge.contentLoss == []
    assert result.knowledge.partial is False
    assert result.stop_reason == "completed"
