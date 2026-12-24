"""SDK 轨迹记录：全量落盘 + stdout 摘要。

模型做了什么是排查的关键 —— 以前 ``_drive()`` 只挑出纯文本和 ResultMessage，
ThinkingBlock / ToolUseBlock / ToolResultBlock 全部丢弃，出问题只能看到最后
一行汇总。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from bugfix_platform.sdk.trace import TraceRecorder, format_usage, trace_output


def _result(**kw) -> ResultMessage:
    base = dict(
        subtype="success", is_error=False, total_cost_usd=0.1, num_turns=1,
        duration_ms=1, duration_api_ms=1, session_id="s1", result=None,
    )
    base.update(kw)
    return ResultMessage(**base)


@pytest.fixture(autouse=True)
def _trace_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BUGFIX_TRACE", raising=False)  # 默认开


def _lines(path: Path) -> list[dict]:
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln]


def test_analysis_timing_counts_parallel_tools_once(tmp_path, monkeypatch):
    from claude_agent_sdk import SystemMessage
    from evals.analysis_timing import summarize_run

    now = 100
    monkeypatch.setattr("bugfix_platform.sdk.trace.time.monotonic", lambda: now)
    rec = TraceRecorder(tmp_path, "demo")
    rec.begin("analysis", "", tickets=["D1"])
    now += 2
    rec.message(SystemMessage(subtype="init", data={}))
    now += 3
    rec.message(AssistantMessage(model="m", content=[
        ToolUseBlock(id="git", name="Bash", input={"command": "git log -S x"}),
        ToolUseBlock(id="read", name="Read", input={"file_path": "example"}),
    ]))
    now += 4
    rec.message(UserMessage(content=[ToolResultBlock(tool_use_id="git", content="ok")]))
    now += 1
    rec.message(UserMessage(content=[ToolResultBlock(tool_use_id="read", content="ok")]))
    now += 2
    rec.message(_result())
    now += 1
    rec.end_analysis()
    rec.close()
    assert summarize_run(tmp_path)["analysisTimings"] == [{
        "tickets": ["D1"], "phase": "analysis", "reminders": 0, "initSeconds": 2, "toolSeconds": 5,
        "gitHistorySeconds": 4, "nonToolSeconds": 5, "cleanupSeconds": 1,
    }]


def test_writes_thinking_and_tool_use(tmp_path, capsys):
    rec = TraceRecorder(tmp_path, "demo", tag="[t]")
    rec.message(AssistantMessage(
        content=[ThinkingBlock(thinking="先看入口文件", signature="sig")], model="m"
    ))
    rec.message(AssistantMessage(
        content=[ToolUseBlock(id="1", name="Read", input={"file_path": "a.vue"})], model="m"
    ))
    rec.close()

    records = _lines(tmp_path / "demo.jsonl")
    kinds = [r["kind"] for r in records]
    assert "thinking" in kinds
    assert "tool_use" in kinds

    thinking = next(r for r in records if r["kind"] == "thinking")
    assert thinking["text"] == "先看入口文件"
    assert thinking["turn"] == 1

    tool = next(r for r in records if r["kind"] == "tool_use")
    assert tool["name"] == "Read"
    assert tool["input"] == {"file_path": "a.vue"}


def test_summary_prints_once_per_turn_without_tool_args(tmp_path, capsys):
    """摘要只放轮次/字数/工具名，不放工具参数 —— stdout 总共才 64 KB。"""
    rec = TraceRecorder(tmp_path, "demo", tag="[t]")
    rec.message(AssistantMessage(
        content=[
            ThinkingBlock(thinking="x" * 10, signature="s"),
            ToolUseBlock(id="1", name="Read", input={"file_path": "secret/a.vue"}),
            ToolUseBlock(id="2", name="Read", input={"file_path": "secret/b.vue"}),
            ToolUseBlock(id="3", name="Grep", input={"pattern": "foo"}),
        ],
        model="m",
    ))
    rec.close()

    out = capsys.readouterr().out
    assert "turn 1" in out
    assert "think=10c" in out
    # 同名工具聚合成 ×N
    assert "Read×2" in out
    assert "Grep" in out
    # 不含具体路径
    assert "secret/a.vue" not in out


def test_result_does_not_duplicate_summary(tmp_path, capsys):
    rec = TraceRecorder(tmp_path, "demo", tag="[t]")
    rec.message(AssistantMessage(content=[TextBlock(text="结论")], model="m"))
    rec.message(_result())
    rec.close()

    out = capsys.readouterr().out
    assert out.count("turn 1") == 1


def test_tool_result_recorded_with_preview(tmp_path):
    rec = TraceRecorder(tmp_path, "demo", tag="[t]")
    rec.message(AssistantMessage(
        content=[ToolResultBlock(
            tool_use_id="1", content="文件内容" * 1000, is_error=None
        )],
        model="m",
    ))
    rec.close()

    record = next(r for r in _lines(tmp_path / "demo.jsonl") if r["kind"] == "tool_result")
    assert record["ok"] is True
    assert record["bytes"] == len("文件内容" * 1000)
    # preview 要截断，不能把整个文件写进日志
    assert len(record["preview"]) < 4100


def test_disabled_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BUGFIX_TRACE", "0")
    rec = TraceRecorder(tmp_path, "demo")
    rec.message(AssistantMessage(content=[ThinkingBlock(thinking="x", signature="s")], model="m"))
    rec.close()

    assert not (tmp_path / "demo.jsonl").exists()
    assert capsys.readouterr().out == ""


def test_no_log_dir_still_echoes_summary(capsys):
    """artifact_dir 为空时不写文件，但 stdout 摘要照打（客户端靠它看进度）。"""
    rec = TraceRecorder(None, "demo", tag="[t]")
    rec.message(AssistantMessage(content=[TextBlock(text="hi")], model="m"))
    rec.close()

    assert "turn 1" in capsys.readouterr().out


def test_unwritable_dir_degrades_without_raising(tmp_path):
    """日志写不了不能影响主流程。"""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("占用", encoding="utf-8")

    rec = TraceRecorder(blocker / "logs", "demo", tag="[t]")  # 父路径是文件
    rec.message(AssistantMessage(content=[TextBlock(text="hi")], model="m"))
    rec.close()  # 不该抛


@pytest.mark.parametrize(
    "value, expected",
    [(None, True), ("", True), ("1", True), ("0", False), ("false", False), ("OFF", False)],
)
def test_trace_enabled_default_on(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("BUGFIX_TRACE", raising=False)
    else:
        monkeypatch.setenv("BUGFIX_TRACE", value)
    recorder = TraceRecorder(None, "demo")
    assert recorder.enabled is expected
    recorder.close()


def test_noisy_thinking_tokens_dropped(tmp_path):
    """thinking_tokens 是逐 token 心跳，一个会话能刷近万条，必须过滤掉。"""
    from claude_agent_sdk import SystemMessage

    rec = TraceRecorder(tmp_path, "demo", tag="[t]")
    rec.message(SystemMessage(subtype="thinking_tokens", data={"estimated_tokens": 1}))
    rec.message(SystemMessage(subtype="init", data={"cwd": "E:/repo"}))
    rec.close()

    records = _lines(tmp_path / "demo.jsonl")
    assert all(r["kind"] != "system" or r["subtype"] != "thinking_tokens" for r in records)
    assert any(r["kind"] == "system" and r["subtype"] == "init" for r in records)


def test_detailed_trace_streams_text_once_and_records_full_results(tmp_path, capsys):
    file_contents = "源码内容\n" * 1500
    structured = {"rootCause": {"summary": "race in preview"}}

    with trace_output("detailed"):
        rec = TraceRecorder(tmp_path, "demo", tag="[agent3]")
        assert rec.sdk_options(ClaudeAgentOptions) == {"include_partial_messages": True}
        rec.begin("analysis", "Inspect the preview", tickets=["D1"])
        rec.message(StreamEvent(uuid="event", session_id="s1", event={
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Reading preview"},
        }))
        live = capsys.readouterr()
        assert "Reading preview" in live.err
        assert live.out == ""

        rec.message(AssistantMessage(content=[
            TextBlock(text="Reading preview now."),
            ThinkingBlock(thinking="internal", signature="s"),
            ToolUseBlock(id="r1", name="Read", input={"file_path": "src/preview.ts"}),
        ], model="m"))
        rec.message(UserMessage(content=[ToolResultBlock(
            tool_use_id="r1", content=file_contents, is_error=False,
        )]))
        rec.message(_result(structured_output=structured))
        assert rec._turn_tools == [] and rec._turn_thinking == 0
        rec.close()

    live = capsys.readouterr()
    assert live.out == ""
    assert " now." in live.err and "Reading preview" not in live.err
    assert "→ Read · src/preview.ts" in live.err and "← Read · ok" in live.err
    assert "internal" not in live.err
    events = _lines(tmp_path / "demo.jsonl")
    assert [event["kind"] for event in events] == [
        "request", "text_delta", "text", "thinking", "tool_use", "tool_result", "result",
    ]
    assert events[0]["tickets"] == ["D1"]
    assert events[-2]["content"] == file_contents
    assert events[-1]["structuredOutput"] == structured


def test_detailed_trace_keeps_thinking_in_file_but_not_on_stdout(tmp_path, capsys):
    """detailed 模式曾把 ThinkingBlock 整个丢掉，比 summary 丢得还多。

    思考正文必须落盘，但不能进实时流 —— 它最长，会挤掉工具事件。
    """
    body = "回想" * 3000
    with trace_output("detailed", nexas=True):
        rec = TraceRecorder(tmp_path, "demo", tag="[a]")
        rec.message(AssistantMessage(
            content=[ThinkingBlock(thinking=body, signature="s")], model="m"))
        rec.close()

    live = capsys.readouterr()
    assert "回想" not in live.out

    thinking = next(e for e in _lines(tmp_path / "demo.jsonl") if e["kind"] == "thinking")
    assert thinking["text"] == body  # 不截断


def test_thinking_delta_streamed_to_file_only(tmp_path, capsys):
    """网关把思考走 thinking_delta；它必须被记录，且不进实时输出。"""
    with trace_output("detailed", nexas=True):
        rec = TraceRecorder(tmp_path, "demo", tag="[a]")
        rec.message(StreamEvent(uuid="e", session_id="s", event={
            "type": "content_block_delta", "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "先看入口"},
        }))
        rec.close()

    live = capsys.readouterr()
    assert "先看入口" not in live.out
    deltas = [e for e in _lines(tmp_path / "demo.jsonl") if e["kind"] == "thinking_delta"]
    assert [d["text"] for d in deltas] == ["先看入口"]


def test_thinking_only_message_is_not_an_empty_turn(tmp_path):
    """网关把思考单独发一条 AssistantMessage。

    detailed 模式曾丢掉 ThinkingBlock，这类消息就成了"空轮"——Agent-3 的
    74 个 turn 里有 23 个是这么来的，撞 24 轮上限时被当成用了 24 轮。
    """
    with trace_output("detailed"):
        rec = TraceRecorder(tmp_path, "demo")
        rec.message(AssistantMessage(
            content=[ThinkingBlock(thinking="想一下", signature="s")], model="m"))
        rec.message(AssistantMessage(
            content=[ToolUseBlock(id="1", name="Read", input={})], model="m"))
        rec.close()

    assert rec._turn == 2
    kinds = [e["kind"] for e in _lines(tmp_path / "demo.jsonl")]
    assert "thinking" in kinds and "tool_use" in kinds


def test_zero_usage_is_not_recorded(tmp_path):
    """兼容网关把 AssistantMessage.usage 全填 0；这种记录是纯噪音。"""
    zero = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0}
    with trace_output("detailed"):
        rec = TraceRecorder(tmp_path, "demo")
        rec.message(AssistantMessage(content=[TextBlock(text="x")], model="m", usage=zero))
        rec.close()

    assert not [e for e in _lines(tmp_path / "demo.jsonl") if e["kind"] == "usage"]


def test_result_message_carries_session_usage(tmp_path):
    """会话级用量只在 ResultMessage 上；这是真正拿得到 token 数的地方。"""
    usage = {"input_tokens": 31552, "output_tokens": 2}
    rec = TraceRecorder(tmp_path, "demo")
    rec.message(_result(usage=usage))
    rec.close()

    result = next(e for e in _lines(tmp_path / "demo.jsonl") if e["kind"] == "result")
    assert result["usage"] == usage


def test_totals_printed_on_close(tmp_path, capsys):
    """同一会话 resume 时账单是累计值，不能按段相加。"""
    with trace_output("detailed", nexas=True):
        rec = TraceRecorder(tmp_path, "demo", tag="[agent3]")
        rec.message(_result(
            usage={"input_tokens": 90000, "output_tokens": 20000},
            total_cost_usd=1.50, num_turns=12, session_id="sess-a",
        ))
        rec.message(_result(
            usage={"input_tokens": 91000, "output_tokens": 23720},
            total_cost_usd=1.86, num_turns=13, session_id="sess-a",
        ))
        rec.message(_result(
            usage={"input_tokens": 1000, "output_tokens": 372},
            total_cost_usd=0.40, num_turns=1, session_id="sess-b",
        ))
        rec.close()

    out = capsys.readouterr().out
    assert "[3 段]" in out
    assert "in=92.0k" in out and "out=24.1k" in out
    assert "cost=$2.26" in out


def test_resume_crash_keeps_prior_cost_and_marks_gap(tmp_path, capsys):
    with trace_output("summary"):
        rec = TraceRecorder(tmp_path, "demo")
        rec.message(_result(total_cost_usd=1.50, num_turns=4, session_id="sess-a"))
        rec.message(_result(total_cost_usd=None, num_turns=5, session_id="sess-a"))
        rec.close()
    assert "cost=$1.50" in capsys.readouterr().err


def test_record_sdk_usage_merges_sessions_without_double_count():
    from bugfix_contracts.analysis_report import SdkUsage
    from bugfix_platform.sdk.billing import absorb_result_billing

    usage = SdkUsage()
    absorb_result_billing(usage, _result(total_cost_usd=1.50, num_turns=3, session_id="s1"))
    absorb_result_billing(usage, _result(total_cost_usd=1.86, num_turns=4, session_id="s1"))
    absorb_result_billing(usage, _result(total_cost_usd=0.40, num_turns=1, session_id="s2"))
    assert usage.costUsd == pytest.approx(2.26)
    assert usage.turns == 5
    assert usage.costComplete is True

    resume_gap = SdkUsage()
    absorb_result_billing(resume_gap, _result(total_cost_usd=1.50, num_turns=3, session_id="s1"))
    absorb_result_billing(resume_gap, _result(total_cost_usd=None, num_turns=4, session_id="s1"))
    assert resume_gap.costUsd == pytest.approx(1.50)
    assert resume_gap.costComplete is False


def test_sdk_usage_plus_does_not_double_same_session():
    from bugfix_contracts.analysis_report import SdkUsage
    from bugfix_platform.sdk.billing import absorb_result_billing

    first, second = SdkUsage(), SdkUsage()
    absorb_result_billing(first, _result(total_cost_usd=1.0, num_turns=10, session_id="shared"))
    absorb_result_billing(second, _result(total_cost_usd=1.2, num_turns=12, session_id="shared"))
    merged = first.plus(second)
    assert merged.costUsd == pytest.approx(1.2)
    assert merged.turns == 12


def test_totals_report_sdk_turns_not_message_count(tmp_path, capsys):
    """一条 AssistantMessage 只带一个块，按消息数算轮次会翻倍。

    Agent-2 实测：SDK 报 13 轮，消息数 23；Agent-3：31 vs 49。
    """
    with trace_output("detailed", nexas=True):
        rec = TraceRecorder(tmp_path, "demo")
        rec.message(AssistantMessage(content=[ThinkingBlock(thinking="a", signature="s")], model="m"))
        rec.message(AssistantMessage(content=[ToolUseBlock(id="1", name="Read", input={})], model="m"))
        rec.message(AssistantMessage(content=[ToolUseBlock(id="2", name="Grep", input={})], model="m"))
        rec.message(_result(num_turns=2))
        rec.close()

    out = capsys.readouterr().out
    assert "turns=2" in out      # SDK 的数
    assert "turns=3" not in out  # 消息条数（错误口径）


@pytest.mark.parametrize(
    "usage, cost, expected",
    [
        ({"input_tokens": 90902, "output_tokens": 23720, "cache_read_input_tokens": 693760}, 1.428595,
         "tok in=90.9k out=23.7k cache_read=693.8k cost=$1.43"),
        ({"prompt_tokens": 3000, "completion_tokens": 800}, None, "tok in=3.0k out=800"),
        ({"input_tokens": 1000, "output_tokens": 10,
          "cache_creation": {"ephemeral_5m_input_tokens": 12}}, None,
         "tok in=1.0k out=10 cache_write=12"),
        (None, 0.5, "cost=$0.50"),
        ({}, None, ""),
    ],
)
def test_format_usage(usage, cost, expected):
    assert format_usage(usage, cost) == expected


def test_nexas_display_budget_is_shared_and_does_not_limit_files(tmp_path, capsys):
    body = "文" * 10000
    with trace_output("detailed", nexas=True):
        for name in ("agent2-g1", "agent3-D1"):
            recorder = TraceRecorder(tmp_path, name)
            recorder.begin("analysis", "prompt", tickets=["D1"])
            for _ in range(10):
                recorder.message(AssistantMessage(content=[TextBlock(text=body)], model="m"))
            recorder.close()
        follow_up = TraceRecorder(tmp_path, "follow-up")
        follow_up.begin("analysis salvage", "repair prompt", tickets=["D1"])
        follow_up.close()

    live = capsys.readouterr()
    assert live.err == ""
    assert len(live.out.encode("utf-8")) < 64 * 1024
    assert live.out.count("Live output limit reached") == 1
    assert live.out.index("analysis salvage [D1]") > live.out.index("Live output limit reached")
    assert _lines(tmp_path / "agent3-D1.jsonl")[-1]["text"] == body
