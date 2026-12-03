"""Agent-3 候选核验：引文比对要容忍工具输出的装饰，但不放宽「引文必须存在」。

模型常直接抄工具输出——grep 自带 ``5119:`` 行号前缀，多行区块带行首缩进。
逐字比对把真实引用判成 pending_review，整票就卡在 ``missing evidenceRefs``。
实测一轮 10 票 56 个候选里，有 22 个是因为这类装饰被判掉的。
"""

from __future__ import annotations

from bugfix_platform.agents.analyst.attempt import _matched_quote, _verify_current_code
from bugfix_contracts.repair import TaskContext


def _ctx() -> TaskContext:
    return TaskContext(defectId="D1")


def _entry(candidates: list[dict]) -> dict:
    return {
        "defectId": "D1",
        "localization": {"candidates": candidates},
        "rootCause": {"summary": "prompt text", "claims": []},
        "proposedFix": {"summary": "rewrite the i18n entry"},
    }


def test_verbatim_quote_still_requires_exact_text():
    assert _matched_quote("def f():", "def f(): pass") == "def f():"
    assert _matched_quote("def g():", "def f(): pass") is None


def test_grep_line_number_prefix_is_tolerated():
    assert _matched_quote('5119:  "key": "word",', '  "key": "word",\n') == '  "key": "word",'


def test_leading_indent_is_tolerated():
    cited = '<div class="picture-tips">\n  <div>'
    body = "        " + '<div class="picture-tips">\n          <div>'
    assert _matched_quote(cited, body) == body


def test_line_number_and_indent_together():
    cited = '1673:      <span class="tips-text">'
    body = "        " + '<span class="tips-text">\n'
    assert _matched_quote(cited, body) == body.rstrip("\n")


def test_empty_quote_never_matches():
    assert _matched_quote("", "anything") is None
    assert _matched_quote("   ", "anything") is None
    assert _matched_quote("x", "") is None


def test_fabricated_multiline_quote_is_rejected():
    assert _matched_quote("alpha\nbeta", "alpha\ngamma") is None


def test_tool_style_quote_returns_the_real_source_fragment():
    """引文的缩进可以坏，但命中后必须还原成源码真实片段。

    Read/grep 输出带行号和缩进，模型抄的时候常只清首行、后续行保留绝对缩进
    （实测 BGJY2026103000059：引文 0/12，源码 10/12）。旧实现要求相对缩进完全
    对齐，把这类准确引文判成 pending_review，整票卡在 missing evidenceRefs。
    """
    body = "    if active:\r\n        return allow()\r\n"
    expected = "    if active:\n        return allow()"
    assert _matched_quote("11: if active:\n12:     return allow()", body) == expected
    assert _matched_quote("11:if active:\n12:return allow()", body) == expected
    # 首行丢缩进、后续行保留 —— 正是模型抄 Read 输出的典型形态
    assert _matched_quote("if active:\n        return allow()", body) == expected


def test_flattened_quote_still_requires_contiguous_lines():
    """放宽缩进不等于放宽相邻性：跳行拼凑必须仍然拒绝。"""
    body = "    if active:\n        other()\n        return allow()\n"
    assert _matched_quote("if active:\n        return allow()", body) is None


def test_flattened_quote_still_requires_matching_content():
    """逐行去空白后，行内容仍须一字不差。"""
    body = "    if active:\n        return deny()\n"
    assert _matched_quote("if active:\n        return allow()", body) is None


def test_candidate_with_numbered_snippet_becomes_valid_evidence(tmp_path):
    """回归：带行号的引文曾让整票拿不到任何 valid 证据。"""
    source = tmp_path / "page.vue"
    source.write_text(
        "<template>\n"
        '  <div class="picture-tips">\n'
        '    <span class="tips-text">{{ $t(\'warm\') }}</span>\n'
        "  </div>\n"
        "</template>\n",
        encoding="utf-8",
    )
    entry = _entry([{
        "path": "page.vue",
        "symbol": "picture-tips",
        "snippet": '3:    <span class="tips-text">{{ $t(\'warm\') }}</span>',
    }])
    verified = _verify_current_code(_ctx(), tmp_path, entry)
    assert verified.evidence[-1].validity == "valid"
    assert entry["localization"]["candidates"][0]["snippet"] == '    <span class="tips-text">{{ $t(\'warm\') }}</span>'


def test_fabricated_candidate_stays_pending(tmp_path):
    source = tmp_path / "page.vue"
    source.write_text("<template>\n</template>\n", encoding="utf-8")
    entry = _entry([{
        "path": "page.vue",
        "snippet": "this text is not in the file",
    }])
    verified = _verify_current_code(_ctx(), tmp_path, entry)
    assert verified.evidence[-1].validity == "pending_review"
