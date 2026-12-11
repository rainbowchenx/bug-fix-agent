"""票面截图进入 Agent-2 定位与 Agent-3 分析。

截图由 Agent-1 ``fetch-attachments`` 落到 ``work_dir/.bugfix-runs/attachments/``。
模型能不能看图事先不知道：先给图，报「不支持图像」时去图重跑，并在本次运行内记住。
"""

import json

import pytest

from bugfix_platform.sdk import screenshots

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16


@pytest.fixture(autouse=True)
def fresh_modality(monkeypatch):
    monkeypatch.setattr(screenshots, "_text_only", set())
    monkeypatch.delenv("BUGFIX_MODEL_MODALITIES", raising=False)
    monkeypatch.setenv("ANTHROPIC_MODEL", "model-a")


def _shot(work, name="01-aaaa.png", defect="0"):
    path = work / ".bugfix-runs" / "attachments" / defect / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG)
    return path.relative_to(work).as_posix()


def _image_rejected(**extra):
    from claude_agent_sdk import ResultMessage

    return ResultMessage(
        subtype="error_during_execution", duration_ms=1, duration_api_ms=1, is_error=True,
        num_turns=1, session_id="s", errors=["400 image input is not supported by this model"], **extra,
    )


# --- 选图与「能不能看图」 ---------------------------------------------------------


def test_only_local_images_are_offered_and_capped(tmp_path):
    refs = [_shot(tmp_path, f"0{i}-aaaa.png") for i in range(1, 5)]
    (tmp_path / "notes.txt").write_text("not an image", encoding="utf-8")
    offered = screenshots.ticket_screenshots(
        tmp_path, ["https://irdms/a.png", ".bugfix-runs/attachments/0/missing.png", "notes.txt", *refs],
    )
    assert offered == refs[: screenshots.MAX_SCREENSHOTS_PER_TICKET]


def test_text_only_is_remembered_per_model(monkeypatch):
    assert screenshots.images_allowed()
    assert screenshots.mark_text_only() is True
    assert screenshots.mark_text_only() is False
    assert not screenshots.images_allowed()
    monkeypatch.setenv("ANTHROPIC_MODEL", "model-b")
    assert screenshots.images_allowed()


def test_declared_modalities_are_respected(monkeypatch):
    monkeypatch.setenv("BUGFIX_MODEL_MODALITIES", "text")
    assert not screenshots.images_allowed()
    monkeypatch.setenv("BUGFIX_MODEL_MODALITIES", "text,image")
    assert screenshots.images_allowed()


def test_clues_without_a_screenshot_read_are_dropped():
    from bugfix_contracts.code_knowledge import DefectCodeMatch

    matches = [
        DefectCodeMatch(defectId="A", screenshotClues=["a.png: 导出按钮置灰"]),
        DefectCodeMatch(defectId="B", screenshotClues=["b.png: 提示「网络异常」"]),
    ]
    kept = screenshots.drop_unread_clues(matches, {"A": ["a.png"], "B": ["b.png"]}, {"a.png"})
    assert [m.screenshotClues for m in kept] == [["a.png: 导出按钮置灰"], []]


# --- Agent-2 ----------------------------------------------------------------------


def _cartography_req(tmp_path, refs):
    from tests.platform.test_investigation_batches import request

    req = request(tmp_path, 1)
    ticket = req.defect_batch.tickets[0].model_copy(update={"attachmentRefs": refs})
    req.defect_batch = req.defect_batch.model_copy(update={"tickets": [ticket]})
    return req


def _prompt_tickets(prompt):
    return json.loads(prompt.split("matchPoolTickets: ", 1)[1].split("\n", 1)[0])


def test_agent2_prompt_offers_screenshots_until_the_model_is_text_only(tmp_path):
    from bugfix_platform.sdk.cartography import _SYSTEM_PROMPT, _build_prompt

    ref = _shot(tmp_path)
    req = _cartography_req(tmp_path, [ref])
    assert _prompt_tickets(_build_prompt(req))[0]["screenshots"] == [ref]
    assert "screenshotClues" in _SYSTEM_PROMPT
    screenshots.mark_text_only()
    assert "screenshots" not in _prompt_tickets(_build_prompt(req))[0]


def test_agent2_keeps_screenshot_clues_from_the_model():
    from bugfix_platform.agents.cartographer.match_payload import normalize_sdk_match

    parsed = normalize_sdk_match(
        {"defectId": "0", "screenshotClues": ["01.png: 列表为空"], "searchedScopes": ["src"]},
        requested_ids={"0"}, raw_ref="r",
    )
    assert parsed.accepted.screenshotClues == ["01.png: 列表为空"]
    assert not [issue for issue in parsed.issues if issue.reason == "unknown_field"]


def test_agent2_retries_the_group_without_screenshots_when_images_are_rejected(tmp_path, monkeypatch):
    from claude_agent_sdk import ResultMessage
    import claude_agent_sdk
    from bugfix_platform.sdk.cartography import query_cartography

    ref = _shot(tmp_path)
    req = _cartography_req(tmp_path, [ref])
    seen = []

    async def query(*, prompt, options):
        seen.append((prompt, options.max_turns))
        if len(seen) == 1:
            yield _image_rejected()
            return
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
            session_id="s2", structured_output={"defectCodeMatches": [{"defectId": "0"}]},
        )

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    result = query_cartography(req)

    assert result.error is None and result.parsed is not None
    assert len(seen) == 2
    assert ref in seen[0][0] and ref not in seen[1][0]
    assert seen[0][1] == seen[1][1] + 1, "each offered screenshot adds one turn"
    assert not screenshots.images_allowed()
    assert "screenshots skipped" in (result.note or "")


# --- Agent-3 ----------------------------------------------------------------------


def _analyze_req(tmp_path, refs, **extra):
    from bugfix_platform.sdk.analyze import AnalyzeRequest
    from tests.platform.test_analyze_sdk import _sdk_routed, _sdk_ticket

    ticket = _sdk_ticket().model_copy(update={"attachmentRefs": refs})
    return AnalyzeRequest(str(tmp_path), ticket, _sdk_routed(), **extra)


def test_agent3_prompt_requires_reading_screenshots(tmp_path):
    from bugfix_platform.sdk.analyze import _SYSTEM_PROMPT, _build_prompt

    ref = _shot(tmp_path, defect="D1")
    prompt = _build_prompt(_analyze_req(tmp_path, [ref]))
    assert f"screenshots: {json.dumps([ref])}" in prompt
    assert "screenshot" in _SYSTEM_PROMPT and "localization.notes" in _SYSTEM_PROMPT
    screenshots.mark_text_only()
    assert "screenshots: []" in _build_prompt(_analyze_req(tmp_path, [ref]))


def test_batch_worktree_analysis_still_finds_source_screenshots(tmp_path):
    from bugfix_platform.agents.analyst.attempt import _with_local_attachments
    from tests.platform.test_analyze_sdk import _sdk_ticket

    source, checkout = tmp_path / "src", tmp_path / "worktree"
    checkout.mkdir()
    ref = _shot(source, defect="D1")
    ticket = _sdk_ticket().model_copy(update={"attachmentRefs": [ref, "https://irdms/b.png"]})

    moved = _with_local_attachments(ticket, source, checkout)
    assert moved.attachmentRefs == [str(source / ref), "https://irdms/b.png"]
    assert screenshots.ticket_screenshots(checkout, moved.attachmentRefs) == [str(source / ref)]
    assert _with_local_attachments(ticket, source, source) is ticket


def test_agent3_sees_agent2_screenshot_clues(tmp_path):
    from bugfix_platform.sdk.analyze_evidence import select_investigation

    packet = select_investigation(str(tmp_path), {"screenshotClues": ["01.png: 列表为空"]}, {})
    assert packet["screenshotClues"] == ["01.png: 列表为空"]


def test_agent3_retries_without_screenshots_when_images_are_rejected(tmp_path, monkeypatch):
    from claude_agent_sdk import ResultMessage
    from bugfix_platform.sdk.analyze import run_claude_analyze
    from tests.platform.test_analyze_sdk import _install_fake_sdk, _sdk_routed

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    ref = _shot(tmp_path, defect="D1")
    prompts = []

    async def query(*, prompt, options):
        prompts.append(prompt)
        if len(prompts) == 1:
            yield _image_rejected()
            return
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=2, session_id="s2", structured_output=_sdk_routed(),
        )

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = run_claude_analyze(_analyze_req(tmp_path, [ref]))

    assert result.ok and result.payload["outcome"] != "other_blocked"
    assert len(prompts) == 2
    assert f"screenshots: {json.dumps([ref])}" in prompts[0]
    assert "screenshots: []" in prompts[1]
    assert "screenshots skipped" in result.detail
    assert not screenshots.images_allowed()
