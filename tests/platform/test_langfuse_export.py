"""Langfuse 日志同步：全量日志、span 构建、投递/校验、清理门禁。"""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugfix_platform.sdk import langfuse_export as lf
from bugfix_platform.sdk.langfuse_export import (
    LangfuseConfig, config_from_env, emit_spans, finalize_run, log_files, prune_logs, ship_run,
)
from bugfix_platform.sdk.langfuse_spans import build_spans
from bugfix_platform.sdk.trace import open_recorder, trace_output

_ENV = {
    "LANGFUSE_BASE_URL": "http://langfuse.test:56588",
    "LANGFUSE_PUBLIC_KEY": "pk-lf-test",
    "LANGFUSE_SECRET_KEY": "sk-lf-test",
}


def _set_env(monkeypatch) -> None:
    monkeypatch.setenv("BUGFIX_LANGFUSE", "1")
    for key, value in _ENV.items():
        monkeypatch.setenv(key, value)


# --- TraceRecorder 全量日志 --------------------------------------------------

class ThinkingBlock:
    def __init__(self, thinking: str) -> None:
        self.thinking = thinking


class TextBlock:
    def __init__(self, text: str) -> None:
        self.text = text


class ToolUseBlock:
    def __init__(self, name: str, input: dict, id: str) -> None:
        self.name, self.input, self.id = name, input, id


class ToolResultBlock:
    def __init__(self, content, tool_use_id: str, is_error: bool = False) -> None:
        self.content, self.tool_use_id, self.is_error = content, tool_use_id, is_error


class AssistantMessage:
    def __init__(self, content, **extra) -> None:
        self.content = content
        for key, value in extra.items():
            setattr(self, key, value)


class UserMessage:
    def __init__(self, content) -> None:
        self.content = content


class SystemMessage:
    def __init__(self, subtype: str, data: dict) -> None:
        self.subtype, self.data = subtype, data


class ResultMessage:
    def __init__(self, **fields) -> None:
        for key, value in fields.items():
            setattr(self, key, value)


def _feed_session(recorder) -> None:
    long_thinking = "T" * 9000
    long_text = "X" * 9000
    long_result = "R" * 9000
    recorder.attach_context(systemPrompt="SYSTEM-PROMPT-FULL", model="model-a", cwd="E:/repo")
    recorder.begin("analysis", "PROMPT-FULL-TEXT", tickets=["D1"])
    recorder.message(AssistantMessage(
        model="model-a", stop_reason="tool_use", message_id="msg-1",
        content=[
            ThinkingBlock(long_thinking),
            TextBlock(long_text),
            ToolUseBlock("Read", {"file_path": "src/a.ts"}, "tool-1"),
        ],
    ))
    recorder.message(UserMessage(content=[
        ToolResultBlock(content=long_result, tool_use_id="tool-1"),
    ]))
    recorder.message(AssistantMessage(
        model="model-a", stop_reason="end_turn", message_id="msg-2",
        content=[TextBlock("final answer")],
    ))
    recorder.message(SystemMessage("init", {"model": "model-a", "tools": ["Read"]}))
    recorder.message(ResultMessage(
        subtype="success", is_error=False, result="final answer",
        structured_output={"outcome": "plan_only"}, usage={"input_tokens": 100, "output_tokens": 20},
        total_cost_usd=0.5, num_turns=4, session_id="sess-1",
        terminal_reason="completed", errors=None, model_usage=None,
    ))


def test_summary_log_stays_shareable_but_full_log_keeps_everything(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_LANGFUSE", "0")
    with trace_output("summary"):
        recorder = open_recorder(tmp_path, "agent3-D1")
        _feed_session(recorder)
        recorder.close()
    normal = (tmp_path / "logs" / "agent3-D1.jsonl").read_text(encoding="utf-8")
    assert "PROMPT-FULL-TEXT" not in normal
    assert "T" * 9000 not in normal and "R" * 9000 not in normal
    assert not (tmp_path / "logs" / "agent3-D1.full.jsonl").exists()

    _set_env(monkeypatch)
    with trace_output("summary"):
        recorder = open_recorder(tmp_path, "agent3-D1")
        _feed_session(recorder)
        recorder.close()
    full = (tmp_path / "logs" / "agent3-D1.full.jsonl").read_text(encoding="utf-8")
    for needle in ("PROMPT-FULL-TEXT", "SYSTEM-PROMPT-FULL", "T" * 9000, "X" * 9000, "R" * 9000,
                   "structuredOutput", "sess-1", "msg-1"):
        assert needle in full, needle
    records = [json.loads(line) for line in full.splitlines() if line.strip()]
    assert all("ts" in row for row in records)
    kinds = {row["kind"] for row in records}
    assert {"context", "request", "assistant", "thinking", "text", "tool_use",
            "tool_result", "result", "system"} <= kinds


# --- span 构建 ---------------------------------------------------------------

def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")


def _make_run(tmp_path: Path) -> tuple[Path, bytes]:
    run = tmp_path / "run-20261228"
    run.mkdir()
    shot = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    (run / "attachments" / "D1").mkdir(parents=True)
    (run / "attachments" / "D1" / "01-shot.png").write_bytes(shot)
    (run / "run-identity.json").write_text(json.dumps(
        {"batchId": "B1", "round": 1, "workDir": "E:/project"}), encoding="utf-8")
    (run / "defect-batch.json").write_text(json.dumps({
        "schemaVersion": "0.5.0", "productLine": "PL1",
        "tickets": [{"defectId": "D1", "title": "标题", "pool": "strict", "steps": "1. 打开"}],
    }, ensure_ascii=False), encoding="utf-8")
    (run / "analysis-report.json").write_text(json.dumps({
        "productLine": "PL1", "applyFix": False, "integrateMode": "none", "openMr": False,
        "summary": {"total": 1, "byOutcome": {"plan_only": 1}},
        "tickets": [{"defectId": "D1", "outcome": "plan_only", "analysisStatus": "completed",
                     "verifyStatus": "skipped", "confidence": "medium", "pool": "strict"}],
    }, ensure_ascii=False), encoding="utf-8")
    (run / "code-knowledge.json").write_text(json.dumps({
        "cartographyProfile": "device_web", "repoRoots": [{"path": "repo"}],
        "defectCodeMatches": [{"defectId": "D1", "candidates": []}],
    }), encoding="utf-8")
    (run / "agent2" / "groups" / "g1" / "attempts" / "c1").mkdir(parents=True)
    for name in ("transcript.jsonl", "response.json", "parse-result.json", "manifest.json"):
        (run / "agent2" / "groups" / "g1" / "attempts" / "c1" / name).write_text("{}", encoding="utf-8")
    (run / "agent2" / "groups" / "g1" / "latest.json").write_text("{}", encoding="utf-8")
    (run / "agent2" / "progress.json").write_text(json.dumps({
        "groups": [{"groupId": "g1", "matches": [{"defectId": "D1"}]}],
    }), encoding="utf-8")
    (run / ".bugfix" / "analysis-responses").mkdir(parents=True)
    (run / ".bugfix" / "analysis-responses" / "abc.json").write_text("{}", encoding="utf-8")
    (run / "defects" / "D1" / "attempts" / "a1" / "checks").mkdir(parents=True)
    (run / "defects" / "D1" / "attempts" / "a1" / "checks" / "probe.log").write_text("log", encoding="utf-8")
    (run / "defects" / "D1" / "attempts" / "a1" / "attempt.json").write_text("{}", encoding="utf-8")
    (run / "defects" / "D1" / "attempts" / "a1" / "analysis.json").write_text("{}", encoding="utf-8")
    (run / "defects" / "D1" / "latest.json").write_text("{}", encoding="utf-8")

    image_b64 = base64.b64encode(shot).decode("ascii")
    _write_jsonl(run / "logs" / "agent3-D1.full.jsonl", [
        {"kind": "context", "ts": 1000.0, "agent": "agent3", "defectId": "D1",
         "model": "model-a", "systemPrompt": "SYS-PROMPT", "cwd": "E:/repo"},
        {"kind": "request", "ts": 1000.1, "phase": "analysis", "prompt": "PROMPT-1", "tickets": ["D1"]},
        {"kind": "system", "ts": 1000.2, "subtype": "init", "data": {"model": "model-a", "tools": ["Read"]}},
        {"kind": "assistant", "ts": 1000.3, "turn": 1, "model": "model-a", "stopReason": "tool_use"},
        {"kind": "thinking", "ts": 1000.4, "turn": 1, "text": "THINK-1"},
        {"kind": "text", "ts": 1000.5, "turn": 1, "text": "TEXT-1"},
        {"kind": "tool_use", "ts": 1000.6, "turn": 1, "name": "Read",
         "input": {"file_path": "attachments/D1/01-shot.png"}, "toolUseId": "t1"},
        {"kind": "tool_result", "ts": 1001.0, "turn": 1, "toolUseId": "t1", "ok": True, "bytes": 123,
         "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": image_b64}}]},
        {"kind": "assistant", "ts": 1001.1, "turn": 2, "model": "model-a", "stopReason": "end_turn"},
        {"kind": "text", "ts": 1001.2, "turn": 2, "text": "FINAL"},
        {"kind": "system", "ts": 1001.3, "subtype": "compact_boundary", "data": {"tokens": 10}},
        {"kind": "analysis_timing", "ts": 1001.4, "phase": "analysis", "toolSeconds": 0.4},
        {"kind": "result", "ts": 1001.5, "subtype": "success", "is_error": False, "text": "FINAL",
         "structuredOutput": {"outcome": "plan_only"}, "sessionId": "sess-1",
         "errors": None, "terminalReason": "completed", "cost": 0.5, "turns": 4,
         "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 50},
         "modelUsage": None},
        {"kind": "request", "ts": 1002.0, "phase": "format repair", "prompt": "PROMPT-2", "tickets": ["D1"]},
        {"kind": "text", "ts": 1002.5, "turn": 1, "text": "REPAIRED"},
        {"kind": "result", "ts": 1002.9, "subtype": "success", "is_error": False, "text": "REPAIRED",
         "structuredOutput": None, "sessionId": "sess-1", "terminalReason": "completed",
         "cost": None, "turns": 1, "usage": None, "modelUsage": None},
    ])
    _write_jsonl(run / "logs" / "agent2-repository-map.full.jsonl", [
        {"kind": "request", "ts": 900.0, "phase": "repository map", "prompt": "MAP-PROMPT", "tickets": []},
        {"kind": "text", "ts": 900.5, "turn": 1, "text": "MAP-OUT"},
        {"kind": "result", "ts": 901.0, "subtype": "success", "is_error": False, "text": "MAP-OUT",
         "sessionId": "sess-map", "terminalReason": "completed", "cost": 0.1, "turns": 2,
         "usage": {"input_tokens": 10, "output_tokens": 5}, "modelUsage": None},
    ])
    _write_jsonl(run / "logs" / "agent2-g1.full.jsonl", [
        {"kind": "request", "ts": 950.0, "phase": "investigation", "prompt": "INV-PROMPT", "tickets": ["D1"]},
        {"kind": "text", "ts": 950.5, "turn": 1, "text": "INV-OUT"},
        {"kind": "result", "ts": 951.0, "subtype": "success", "is_error": False, "text": "INV-OUT",
         "sessionId": "sess-inv", "terminalReason": "completed", "cost": 0.2, "turns": 2,
         "usage": None, "modelUsage": None},
    ])
    return run, shot


def test_build_spans_maps_logs_and_inlines_images_as_refs(tmp_path):
    run, _shot = _make_run(tmp_path)
    spans = build_spans(run)
    by_id = {s.span_id: s for s in spans}
    trace_names = {s.trace_id: s.attributes["langfuse.trace.name"] for s in spans}
    assert set(trace_names.values()) == {"process-defect", "map-repository",
                                         "investigate-defects", "publish-batch-report"}
    assert all(s.attributes["langfuse.session.id"] == "B1" for s in spans)
    assert all("langfuse.observation.type" in s.attributes for s in spans)

    ticket_trace = next(t for t, n in trace_names.items() if n == "process-defect")
    ticket = [s for s in spans if s.trace_id == ticket_trace]
    root = next(s for s in ticket if s.parent_id is None)
    assert root.name == "process-defect" and root.kind == "span"
    assert json.loads(root.attributes["langfuse.observation.input"])["defectId"] == "D1"
    assert root.attributes["langfuse.trace.metadata.outcome"] == "plan_only"
    agents = [s for s in ticket if s.parent_id == root.span_id and s.kind == "agent"]
    assert sorted(a.name for a in agents) == ["analyze-defect", "format-repair"]
    analysis = next(a for a in agents if a.name == "analyze-defect")
    agent_input = json.loads(analysis.attributes["langfuse.observation.input"])
    assert agent_input["prompt"] == "PROMPT-1"
    assert agent_input["context"]["systemPrompt"] == "SYS-PROMPT"
    result_out = json.loads(analysis.attributes["langfuse.observation.output"])
    assert result_out["text"] == "FINAL" and result_out["structuredOutput"] == {"outcome": "plan_only"}

    children = [s for s in ticket if s.parent_id == analysis.span_id]
    kinds = [s.kind for s in children]
    assert kinds.count("generation") == 3  # 两个 model-turn + 一个 session-usage
    turns = sorted((s for s in children if s.name == "model-turn"), key=lambda s: s.start_ms)
    assert turns[0].end_ms >= turns[0].start_ms
    turn2 = json.loads(turns[1].attributes["langfuse.observation.input"])
    assert turn2[0]["role"] == "tool"  # 第二轮输入 = 上一轮工具结果
    usage = next(s for s in children if s.name == "session-usage")
    details = json.loads(usage.attributes["langfuse.observation.usage_details"])
    assert details["input"] == 100 and details["output"] == 20 and details["total"] == 170
    assert json.loads(usage.attributes["langfuse.observation.cost_details"]) == {"total": 0.5}

    tool = next(s for s in children if s.kind == "tool")
    assert tool.name == "tool:Read"
    assert tool.start_ms == 1000600 and tool.end_ms == 1001000
    tool_output = json.loads(tool.attributes["langfuse.observation.output"])
    assert tool_output[0]["path"] == "attachments/D1/01-shot.png"
    assert "data" not in json.dumps(tool_output[0]) or "base64" not in tool_output[0]
    assert len(json.dumps(tool_output)) < 500  # base64 未内联

    events = {s.name for s in children if s.kind == "event"}
    assert {"system-init", "system:compact_boundary", "timing"} <= events
    assert by_id[root.span_id].parent_id is None


# --- 投递 / 校验 / 清理 -------------------------------------------------------

def test_ship_run_is_idempotent_and_marks_synced(tmp_path, monkeypatch):
    _set_env(monkeypatch)
    run, _ = _make_run(tmp_path)
    sent: list[int] = []

    def fake_emit(spans, config):
        sent.append(len(spans))
        assert config.endpoint.endswith("/api/public/otel/v1/traces")
        assert config.headers()["Authorization"].startswith("Basic ")
        return len(spans)

    first = ship_run(run, emit=fake_emit, verify=lambda ids, cfg: True)
    assert first["status"] == "synced" and first["verified"] is True
    assert len(first["traces"]) == 4 and first["observations"] == sent[0]
    second = ship_run(run, emit=fake_emit, verify=lambda ids, cfg: True)
    assert second == first and len(sent) == 1
    forced = ship_run(run, force=True, emit=fake_emit, verify=lambda ids, cfg: True)
    assert forced["status"] == "synced" and len(sent) == 2


@pytest.mark.parametrize("prune", [True, False])
def test_resume_syncs_new_logs_and_verifies_new_traces(tmp_path, monkeypatch, prune):
    _set_env(monkeypatch)
    monkeypatch.setenv("BUGFIX_LANGFUSE_PRUNE", "1" if prune else "0")
    run, _ = _make_run(tmp_path)
    path = run / "logs/agent3-D1.full.jsonl"
    data = path.read_bytes()
    sent = []

    def emit(spans, cfg):
        sent.append(spans)
        return len(spans)

    monkeypatch.setattr(lf, "emit_spans", emit)
    monkeypatch.setattr(lf, "verify_traces", lambda ids, cfg: True)
    first = finalize_run(run)
    assert first["status"] == "synced"
    assert finalize_run(run) == first and len(sent) == 1

    path.parent.mkdir(exist_ok=True)
    with path.open("ab") as target:
        target.write(data.replace(b"PROMPT-1", b"RESUME-1"))
    assert prune_logs(run) == [] and path.exists()
    old_ids = {t["traceId"] for t in first["traces"]}
    monkeypatch.setattr(lf, "verify_traces", lambda ids, cfg: set(ids) <= old_ids)
    second = finalize_run(run)
    assert len(sent) == 2 and second["status"] == "sent_unverified"
    assert any("RESUME-1" in str(span.attributes) for span in sent[-1])
    assert path.exists()
    monkeypatch.setattr(lf, "verify_traces", lambda ids, cfg: True)
    retry = finalize_run(run)
    assert retry["status"] == "synced" and retry["traces"] == second["traces"]
    assert path.exists() == (not prune)


def test_prior_sync_without_snapshot_cannot_authorize_pruning(tmp_path, monkeypatch):
    _set_env(monkeypatch)
    run, _ = _make_run(tmp_path)
    lf.sync_path(run).write_text('{"status":"synced","verified":true}', encoding="utf-8")
    assert not prune_logs(run)
    monkeypatch.setattr(lf, "emit_spans", lambda spans, cfg: len(spans))
    monkeypatch.setattr(lf, "verify_traces", lambda ids, cfg: False)
    assert finalize_run(run)["status"] == "sent_unverified"
    assert (run / "logs/agent3-D1.full.jsonl").is_file()


def test_resume_round_invalidates_sync_even_with_identical_logs(tmp_path, monkeypatch):
    _set_env(monkeypatch)
    run, _ = _make_run(tmp_path)
    monkeypatch.setattr(lf, "emit_spans", lambda spans, cfg: len(spans))
    monkeypatch.setattr(lf, "verify_traces", lambda ids, cfg: True)
    first = ship_run(run)
    identity = run / "run-identity.json"
    previous = json.loads(identity.read_text(encoding="utf-8"))
    identity.write_text(json.dumps({**previous, "round": 2}), encoding="utf-8")
    assert prune_logs(run) == []
    second = ship_run(run)
    assert first["traces"] != second["traces"]
    assert second["verified"]


def test_new_log_during_sync_prevents_cleanup(tmp_path, monkeypatch):
    _set_env(monkeypatch)
    run, _ = _make_run(tmp_path)
    log = run / "logs/agent3-D1.full.jsonl"

    def emit(spans, cfg):
        with log.open("a", encoding="utf-8") as stream:
            stream.write('{"kind":"request","prompt":"another attempt"}\n')
        return len(spans)

    monkeypatch.setattr(lf, "emit_spans", emit)
    monkeypatch.setattr(lf, "verify_traces", lambda ids, cfg: True)
    finalize_run(run)
    assert log.exists()


def test_ship_failure_keeps_logs_and_finalize_does_not_prune(tmp_path, monkeypatch):
    _set_env(monkeypatch)
    run, _ = _make_run(tmp_path)

    def boom(spans, config):
        raise RuntimeError("network down")

    monkeypatch.setattr(lf, "emit_spans", boom)
    status = finalize_run(run, force=True)
    assert status["status"] == "failed" and "network down" in status["error"]
    assert (run / "logs" / "agent3-D1.full.jsonl").is_file()
    assert len(log_files(run)) == 9


def test_finalize_prunes_only_after_verification(tmp_path, monkeypatch):
    _set_env(monkeypatch)
    run, _ = _make_run(tmp_path)
    monkeypatch.setattr(lf, "emit_spans", lambda spans, config: len(spans))
    monkeypatch.setattr(lf, "verify_traces", lambda ids, config: True)
    status = finalize_run(run, force=True)
    assert status["status"] == "synced"
    assert status["prunedFiles"]
    for rel in ("logs/agent3-D1.full.jsonl", "logs/agent2-repository-map.full.jsonl",
                "agent2/groups/g1/attempts/c1/transcript.jsonl",
                "agent2/groups/g1/attempts/c1/response.json",
                "agent2/groups/g1/attempts/c1/parse-result.json",
                "agent2/groups/g1/attempts/c1/manifest.json",
                ".bugfix/analysis-responses/abc.json",
                "defects/D1/attempts/a1/checks/probe.log"):
        assert not (run / rel).exists(), rel
    for rel in ("analysis-report.json", "code-knowledge.json", "defect-batch.json",
                "run-identity.json", "defects/D1/latest.json",
                "defects/D1/attempts/a1/attempt.json", "defects/D1/attempts/a1/analysis.json",
                "agent2/groups/g1/latest.json", "agent2/progress.json",
                "attachments/D1/01-shot.png"):
        assert (run / rel).exists(), rel


def test_prune_dry_run_and_requires_synced(tmp_path, monkeypatch):
    _set_env(monkeypatch)
    run, _ = _make_run(tmp_path)
    planned = prune_logs(run, dry_run=True)
    assert "logs/agent3-D1.full.jsonl" in planned
    assert (run / "logs" / "agent3-D1.full.jsonl").is_file()

    # 未通过校验时 finalize 不清理
    monkeypatch.setattr(lf, "emit_spans", lambda spans, config: len(spans))
    monkeypatch.setattr(lf, "verify_traces", lambda ids, config: False)
    status = finalize_run(run, force=True)
    assert status["status"] == "sent_unverified"
    assert (run / "logs" / "agent3-D1.full.jsonl").is_file()
    assert "prunedFiles" not in status


def test_noop_without_config(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_LANGFUSE", "0")
    assert config_from_env() is None
    run, _ = _make_run(tmp_path)
    assert finalize_run(run) is None
    assert ship_run(run)["status"] == "disabled"
    assert prune_logs(run, dry_run=True)


def test_emit_spans_sends_basic_auth_otlp(tmp_path):
    captured: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            captured["path"] = self.path
            captured["auth"] = self.headers.get("Authorization")
            captured["content_type"] = self.headers.get("Content-Type")
            captured["body"] = self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        config = LangfuseConfig(f"http://127.0.0.1:{server.server_port}", "pk-1", "sk-1")
        run, _ = _make_run(tmp_path)
        spans = build_spans(run)
        assert emit_spans(spans, config) == len(spans)
    finally:
        server.shutdown()
        server.server_close()
    assert captured["path"] == "/api/public/otel/v1/traces"
    expected = base64.b64encode(b"pk-1:sk-1").decode("ascii")
    assert captured["auth"] == f"Basic {expected}"
    assert "protobuf" in captured["content_type"]
    assert captured["body"]
