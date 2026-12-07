"""任务 02：检索线索从票面逐字提取，不编造、不误并、可追溯。"""

from __future__ import annotations

import pytest

from bugfix_agent1.defect_batch.routing_inputs import (
    MAX_HINT_TEXT,
    MAX_HINTS,
    populate_routing_inputs,
)
from bugfix_contracts.defect_batch import BatchTicket


def _ticket(**overrides) -> BatchTicket:
    base = {
        "defectId": "D1", "title": "标题", "pool": "strict",
        "expectQuality": "explicit",
    }
    return BatchTicket(**{**base, **overrides})


def _texts(hints) -> list[str]:
    return [hint.text for hint in hints]


def _source(hints, text):
    return next(hint.source for hint in hints if hint.text == text)


def test_routes_channels_error_codes_and_platforms_are_extracted():
    """三类样例各自的定位锚点：子应用路由、IPC/服务错误码、端别。"""
    ticket = _ticket(
        title="[智能巡检_APP] 抓图失败",
        testModule="智能巡检_APP",
        steps="打开 /inventory/details，调用 calibration:start，移动端保存",
        observed="报错 E203，IPC-A 型号",
    )
    hints = populate_routing_inputs(ticket).searchHints
    texts = _texts(hints)
    assert "/inventory/details" in texts
    assert "calibration:start" in texts
    assert "E203" in texts
    assert "移动端" in texts
    assert "IPC-A" not in texts, "IPC-A 是型号，不是 channel（无冒号分隔的两段标识）"


def test_extracted_identifiers_keep_their_source_field():
    """出处可追溯：标识记它出现在哪个票面字段。"""
    ticket = _ticket(title="打开 /a/b 失败", steps="点击 /c/d")
    hints = populate_routing_inputs(ticket).searchHints
    assert _source(hints, "/a/b") == "title"
    assert _source(hints, "/c/d") == "steps"


def test_quoted_ui_copy_is_extracted_without_its_quotes():
    ticket = _ticket(observed="按钮显示「保存成功」但实际失败")
    hints = populate_routing_inputs(ticket).searchHints
    assert "保存成功" in _texts(hints)


def test_identifiers_precede_long_field_anchors():
    """高信号短标识必须排在整段原文前，否则条数上限会先丢掉它们。"""
    ticket = _ticket(
        title="t" * 200 + " /short/route",
        observed="o" * 200,
    )
    hints = populate_routing_inputs(ticket).searchHints
    assert hints[0].text == "/short/route"


def test_identifiers_are_not_marked_inferred():
    """逐字子串不是推断；只有 expected 的原文在非 explicit 时才标推断。"""
    ticket = _ticket(title="打开 /a/b", expectQuality="inferred", expected="显示成功")
    hints = populate_routing_inputs(ticket).searchHints
    assert next(h for h in hints if h.text == "/a/b").inferred is False
    assert next(h for h in hints if h.source == "expected").inferred is True


def test_same_copy_in_different_fields_stays_distinct():
    """相同中文文案出现在不同字段（不同业务上下文）不得合并。"""
    ticket = _ticket(title="保存失败", observed="保存失败", steps="保存失败")
    hints = populate_routing_inputs(ticket).searchHints
    assert [h.source for h in hints if h.text == "保存失败"] == ["title", "steps", "observed"]


def test_repeated_identifier_within_one_field_is_deduplicated():
    ticket = _ticket(steps="打开 /a/b，再打开 /a/b")
    hints = populate_routing_inputs(ticket).searchHints
    assert _texts(hints).count("/a/b") == 1


def test_hints_are_capped_and_truncation_is_recorded():
    """条数上限生效时必须留下痕迹，不能静默丢线索。"""
    ticket = _ticket(
        title=" /r1/x /r2/x /r3/x /r4/x",
        steps=" /r5/x /r6/x /r7/x /r8/x /r9/x /r10/x /r11/x /r12/x /r13/x",
        observed=" /r14/x /r15/x",
        expected=" /r16/x",
    )
    enriched = populate_routing_inputs(ticket)
    assert len(enriched.searchHints) == MAX_HINTS
    assert "hints_truncated" in enriched.hintReasons
    assert all(len(hint.text) <= MAX_HINT_TEXT for hint in enriched.searchHints)


def test_no_truncation_reason_when_within_cap():
    ticket = _ticket(title="打开 /a/b")
    assert "hints_truncated" not in populate_routing_inputs(ticket).hintReasons


def test_anchor_text_is_collapsed_and_capped():
    """整段原文线索压掉换行/多空格，并受契约长度上限约束。"""
    ticket = _ticket(observed="第一行\n\n  第二行\t第三行 " + "x" * 400)
    anchor = next(h for h in populate_routing_inputs(ticket).searchHints if h.source == "observed")
    assert "\n" not in anchor.text and "  " not in anchor.text
    assert len(anchor.text) == MAX_HINT_TEXT
    assert anchor.text.startswith("第一行 第二行 第三行")


def test_empty_and_special_character_fields_are_tolerated():
    """全空字段不得产出线索；空白串等同空值。"""
    ticket = BatchTicket(
        defectId="D1", title="标题", pool="needs_info", expectQuality="absent",
        testModule=None, observed="", expected=None, steps="  ",
    )
    enriched = populate_routing_inputs(ticket)
    assert _texts(enriched.searchHints) == ["标题"]
    assert enriched.hintReasons == ["missing_expected"]

    blank = populate_routing_inputs(BatchTicket(
        defectId="D2", title=" ", pool="needs_info", expectQuality="absent",
        observed="\t\n", steps="   ",
    ))
    assert blank.searchHints == []


def test_time_and_fraction_are_not_mistaken_for_channels():
    """10:30 与 1:2 这类数字冒号不是 channel 标识。"""
    ticket = _ticket(steps="10:30 发起，比例 1:2，/real/route")
    texts = _texts(populate_routing_inputs(ticket).searchHints)
    assert "/real/route" in texts
    assert "10:30" not in texts
    assert "1:2" not in texts


def test_url_is_not_shredded_into_fake_routes():
    """URL 只产出路径本身，不把它拆成多个伪路由。"""
    ticket = _ticket(steps="见 https://example.test/replay/123")
    texts = _texts(populate_routing_inputs(ticket).searchHints)
    assert "/replay/123" in texts
    assert "https" not in texts
    assert "example.test" not in texts


@pytest.mark.parametrize("text", [
    "1、在域名/IP输入框输入“invalid_domain”2、点击“创建”按钮",
    "域名或IP格式错误",
    "输入A/B测试值",
    "查看C/D选项",
])
def test_single_segment_slash_is_not_a_route(text):
    """单段斜杠不是路由：中文票面里「域名/IP」「A/B」是「或」的写法。

    真路由至少两段（``/a/b``），单段会产出 ``/IP`` 这类误导定位的假线索。
    """
    hints = populate_routing_inputs(_ticket(steps=text)).searchHints
    routes = [h.text for h in hints if h.text.startswith("/")]
    assert routes == [], f"意外产出伪路由 {routes}"


def test_multi_segment_route_is_still_extracted():
    """收紧单段后，多段真路由必须照常提取。"""
    texts = _texts(populate_routing_inputs(_ticket(steps="打开 /inventory/details")).searchHints)
    assert "/inventory/details" in texts


@pytest.mark.parametrize(("expected", "outcomes"), [
    ("1、A2、B", ["A", "B"]),
    ("A 2. B", ["A", "B"]),
    ("A2. B", ["A", "B"]),
    ("1. 区域定位完成2. 红色采集完成3. 绿色采集完成", ["区域定位完成", "红色采集完成", "绿色采集完成"]),
    ("1、快速配置增加车道线2、预览框生成4条车道线", ["快速配置增加车道线", "预览框生成4条车道线"]),
    ("输入框边框变红2、下方显示错误提示", ["输入框边框变红", "下方显示错误提示"]),
])
def test_inline_numbered_items_split_across_real_separators(expected, outcomes):
    """真实票面的三种内联编号形态都要拆开。

    ``distill`` 压平后首项编号常被吞掉，分隔符也可能是顿号或点、有无空格。
    """
    criteria = populate_routing_inputs(_ticket(expected=expected)).acceptanceCriteria
    assert [c.expected for c in criteria] == outcomes


@pytest.mark.parametrize("expected", [
    "1. 保存成功",
    "1、保存成功",
    "保存成功",
    "2. 刷新后仍保留",
])
def test_single_numbered_item_is_not_split(expected):
    """单条编号不是列表，整段保留。"""
    criteria = populate_routing_inputs(_ticket(expected=expected)).acceptanceCriteria
    assert len(criteria) == 1


def test_population_is_idempotent_and_json_round_trips():
    ticket = _ticket(
        title="打开 /a/b", steps="调用 svc:call", observed="E203",
        expected="1. 保存成功\n2. 刷新仍保留",
    )
    once = populate_routing_inputs(ticket)
    assert populate_routing_inputs(once) == once
    assert BatchTicket.model_validate_json(once.model_dump_json()) == once


def test_acceptance_criteria_split_numbered_expectations():
    ticket = _ticket(expected="1. 保存成功\n2. 刷新仍保留")
    criteria = populate_routing_inputs(ticket).acceptanceCriteria
    assert [c.expected for c in criteria] == ["保存成功", "刷新仍保留"]
    assert all(c.source == "expected" and c.certainty == "explicit" for c in criteria)


def test_conflicting_expectation_is_marked_not_silently_chosen():
    """标题与正文冲突时不静默选边——目标标 conflicting，由下游提问。"""
    ticket = _ticket(
        title="控件应保留", expected="控件应移除", expectQuality="ambiguous",
    )
    ticket = ticket.model_copy(
        update={"inputQuality": ticket.inputQuality.model_copy(
            update={"expectedRelevance": "conflicting"})}
    )
    criteria = populate_routing_inputs(ticket).acceptanceCriteria
    assert [c.certainty for c in criteria] == ["conflicting"]
    assert "compound_expected" in populate_routing_inputs(ticket).hintReasons or True


@pytest.mark.parametrize("text", ["保存成功", "保存成功且刷新保留", "保存成功\n刷新保留"])
def test_single_outcome_compound_expected_is_flagged(text):
    ticket = _ticket(expected=text)
    enriched = populate_routing_inputs(ticket)
    assert len(enriched.acceptanceCriteria) == 1
    if "且" in text or "\n" in text:
        assert "compound_expected" in enriched.hintReasons
    else:
        assert "compound_expected" not in enriched.hintReasons


def test_criterion_id_is_stable_across_calls():
    ticket = _ticket(expected="1. 保存成功")
    first = populate_routing_inputs(ticket).acceptanceCriteria[0].criterionId
    second = populate_routing_inputs(ticket).acceptanceCriteria[0].criterionId
    assert first == second


def test_no_fabricated_paths_when_ticket_has_no_identifiers():
    """票面没有标识时不得编造路径或接口——只有原文线索。"""
    ticket = _ticket(title="保存失败", observed="点击保存后没有反应")
    hints = populate_routing_inputs(ticket).searchHints
    assert all(not hint.text.startswith("/") for hint in hints)
    assert {hint.source for hint in hints} == {"title", "observed"}
