"""Langfuse 日志同步：全量日志、span 构建、投递/校验、清理门禁。"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from contextlib import contextmanager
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
    "LANGFUSE_PROJECT_ID": "proj-test",
}


@pytest.fixture(autouse=True)
def _clear_langfuse_caches():
    lf._PROJECT_ID_CACHE.clear()
    lf._V4_READ_UNAVAILABLE.clear()
    yield
    lf._PROJECT_ID_CACHE.clear()
    lf._V4_READ_UNAVAILABLE.clear()


def _set_env(monkeypatch, *, media: bool = False) -> None:
    monkeypatch.setenv("BUGFIX_LANGFUSE", "1")
    monkeypatch.setenv("BUGFIX_LANGFUSE_MEDIA", "1" if media else "0")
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
        headers = config.headers()
        assert headers["Authorization"] == "Bearer sk-lf-test"
        assert headers["langfuse-project-id"] == "proj-test"
        assert headers["x-langfuse-ingestion-version"] == "4"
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


def test_emit_spans_sends_v4_auth_otlp(tmp_path):
    captured: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            captured["path"] = self.path
            captured["auth"] = self.headers.get("Authorization")
            captured["project"] = self.headers.get("langfuse-project-id")
            captured["version"] = self.headers.get("x-langfuse-ingestion-version")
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
        config = LangfuseConfig(f"http://127.0.0.1:{server.server_port}", "pk-1", "sk-1", project_id="proj-1")
        run, _ = _make_run(tmp_path)
        spans = build_spans(run)
        assert emit_spans(spans, config) == len(spans)
    finally:
        server.shutdown()
        server.server_close()
    assert captured["path"] == "/api/public/otel/v1/traces"
    assert captured["auth"] == "Bearer sk-1"
    assert captured["project"] == "proj-1"
    assert captured["version"] == "4"
    assert "protobuf" in captured["content_type"]
    assert captured["body"]


# --- v4 配置 / 属性传播 / 读接口 / media ---------------------------------------

class _Router(BaseHTTPRequestHandler):
    """本地假 Langfuse：路由表由 ``server.routes`` 提供。"""

    def _handle(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        server = self.server
        server.requests.append({
            "method": method, "path": self.path,
            "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body,
        })
        route = None
        for (m, prefix), handler in server.routes.items():
            if m == method and self.path.startswith(prefix):
                route = handler
                break
        if route is None:
            payload = b'{"message":"not found"}'
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        status, content_type, payload = route(self.path, body, self.headers)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def log_message(self, *args):
        return


@contextmanager
def _fake_langfuse(routes):
    server = HTTPServer(("127.0.0.1", 0), _Router)
    server.routes = routes
    server.requests = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def _json_response(payload, status: int = 200):
    data = json.dumps(payload).encode("utf-8")
    return lambda path, body, headers: (status, "application/json", data)


def test_config_headers_and_env_overrides(monkeypatch):
    _set_env(monkeypatch)
    config = config_from_env()
    assert config is not None
    assert config.project_id == "proj-test"
    headers = config.headers()
    assert headers["Authorization"] == "Bearer sk-lf-test"
    assert headers["langfuse-project-id"] == "proj-test"
    assert headers["x-langfuse-ingestion-version"] == "4"
    assert headers["Content-Type"] == "application/x-protobuf"
    assert "language" not in config.auth_headers()
    assert "x-langfuse-ingestion-version" not in config.auth_headers()

    monkeypatch.setenv("LANGFUSE_INGESTION_VERSION", "")
    monkeypatch.delenv("LANGFUSE_PROJECT_ID", raising=False)
    stripped = config_from_env()
    assert stripped is not None and stripped.project_id is None
    assert "x-langfuse-ingestion-version" not in stripped.headers()
    assert "langfuse-project-id" not in stripped.headers()


def test_resolve_project_id_discovers_and_caches():
    routes = {
        ("GET", "/api/public/projects"): _json_response({"data": [{"id": "pid-discovered"}]}),
    }
    with _fake_langfuse(routes) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        config = LangfuseConfig(base, "pk-1", "sk-1")
        assert lf.resolve_project_id(config) == "pid-discovered"
        assert lf.resolve_project_id(config) == "pid-discovered"
        assert len([r for r in server.requests if r["path"] == "/api/public/projects"]) == 1
        routes[("GET", "/api/public/projects")] = _json_response({"data": [{"id": "other"}]})
        assert lf.resolve_project_id(LangfuseConfig(base, "pk-2", "sk-2")) == "other"
        routes[("GET", "/api/public/projects")] = _json_response({"data": [{"id": "a"}, {"id": "b"}]})
        assert lf.resolve_project_id(LangfuseConfig(base, "pk-3", "sk-3")) is None


def test_all_spans_carry_trace_level_attributes(tmp_path):
    run, _shot = _make_run(tmp_path)
    spans = build_spans(run)
    assert spans
    for span in spans:
        attrs = span.attributes
        assert attrs["langfuse.session.id"] == "B1"
        assert attrs["langfuse.trace.name"]
        assert attrs["langfuse.trace.metadata.batchId"] == "B1"
        assert attrs["langfuse.version"]
        if attrs["langfuse.trace.name"] in ("process-defect", "investigate-defects", "map-repository"):
            assert attrs.get("langfuse.trace.tags")
    ticket_span = next(s for s in spans if s.attributes["langfuse.trace.name"] == "process-defect")
    assert set(ticket_span.attributes["langfuse.trace.tags"]) == {"agent3", "analysis"}
    root = next(s for s in spans if s.parent_id is None and s.attributes["langfuse.trace.name"] == "process-defect")
    assert "langfuse.trace.input" in root.attributes and "langfuse.trace.output" in root.attributes
    for child in spans:
        if child is not root and child.attributes["langfuse.trace.name"] == "process-defect":
            assert "langfuse.trace.input" not in child.attributes


def test_fetch_trace_prefers_v4_observations_api():
    tid = "a" * 32
    routes = {
        ("GET", "/api/public/v2/observations"): _json_response({"data": [{"id": "obs-1", "traceId": tid}], "meta": {}}),
    }
    with _fake_langfuse(routes) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        config = LangfuseConfig(base, "pk-1", "sk-1", project_id="proj-1")
        assert lf.fetch_trace(tid, config) is not None
        paths = [r["path"] for r in server.requests]
        assert len(paths) == 1 and paths[0].startswith("/api/public/v2/observations?")
        assert f"traceId={tid}" in paths[0]
        assert "fields=core" in paths[0]
        headers = server.requests[0]["headers"]
        assert headers["authorization"] == "Bearer sk-1"
        assert headers["langfuse-project-id"] == "proj-1"


def test_fetch_trace_falls_back_to_v3_when_v4_not_available():
    tid = "b" * 32
    v4_missing = _json_response(
        {"message": "The observations v2 API is only available in a Langfuse v4 write mode."}, status=404)
    routes = {
        ("GET", "/api/public/v2/observations"): v4_missing,
        ("GET", f"/api/public/traces/{tid}"): _json_response({"id": tid}),
    }
    with _fake_langfuse(routes) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        config = LangfuseConfig(base, "pk-1", "sk-1", project_id="proj-1")
        assert lf.fetch_trace(tid, config) == {"id": tid}
        assert lf.fetch_trace(tid, config) == {"id": tid}
        v2_calls = [r for r in server.requests if r["path"].startswith("/api/public/v2/observations")]
        v3_calls = [r for r in server.requests if r["path"].startswith("/api/public/traces/")]
        assert len(v2_calls) == 1 and len(v3_calls) == 2
        assert v3_calls[0]["headers"]["authorization"] == "Bearer sk-1"


def test_wrong_trace_cannot_authorize_pruning():
    route = ("GET", "/api/public/v2/observations")
    routes = {route: _json_response({"data": [{"traceId": "other"}]})}
    with _fake_langfuse(routes) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        config = LangfuseConfig(base, "pk-1", "sk-1", verify_timeout=0, project_id="one")
        assert not lf.verify_traces(["expected"], config)
        routes[route] = _json_response({"message": "write mode"}, status=404)
        routes[("GET", "/api/public/traces/expected")] = _json_response({"id": "other"})
        assert not lf.verify_traces(["expected"], config)
        routes[route] = _json_response({"data": [{"traceId": "expected"}]})
        assert lf.fetch_trace("expected", LangfuseConfig(base, "pk-2", "sk-2", project_id="two"))


def test_fetch_trace_v4_missing_row_does_not_fall_back():
    tid = "c" * 32
    routes = {
        ("GET", "/api/public/v2/observations"): _json_response({"data": [], "meta": {}}),
        ("GET", f"/api/public/traces/{tid}"): _json_response({"id": tid}),
    }
    with _fake_langfuse(routes) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        config = LangfuseConfig(base, "pk-1", "sk-1", project_id="proj-1")
        assert lf.fetch_trace(tid, config) is None
        assert not any(r["path"].startswith("/api/public/traces/") for r in server.requests)


def test_media_upload_replaces_image_with_token(tmp_path):
    shot = b"\x89PNG\r\n\x1a\nfake-image-bytes"
    media_id = "media-123"
    with _fake_langfuse({}) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        server.routes = {
            ("POST", "/api/public/media"): _json_response(
                {"mediaId": media_id, "uploadUrl": f"{base}/s3/upload"}),
            ("PUT", "/s3/upload"): lambda path, body, headers: (200, "text/plain", b""),
            ("PATCH", f"/api/public/media/{media_id}"): _json_response({"message": "OK"}),
        }
        config = LangfuseConfig(base, "pk-1", "sk-1", project_id="proj-1")
        from bugfix_platform.sdk.langfuse_media import LangfuseMedia, media_token

        media = LangfuseMedia(config)
        run, _ = _make_run(tmp_path)
        spans = build_spans(run, media=media)
        assert media.stats()["uploaded"] == 1
        token = media_token("image/png", media_id)
        assert any(token in json.dumps(s.attributes) for s in spans)
        assert not any("base64" in json.dumps(s.attributes) for s in spans)
        post = next(r for r in server.requests if r["method"] == "POST")
        payload = json.loads(post["body"].decode("utf-8"))
        assert payload["contentType"] == "image/png"
        assert payload["contentLength"] == len(shot)
        assert payload["sha256Hash"] == base64.b64encode(hashlib.sha256(shot).digest()).decode("ascii")
        assert payload["field"] == "output"
        put = next(r for r in server.requests if r["method"] == "PUT")
        assert put["body"] == shot
        assert put["headers"]["x-amz-checksum-sha256"] == payload["sha256Hash"]
        patch = next(r for r in server.requests if r["method"] == "PATCH")
        assert json.loads(patch["body"].decode("utf-8"))["uploadHttpStatus"] == 200


def test_media_upload_dedupes_and_falls_back_on_failure(tmp_path):
    routes = {
        ("POST", "/api/public/media"): _json_response({"mediaId": "existing", "uploadUrl": None}),
    }
    with _fake_langfuse(routes) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        config = LangfuseConfig(base, "pk-1", "sk-1", project_id="proj-1")
        from bugfix_platform.sdk.langfuse_media import LangfuseMedia

        media = LangfuseMedia(config)
        assert media.upload("1" * 32, "output", "image/png", b"same-bytes") == "existing"
        assert media.stats()["reused"] == 1
        # 同内容命中本地缓存，不再请求
        assert media.upload("2" * 32, "output", "image/png", b"same-bytes") == "existing"
        assert len([r for r in server.requests if r["method"] == "POST"]) == 1
        assert media.upload("1" * 32, "output", "application/pdf", b"pdf") is None
        assert media.upload("1" * 32, "output", "image/png", b"") is None
        assert media.stats()["skipped"] == 2

    failing = {("POST", "/api/public/media"): _json_response({"message": "boom"}, status=500)}
    with _fake_langfuse(failing) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        config = LangfuseConfig(base, "pk-1", "sk-1", project_id="proj-1")
        from bugfix_platform.sdk.langfuse_media import LangfuseMedia

        media = LangfuseMedia(config)
        run, _ = _make_run(tmp_path)
        spans = build_spans(run, media=media)
        assert media.stats()["failed"] == 1
        tool = next(s for s in spans if s.kind == "tool")
        output = json.loads(tool.attributes["langfuse.observation.output"])
        assert output[0]["path"] == "attachments/D1/01-shot.png"


def test_ship_run_uploads_media_and_records_stats(tmp_path, monkeypatch):
    media_id = "media-xyz"
    routes = {
        ("POST", "/api/public/media"): _json_response({"mediaId": media_id, "uploadUrl": None}),
        ("POST", "/api/public/otel/v1/traces"): lambda path, body, headers: (200, "application/json", b"{}"),
    }
    with _fake_langfuse(routes) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        _set_env(monkeypatch, media=True)
        monkeypatch.setenv("LANGFUSE_BASE_URL", base)
        run, _ = _make_run(tmp_path)
        status = ship_run(run, verify=lambda ids, cfg: True)
        assert status["status"] == "synced"
        assert status["media"] == {"uploaded": 0, "reused": 1, "failed": 0, "skipped": 0}
        otlp = next(r for r in server.requests if r["path"] == "/api/public/otel/v1/traces")
        assert otlp["headers"]["authorization"] == "Bearer sk-lf-test"
        assert otlp["headers"]["langfuse-project-id"] == "proj-test"
        assert otlp["headers"]["x-langfuse-ingestion-version"] == "4"
        from bugfix_platform.sdk.langfuse_media import media_token

        assert media_token("image/png", media_id).encode("utf-8") in otlp["body"]
        # 已同步且快照一致时不再触网
        before = len(server.requests)
        assert ship_run(run, verify=lambda ids, cfg: True) == status
        assert len(server.requests) == before


def test_finalize_run_v4_media_upload_prunes_logs(tmp_path, monkeypatch):
    media_id = "media-final"
    from urllib.parse import parse_qs, urlsplit

    def observations(path, body, headers):
        tid = parse_qs(urlsplit(path).query)["traceId"][0]
        return _json_response({"data": [{"id": "obs-1", "traceId": tid}]})(path, body, headers)

    routes = {
        ("POST", "/api/public/media"): _json_response({"mediaId": media_id, "uploadUrl": None}),
        ("POST", "/api/public/otel/v1/traces"): lambda path, body, headers: (200, "application/json", b"{}"),
        ("GET", "/api/public/v2/observations"): observations,
    }
    with _fake_langfuse(routes) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        _set_env(monkeypatch, media=True)
        monkeypatch.setenv("LANGFUSE_BASE_URL", base)
        monkeypatch.setenv("BUGFIX_LANGFUSE_PRUNE", "1")
        monkeypatch.setenv("BUGFIX_LANGFUSE_VERIFY_TIMEOUT", "3")
        run, _ = _make_run(tmp_path)
        status = finalize_run(run)
        assert status is not None and status["status"] == "synced"
        assert status["media"]["reused"] == 1
        assert status["prunedFiles"]
        assert not (run / "logs" / "agent3-D1.full.jsonl").exists()
        assert (run / "attachments" / "D1" / "01-shot.png").exists()
        from bugfix_platform.sdk.langfuse_media import media_token

        otlp = next(r for r in server.requests if r["path"] == "/api/public/otel/v1/traces")
        assert media_token("image/png", media_id).encode("utf-8") in otlp["body"]
        v4 = next(r for r in server.requests if r["path"].startswith("/api/public/v2/observations"))
        assert v4["headers"]["langfuse-project-id"] == "proj-test"


def test_media_env_controls_skip_oversize_and_disable(tmp_path, monkeypatch):
    routes = {
        ("POST", "/api/public/media"): _json_response({"mediaId": "m1", "uploadUrl": None}),
    }
    with _fake_langfuse(routes) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        config = LangfuseConfig(base, "pk-1", "sk-1", project_id="proj-1")
        from bugfix_platform.sdk.langfuse_media import LangfuseMedia

        monkeypatch.setenv("BUGFIX_LANGFUSE_MEDIA_MAX_BYTES", "10")
        media = LangfuseMedia(config)
        assert media.upload("1" * 32, "output", "image/png", b"x" * 11) is None
        assert media.stats()["skipped"] == 1 and not server.requests

        _set_env(monkeypatch, media=False)
        monkeypatch.setenv("LANGFUSE_BASE_URL", base)
        run, _ = _make_run(tmp_path)
        status = ship_run(run, emit=lambda spans, cfg: len(spans), verify=lambda ids, cfg: True)
        assert "media" not in status
        assert not server.requests
