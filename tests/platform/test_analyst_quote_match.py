"""Agent-3 候选核验：引文比对要容忍工具输出的装饰，但不放宽「引文必须存在」。

模型常直接抄工具输出——grep 自带 ``5119:`` 行号前缀，多行区块带行首缩进。
逐字比对把真实引用判成 pending_review，整票就卡在 ``missing evidenceRefs``。
实测一轮 10 票 56 个候选里，有 22 个是因为这类装饰被判掉的。
"""

from __future__ import annotations

import json
from pathlib import Path

from bugfix_platform.agents.analyst.attempt import _quote_matches, _verify_current_code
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
    assert _quote_matches("def f():", "def f(): pass") is True
    assert _quote_matches("def g():", "def f(): pass") is False


def test_grep_line_number_prefix_is_tolerated():
    assert _quote_matches('5119:  "key": "word",', '  "key": "word",\n') is True


def test_leading_indent_is_tolerated():
    cited = '<div class="picture-tips">\n<div>'
    body = "        " + '<div class="picture-tips">\n          <div>'
    assert _quote_matches(cited, body) is True


def test_line_number_and_indent_together():
    cited = '1673:      <span class="tips-text">'
    body = "        " + '<span class="tips-text">\n'
    assert _quote_matches(cited, body) is True


def test_empty_quote_never_matches():
    assert _quote_matches("", "anything") is False
    assert _quote_matches("   ", "anything") is False
    assert _quote_matches("x", "") is False


def test_fabricated_multiline_quote_is_rejected():
    assert _quote_matches("alpha\nbeta", "alpha\ngamma") is False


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


def test_fabricated_candidate_stays_pending(tmp_path):
    source = tmp_path / "page.vue"
    source.write_text("<template>\n</template>\n", encoding="utf-8")
    entry = _entry([{
        "path": "page.vue",
        "snippet": "this text is not in the file",
    }])
    verified = _verify_current_code(_ctx(), tmp_path, entry)
    assert verified.evidence[-1].validity == "pending_review"
