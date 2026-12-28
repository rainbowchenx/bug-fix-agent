"""Ship run logs to the self-hosted Langfuse instance over OTLP/HTTP.

只上传日志内容（observation 属性的 JSON 字符串），不调用 ``/api/public/media``、
不上传任何文件；图片类 base64 在 span 构建阶段替换成本地引用。同步成功并且校验
通过后，``prune_logs`` 才删除本地的"日志类"文件，交付物与状态始终保留。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from bugfix_platform.run_artifacts import store_lock

SYNC_FILE = "langfuse-sync.json"
FULL_SUFFIX = ".full.jsonl"
_FALSE = ("0", "false", "no", "off")
_LOG_NAMES = ("transcript.jsonl", "response.json", "repair-response.json",
              "parse-result.json", "manifest.json")


@dataclass(frozen=True)
class LangfuseConfig:
    base_url: str
    public_key: str
    secret_key: str
    verify_timeout: float = 30.0

    @property
    def endpoint(self) -> str:
        return self.base_url.rstrip("/") + "/api/public/otel/v1/traces"

    def headers(self) -> dict[str, str]:
        token = base64.b64encode(f"{self.public_key}:{self.secret_key}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}", "Content-Type": "application/x-protobuf"}


@dataclass
class SpanSpec:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    kind: str
    start_ms: int
    end_ms: int
    attributes: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    status_message: str | None = None


def _flag(name: str, default: bool = True) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw not in _FALSE


def config_from_env() -> LangfuseConfig | None:
    """环境变量齐全且未显式关闭才启用；缺失即 Noop（绝不默认公网地址）。"""
    if not _flag("BUGFIX_LANGFUSE"):
        return None
    base = (os.environ.get("LANGFUSE_BASE_URL") or os.environ.get("LANGFUSE_HOST") or "").strip()
    public = (os.environ.get("LANGFUSE_PUBLIC_KEY") or "").strip()
    secret = (os.environ.get("LANGFUSE_SECRET_KEY") or "").strip()
    if not (base and public and secret):
        return None
    try:
        timeout = float(os.environ.get("BUGFIX_LANGFUSE_VERIFY_TIMEOUT", "30"))
    except ValueError:
        timeout = 30.0
    return LangfuseConfig(base, public, secret, timeout if timeout > 0 else 30.0)


def capture_enabled() -> bool:
    """TraceRecorder 是否需要额外落一份全量日志（``*.full.jsonl``）。"""
    return config_from_env() is not None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sync_path(run_dir: Path) -> Path:
    return Path(run_dir) / SYNC_FILE


def read_sync(run_dir: Path) -> dict[str, Any]:
    path = sync_path(run_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_sync(run_dir: Path, payload: dict[str, Any]) -> None:
    path = sync_path(run_dir)
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


# --- OTLP export -------------------------------------------------------------

def _otel_attributes(attrs: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in attrs.items():
        if value is None:
            continue
        if isinstance(value, (str, bool, int, float)):
            out[key] = value
        elif isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
            out[key] = list(value)
        else:
            out[key] = json.dumps(value, ensure_ascii=False, default=str)
    return out


def emit_spans(spans: Sequence[SpanSpec], config: LangfuseConfig) -> int:
    """把 SpanSpec 转成 OTLP span 发到 Langfuse；返回发送条数（失败抛异常）。"""
    from opentelemetry.context import Context
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.trace import (
        NonRecordingSpan, SpanContext, SpanKind, Status, StatusCode, TraceFlags, set_span_in_context,
    )

    provider = TracerProvider(
        resource=Resource.create({"service.name": "bugfix-agent-platform"}),
        id_generator=_ForcedIdGenerator(),
    )
    exporter = OTLPSpanExporter(endpoint=config.endpoint, headers=config.headers(), timeout=30)
    provider.add_span_processor(BatchSpanProcessor(exporter, max_export_batch_size=200))
    tracer = provider.get_tracer("bugfix_platform.langfuse")
    try:
        for spec in spans:
            if spec.parent_id:
                parent = SpanContext(
                    trace_id=int(spec.trace_id, 16),
                    span_id=int(spec.parent_id, 16),
                    is_remote=True,
                    trace_flags=TraceFlags(0x01),
                )
                context = set_span_in_context(NonRecordingSpan(parent))
            else:
                context = Context()
            # 显式指定 trace/span id，重发幂等；OTel SDK 没暴露参数，构造后重设不现实，
            # 所以用 scope 级 context 变量交给自定义 id 生成器。
            token_t = _FORCED_TRACE_ID.set(spec.trace_id)
            token_s = _FORCED_SPAN_ID.set(spec.span_id)
            try:
                span = tracer.start_span(
                    spec.name, context=context, kind=SpanKind.INTERNAL,
                    start_time=spec.start_ms * 1_000_000,
                )
            finally:
                _FORCED_TRACE_ID.reset(token_t)
                _FORCED_SPAN_ID.reset(token_s)
            for key, value in _otel_attributes(spec.attributes).items():
                span.set_attribute(key, value)
            if spec.status == "error":
                span.set_status(Status(StatusCode.ERROR, spec.status_message or ""))
            else:
                span.set_status(Status(StatusCode.OK))
            span.end(end_time=max(spec.end_ms, spec.start_ms) * 1_000_000)
        provider.force_flush(timeout_millis=60_000)
    finally:
        provider.shutdown()
    return len(spans)


# Deterministic ids: the tracer provider's generator reads these per start_span.
from contextvars import ContextVar  # noqa: E402

_FORCED_TRACE_ID: ContextVar[str | None] = ContextVar("langfuse_trace_id", default=None)
_FORCED_SPAN_ID: ContextVar[str | None] = ContextVar("langfuse_span_id", default=None)


class _ForcedIdGenerator:
    """重发幂等：显式设置的 trace/span id 优先，否则交由 OTel 随机生成。"""

    def __init__(self) -> None:
        from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

        self._random = RandomIdGenerator()

    def generate_trace_id(self) -> int:
        forced = _FORCED_TRACE_ID.get()
        return int(forced, 16) if forced else self._random.generate_trace_id()

    def generate_span_id(self) -> int:
        forced = _FORCED_SPAN_ID.get()
        return int(forced, 16) if forced else self._random.generate_span_id()

    def is_trace_id_random(self) -> bool:
        return _FORCED_TRACE_ID.get() is None


# --- verification ------------------------------------------------------------

def fetch_trace(trace_id: str, config: LangfuseConfig) -> dict[str, Any] | None:
    token = base64.b64encode(f"{config.public_key}:{config.secret_key}".encode("utf-8")).decode("ascii")
    url = f"{config.base_url.rstrip('/')}/api/public/traces/{trace_id}"
    request = urllib.request.Request(url, headers={"Authorization": f"Basic {token}"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


def verify_traces(trace_ids: Sequence[str], config: LangfuseConfig) -> bool:
    """轮询确认每条 trace 都能读到（v3 服务读接口有短暂入库延迟）。"""
    deadline = time.monotonic() + config.verify_timeout
    pending = set(trace_ids)
    while True:
        for trace_id in list(pending):
            if fetch_trace(trace_id, config) is not None:
                pending.discard(trace_id)
        if not pending:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(1.5)


# --- ship / prune ------------------------------------------------------------

def _snapshot(run: Path, logs: Sequence[Path]) -> str:
    """A batch directory survives resume. Bind verification to this round and its files."""
    digest = hashlib.sha256()
    for path in [run / "run-identity.json", run / "analysis-report.json"]:
        if path.is_file():
            digest.update(path.read_bytes())
        digest.update(b"\0")
    for path in sorted(logs):
        digest.update(path.relative_to(run).as_posix().encode("utf-8") + b"\0")
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def ship_run(
    run_dir: str | Path,
    *,
    force: bool = False,
    config: LangfuseConfig | None = None,
    emit: Callable[[Sequence[SpanSpec], LangfuseConfig], int] | None = None,
    verify: Callable[[Sequence[str], LangfuseConfig], bool] | None = None,
) -> dict[str, Any]:
    from bugfix_platform.sdk.langfuse_spans import build_spans

    run = Path(run_dir)
    cfg = config if config is not None else config_from_env()
    existing = read_sync(run)
    if cfg is None:
        return existing or {"status": "disabled"}
    snapshot = _snapshot(run, log_files(run))
    if not force and existing.get("status") == "synced" and existing.get("snapshot") == snapshot:
        return existing
    spans = build_spans(run, snapshot=snapshot)
    if not spans:
        payload = {"status": "empty", "sentAt": _now_iso()}
        _write_sync(run, payload)
        return payload
    by_trace: dict[str, str] = {}
    for spec in spans:
        by_trace.setdefault(spec.trace_id, str(spec.attributes.get("langfuse.trace.name") or spec.name))
    trace_ids = sorted(by_trace)
    try:
        (emit or emit_spans)(spans, cfg)
    except Exception as err:  # noqa: BLE001 — 上报失败不能影响 run
        payload = {
            "status": "failed", "batchId": run.name, "observations": len(spans),
            "error": f"{type(err).__name__}: {err}", "attemptedAt": _now_iso(),
        }
        _write_sync(run, payload)
        return payload
    try:
        verified = bool((verify or verify_traces)(trace_ids, cfg))
    except Exception:  # noqa: BLE001
        verified = False
    payload = {
        "status": "synced" if verified else "sent_unverified",
        "snapshot": snapshot,
        "batchId": run.name,
        "observations": len(spans),
        "traces": [{"traceId": tid, "name": by_trace[tid]} for tid in trace_ids],
        "verified": verified,
        "sentAt": _now_iso(),
    }
    if verified:
        payload["verifiedAt"] = payload["sentAt"]
    _write_sync(run, payload)
    return payload


def log_files(run_dir: str | Path) -> list[Path]:
    """迁移后应当删除的"日志类"文件；交付物与状态不在其中。"""
    run = Path(run_dir)
    found: list[Path] = []
    logs = run / "logs"
    if logs.is_dir():
        found.extend(p for p in sorted(logs.glob("*.jsonl")) if p.is_file())
    attempts = run / "agent2" / "groups"
    if attempts.is_dir():
        for attempt in attempts.glob("*/attempts/*"):
            for name in _LOG_NAMES:
                candidate = attempt / name
                if candidate.is_file():
                    found.append(candidate)
    responses = run / ".bugfix" / "analysis-responses"
    if responses.is_dir():
        found.extend(p for p in sorted(responses.glob("*.json")) if p.is_file())
    defects = run / "defects"
    if defects.is_dir():
        for checks in defects.glob("*/attempts/*/checks"):
            if checks.is_dir():
                found.extend(p for p in sorted(checks.rglob("*")) if p.is_file())
    return found


def prune_logs(run_dir: str | Path, *, dry_run: bool = False, force: bool = False) -> list[str]:
    """Only remove a verified snapshot. An explicit CLI --force bypasses verification."""
    run = Path(run_dir)
    if dry_run:
        return [path.relative_to(run).as_posix() for path in log_files(run)]
    with store_lock(run):
        targets = log_files(run)
        if not targets:
            return []
        status = read_sync(run)
        if not force and (status.get("status") != "synced" or status.get("snapshot") != _snapshot(run, targets)):
            return []
        removed = _remove_logs(run, targets)
        if removed and not force:
            if len(removed) == len(targets):
                status["snapshot"] = _snapshot(run, [])
            _write_sync(run, {**status, "prunedFiles": removed, "prunedAt": _now_iso()})
        return removed


def _remove_logs(run: Path, targets: Sequence[Path]) -> list[str]:
    removed: list[str] = []
    parents: set[Path] = set()
    for path in targets:
        rel = path.relative_to(run).as_posix()
        try:
            path.unlink()
        except OSError:
            continue
        removed.append(rel)
        parents.add(path.parent)
    for directory in sorted(parents, key=lambda p: len(p.parts), reverse=True):
        try:
            directory.rmdir()
        except OSError:
            pass
    return removed


def finalize_run(run_dir: str | Path, *, force: bool = False) -> dict[str, Any] | None:
    """run 收尾钩子：同步日志 → 校验通过且开启时清理本地日志。永不抛异常。"""
    if config_from_env() is None:
        return None
    run = Path(run_dir)
    if not run.is_dir():
        return None
    try:
        status = ship_run(run, force=force)
        if status.get("status") == "synced" and _flag("BUGFIX_LANGFUSE_PRUNE", True):
            if prune_logs(run):
                status = read_sync(run)
        return status
    except Exception as err:  # noqa: BLE001 — 收尾失败只记录
        payload = {**read_sync(run), "status": "failed", "error": f"{type(err).__name__}: {err}"}
        _write_sync(run, payload)
        return payload
