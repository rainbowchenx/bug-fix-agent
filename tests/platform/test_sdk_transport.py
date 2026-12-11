"""传输层读端缓冲：``max_buffer_size`` 必须进 ``ClaudeAgentOptions``，老 SDK 必须安静降级。

对应 ``docs/field-eval/company-pilot/2026-12-11-hitoolsdelivery-run-findings.md`` ①：
SDK 逐行读 CLI stdout 的单行上限默认 1 MB，一条带 base64 截图的 ``tool_result``
就能超（实测 Claude Code 读 4.88 MB 截图吐出 1.17 MB 的一行）。
"""

from __future__ import annotations

import sys
import types

import pytest

from bugfix_platform.sdk import transport


class _Options:
    """认 ``max_buffer_size`` 的 options 类型。"""

    def __init__(self, *, max_buffer_size: int | None = None, **kwargs):
        self.max_buffer_size = max_buffer_size
        self.__dict__.update(kwargs)


class _LegacyOptions:
    """老 SDK：不认 ``max_buffer_size``。"""

    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


# --- 单元：签名守卫与环境变量 ---------------------------------------------------


def test_buffer_options_requires_an_explicit_field():
    assert transport.buffer_options(_Options) == {"max_buffer_size": transport.MAX_BUFFER_BYTES}
    # 只有 **kwargs 不算支持：未知项会被吞掉或转给 CLI。
    assert transport.buffer_options(_LegacyOptions) == {}
    # 内建类型没有签名，必须安静返回空。
    assert transport.buffer_options(dict) == {}


def test_buffer_options_reads_the_env_override(monkeypatch):
    monkeypatch.setenv("BUGFIX_SDK_MAX_BUFFER_BYTES", "33554432")
    assert transport.buffer_options(_Options) == {"max_buffer_size": 32 * 1024 * 1024}


@pytest.mark.parametrize("raw", ["", "   ", "0", "-1", "not-a-number"])
def test_invalid_env_falls_back_to_the_default(monkeypatch, raw):
    monkeypatch.setenv("BUGFIX_SDK_MAX_BUFFER_BYTES", raw)
    assert transport.resolve_max_buffer_bytes() == transport.MAX_BUFFER_BYTES


def test_explicit_kwargs_win():
    assert transport.with_transport_options({"max_buffer_size": 1234}, _Options) == {"max_buffer_size": 1234}
    assert transport.with_transport_options({}, _LegacyOptions) == {}
    assert transport.with_transport_options({"cwd": "/tmp"}, _Options) == {
        "cwd": "/tmp",
        "max_buffer_size": transport.MAX_BUFFER_BYTES,
    }


# --- 单元：失败签名归类 -------------------------------------------------------


@pytest.mark.parametrize("message,kind", [
    ("Failed to decode JSON: JSON message exceeded maximum buffer size of 1048576 bytes", "stdout_buffer"),
    ('400 {"error":"request body so large (5120)"}', "body_text"),
    ('413 {"error":{"type":"api_error","message":"Payload Too Large"}}', "body_total"),
    ('{"error":"Payload Too Large","status":413}', "body_total"),
    ("400 Input exceeds the context limit (1048568 tokens)", "context_limit"),
])
def test_transport_signatures_are_classified(message, kind):
    assert transport.classify_transport_error(message) == kind
    assert transport.transport_error_detail(message) == f"transport[{kind}]: {message}"


@pytest.mark.parametrize("message", [
    "",
    "400 image input is not supported by this model",
    "model service rejected the request",
    "error at line 413 of the file",          # 裸 413 不能误报
])
def test_non_transport_failures_stay_unclassified(message):
    assert transport.classify_transport_error(message) is None
    assert transport.transport_error_detail(message) is None


# --- Agent-3：analyze 的 options ------------------------------------------------


def _install_fake_sdk(monkeypatch, options_cls, query_fn, result_message_cls):
    fake = types.ModuleType("claude_agent_sdk")
    fake.ClaudeAgentOptions = options_cls
    fake.ResultMessage = result_message_cls
    fake.query = query_fn
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake)


def _ticket():
    from bugfix_contracts.defect_batch import BatchTicket

    return BatchTicket(
        defectId="D1", title="t", pool="strict", expectQuality="explicit", observed="preview glitch",
    )


def _routed() -> dict:
    return {
        "outcome": "plan_only",
        "proposedFix": {"summary": "inspect", "steps": [], "targetFiles": []},
        "rootCause": {"summary": "pending", "ruledOut": [], "openQuestions": [], "questions": [], "claims": []},
        "localization": {"candidates": [], "notes": ""},
        "confidence": "low",
        "verifyStatus": "skipped",
        "suggestedVerify": {"steps": [], "executed": False},
        "blockers": None,
        "patch": None,
    }


@pytest.mark.parametrize("options_cls,supported", [(_Options, True), (_LegacyOptions, False)])
def test_analyze_passes_max_buffer_size(tmp_path, monkeypatch, options_cls, supported):
    from claude_agent_sdk import ResultMessage

    from bugfix_platform.sdk.analyze import AnalyzeRequest, run_claude_analyze

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    seen = []

    async def query(*, prompt, options):
        seen.append(options)
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=1, session_id="s1", structured_output=_routed(),
        )

    _install_fake_sdk(monkeypatch, options_cls, query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(str(tmp_path), _ticket(), _routed()))

    assert result.ok
    if supported:
        assert seen[0].max_buffer_size == transport.MAX_BUFFER_BYTES
    else:
        # 老 SDK 不能因为这个字段降级：既不报错，也不丢别的选项。
        assert "max_buffer_size" not in vars(seen[0])


# --- 失败签名必须进报告（不改控制流）-------------------------------------------

_BUFFER_ERROR = "Failed to decode JSON: JSON message exceeded maximum buffer size of 1048576 bytes"


def test_analyze_labels_transport_failures(tmp_path, monkeypatch):
    from claude_agent_sdk import ResultMessage

    from bugfix_platform.sdk.analyze import AnalyzeRequest, run_claude_analyze

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    async def query(*, prompt, options):
        yield ResultMessage(
            subtype="error_during_execution", duration_ms=1, duration_api_ms=1, is_error=True,
            num_turns=1, session_id="s1", errors=[_BUFFER_ERROR],
        )

    _install_fake_sdk(monkeypatch, _Options, query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(str(tmp_path), _ticket(), _routed()))

    assert result.source == "sdk_fallback"
    assert result.detail == f"sdk analyze failed: transport[stdout_buffer]: {_BUFFER_ERROR}"
    assert result.payload["blockers"]["detail"] == result.detail


def test_cartography_labels_transport_failures(tmp_path, monkeypatch):
    import claude_agent_sdk
    from claude_agent_sdk import ResultMessage

    from bugfix_platform.sdk.cartography import query_cartography
    from tests.platform.test_investigation_batches import request

    async def query(*, prompt, options):
        yield ResultMessage(
            subtype="error_during_execution", duration_ms=1, duration_api_ms=1, is_error=True,
            num_turns=1, session_id="s1", errors=[_BUFFER_ERROR],
        )

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    result = query_cartography(request(tmp_path, 1))

    assert result.error == f"sdk cartography failed: transport[stdout_buffer]: {_BUFFER_ERROR}"


# --- Agent-3 修复阶段：fix.py 同样要设缓冲 -------------------------------------


def test_fix_passes_max_buffer_size(tmp_path, monkeypatch):
    from bugfix_platform.sdk.fix import FixRequest, run_claude_fix

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    seen = []

    class ResultMessage:
        is_error = True
        errors = ["model service rejected the request"]
        result = ""

    async def query(*, prompt, options):
        seen.append(options)
        yield ResultMessage()

    _install_fake_sdk(monkeypatch, _Options, query, ResultMessage)
    run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_ticket(), analysis={},
    ))

    assert seen and seen[0].max_buffer_size == transport.MAX_BUFFER_BYTES


# --- Agent-2：cartography 的 options --------------------------------------------


def test_cartography_passes_max_buffer_size(tmp_path, monkeypatch):
    import claude_agent_sdk
    from claude_agent_sdk import ResultMessage

    from bugfix_platform.sdk.cartography import query_cartography
    from tests.platform.test_investigation_batches import request

    seen = []

    async def query(*, prompt, options):
        seen.append(options)
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=1, session_id="s1",
            structured_output={"defectCodeMatches": [{"defectId": "0"}]},
        )

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    query_cartography(request(tmp_path, 1))

    expected = transport.buffer_options(claude_agent_sdk.ClaudeAgentOptions)
    if expected:
        assert seen[0].max_buffer_size == expected["max_buffer_size"]
    else:
        assert getattr(seen[0], "max_buffer_size", None) is None
