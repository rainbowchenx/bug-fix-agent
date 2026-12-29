"""Build Langfuse span specs from a run's artifact directory and full-fidelity logs."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from bugfix_platform.sdk.langfuse_export import FULL_SUFFIX, SpanSpec

_UNSET = object()
_FALSE = ("0", "false", "no", "off")

_TRACE_ROOTS = {
    "map": ("map-repository", "build-repository-map"),
    "group": ("investigate-defects", "investigate-defects"),
    "ticket": ("process-defect", "process-defect"),
    "report": ("publish-batch-report", "publish-batch-report"),
}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _hex_id(seed: str, length: int) -> str:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]
    return "1" + digest[1:] if set(digest) == {"0"} else digest


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _platform_version() -> str:
    try:
        from bugfix_platform._version import __version__

        return __version__
    except Exception:  # noqa: BLE001
        return "unknown"


def _batch_id(run: Path) -> str:
    identity = _load_json(run / "run-identity.json")
    if isinstance(identity, dict) and identity.get("batchId"):
        return str(identity["batchId"])
    return run.name


def _attachment_index(run: Path) -> dict[str, dict[str, Any]]:
    """sha256 → 本地附件引用（图片 base64 在 span 里只留引用，不内联字节）。"""
    index: dict[str, dict[str, Any]] = {}
    attachments = run / "attachments"
    if not attachments.is_dir():
        return index
    for path in sorted(attachments.rglob("*")):
        if not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        index[hashlib.sha256(raw).hexdigest()] = {
            "path": path.relative_to(run).as_posix(),
            "bytes": len(raw),
        }
    return index


def _image_reference(
    block: dict[str, Any],
    attachments: dict[str, dict[str, Any]],
    *,
    trace_id: str | None = None,
    field: str = "output",
    media: Any = None,
) -> Any:
    source = block.get("source") if isinstance(block.get("source"), dict) else block
    data = source.get("data")
    if not isinstance(data, str):
        return block
    try:
        raw = base64.b64decode(data, validate=False)
    except Exception:  # noqa: BLE001
        return block
    digest = hashlib.sha256(raw).hexdigest()
    media_type = source.get("media_type") or block.get("media_type") or "application/octet-stream"
    if media is not None and trace_id:
        media_id = media.upload(trace_id, field, media_type, raw)
        if media_id:
            from bugfix_platform.sdk.langfuse_media import media_token, normalize_media_type

            return media_token(normalize_media_type(media_type), media_id)
    ref: dict[str, Any] = {
        "type": "image",
        "mediaType": media_type,
        "sha256": digest,
        "bytes": len(raw),
        "contentRef": "local attachment (base64 omitted from Langfuse)",
    }
    local = attachments.get(digest)
    if local:
        ref["path"] = local["path"]
        ref["localBytes"] = local["bytes"]
    return ref


def _normalize_content(
    value: Any,
    attachments: dict[str, dict[str, Any]],
    *,
    trace_id: str | None = None,
    field: str = "output",
    media: Any = None,
) -> Any:
    """把 tool_result 内容里的图片 base64 换成 media token 或本地引用，其余内容原样保留。"""
    if isinstance(value, dict):
        kind = value.get("type")
        source = value.get("source")
        if kind == "image" or (isinstance(source, dict) and source.get("type") == "base64"):
            return _image_reference(value, attachments, trace_id=trace_id, field=field, media=media)
        if isinstance(value.get("content"), (list, dict)):
            return {**value, "content": _normalize_content(
                value["content"], attachments, trace_id=trace_id, field=field, media=media,
            )}
        return {k: _normalize_content(v, attachments, trace_id=trace_id, field=field, media=media)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_content(item, attachments, trace_id=trace_id, field=field, media=media)
                for item in value]
    return value


def _record_ms(record: dict[str, Any], default_ms: int) -> int:
    value = record.get("ts")
    if isinstance(value, (int, float)) and value > 0:
        return int(value * 1000)
    stamp = record.get("timestamp")
    if isinstance(stamp, (int, float)) and stamp > 0:
        return int(stamp * 1000)
    return default_ms


def _read_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return records
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _split_segments(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 ``request`` 记录切分一次 recorder 的多段 query 会话。"""
    segments: list[dict[str, Any]] = []
    context: dict[str, Any] = {}
    current: dict[str, Any] | None = None
    for record in records:
        kind = record.get("kind")
        if kind == "context":
            context = {k: v for k, v in record.items() if k not in ("kind", "t", "ts", "phase")}
            if current is not None:
                current["context"] = dict(context)
            continue
        if kind == "request":
            if current is not None:
                segments.append(current)
            current = {"request": record, "events": [], "context": dict(context)}
            continue
        if current is not None:
            current["events"].append(record)
    if current is not None:
        segments.append(current)
    return segments


def _usage_details(usage: Any) -> dict[str, int]:
    if not isinstance(usage, dict):
        return {}
    def pick(*keys: str) -> int:
        for key in keys:
            value = usage.get(key)
            if isinstance(value, int) and value > 0:
                return value
        return 0
    nested = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
    values = {
        "input": pick("input_tokens", "prompt_tokens"),
        "output": pick("output_tokens", "completion_tokens"),
        "cache_read_input_tokens": pick("cache_read_input_tokens"),
        "cache_creation_input_tokens": pick(
            "cache_creation_input_tokens", "claude_cache_creation_5_m_tokens",
            "claude_cache_creation_1_h_tokens",
        ),
    }
    if not values["cache_creation_input_tokens"] and nested:
        values["cache_creation_input_tokens"] = sum(
            int(v) for v in nested.values() if isinstance(v, int)
        )
    result = {k: v for k, v in values.items() if v}
    if result:
        result["total"] = sum(result.values())
    return result


_AGENT_NAMES = (
    ("format repair", "format-repair"),
    ("salvage", "salvage-analysis"),
    ("disposition", "analysis-disposition"),
    ("closing", "analysis-closing"),
    ("repository map", "cartography-repository-map"),
    ("investigation", "investigate-defects"),
    ("without optional integrations", "repair-defect"),
    ("without analysis session", "repair-defect"),
    ("report recovery", "repair-report-recovery"),
    ("repair", "repair-defect"),
    ("analysis retry", "analyze-defect"),
    ("analysis", "analyze-defect"),
)


def _agent_span_name(phase: str) -> str:
    text = (phase or "").strip().lower()
    for needle, name in _AGENT_NAMES:
        if needle in text:
            return name
    cleaned = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return cleaned or "agent-session"


def _base_attrs(
    trace_name: str,
    session_id: str,
    *,
    root: bool = False,
    metadata: dict[str, Any] | None = None,
    tags: Sequence[str] = (),
    trace_input: Any = _UNSET,
    trace_output: Any = _UNSET,
    version: str | None = None,
) -> dict[str, Any]:
    """trace 级属性在 v4 observations-first 模型下必须出现在每个 span 上。"""
    attrs: dict[str, Any] = {
        "langfuse.trace.name": trace_name,
        "langfuse.session.id": session_id,
        "session.id": session_id,
    }
    if version:
        attrs["langfuse.version"] = version
    if tags:
        attrs["langfuse.trace.tags"] = list(tags)
    for key, value in (metadata or {}).items():
        if value is None:
            continue
        attrs[f"langfuse.trace.metadata.{key}"] = value if isinstance(value, str) else _json(value)
    if root:
        if trace_input is not _UNSET and trace_input is not None:
            attrs["langfuse.trace.input"] = _json(trace_input)
        if trace_output is not _UNSET and trace_output is not None:
            attrs["langfuse.trace.output"] = _json(trace_output)
    return attrs


def _obs_attrs(
    *,
    type_: str,
    input_value: Any = _UNSET,
    output_value: Any = _UNSET,
    metadata: dict[str, Any] | None = None,
    model: str | None = None,
    usage_details: dict[str, int] | None = None,
    cost_details: dict[str, float] | None = None,
    level: str | None = None,
    status_message: str | None = None,
) -> dict[str, Any]:
    attrs: dict[str, Any] = {"langfuse.observation.type": type_}
    if input_value is not _UNSET and input_value is not None:
        attrs["langfuse.observation.input"] = _json(input_value)
    if output_value is not _UNSET and output_value is not None:
        attrs["langfuse.observation.output"] = _json(output_value)
    for key, value in (metadata or {}).items():
        if value is None:
            continue
        attrs[f"langfuse.observation.metadata.{key}"] = value if isinstance(value, str) else _json(value)
    if model:
        attrs["langfuse.observation.model.name"] = model
    if usage_details:
        attrs["langfuse.observation.usage_details"] = _json(usage_details)
    if cost_details:
        attrs["langfuse.observation.cost_details"] = _json(cost_details)
    if level:
        attrs["langfuse.observation.level"] = level
    if status_message:
        attrs["langfuse.observation.status_message"] = status_message
    return attrs


@dataclass
class _Trace:
    key: str
    kind: str
    name: str
    root_name: str
    trace_id: str
    root_id: str
    metadata: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    children: list[SpanSpec] = field(default_factory=list)
    start_ms: int | None = None
    end_ms: int | None = None
    root_input: Any = _UNSET
    root_output: Any = _UNSET

    def borrow(self, start: int, end: int) -> None:
        self.start_ms = start if self.start_ms is None else min(self.start_ms, start)
        self.end_ms = end if self.end_ms is None else max(self.end_ms, end)


class _RunBuilder:
    def __init__(self, run: Path, snapshot: str, media: Any = None) -> None:
        self.run = run
        self.snapshot = snapshot
        self.media = media
        self.batch_id = _batch_id(run)
        self.attachments = _attachment_index(run)
        self.version = _platform_version()
        self.defect_batch = _load_json(run / "defect-batch.json")
        self.defect_batch = self.defect_batch if isinstance(self.defect_batch, dict) else {}
        self.report = _load_json(run / "analysis-report.json")
        self.report = self.report if isinstance(self.report, dict) else {}
        self.knowledge = _load_json(run / "code-knowledge.json")
        self.knowledge = self.knowledge if isinstance(self.knowledge, dict) else {}
        self.progress = _load_json(run / "agent2" / "progress.json")
        self.progress = self.progress if isinstance(self.progress, dict) else {}
        self.identity = _load_json(run / "run-identity.json")
        self.identity = self.identity if isinstance(self.identity, dict) else {}
        self.tickets = {
            str(t.get("defectId")): t
            for t in (self.defect_batch.get("tickets") or [])
            if isinstance(t, dict) and t.get("defectId")
        }
        self.report_tickets = {
            str(t.get("defectId")): t
            for t in (self.report.get("tickets") or [])
            if isinstance(t, dict) and t.get("defectId")
        }
        self.repo_roots = [
            r.get("path") for r in (self.knowledge.get("repoRoots") or [])
            if isinstance(r, dict) and r.get("path")
        ]
        self.traces: dict[str, _Trace] = {}

    # -- trace bookkeeping ---------------------------------------------------

    def _span_attrs(self, trace: _Trace) -> dict[str, Any]:
        return _base_attrs(
            trace.name, self.batch_id, metadata=trace.metadata, tags=trace.tags, version=self.version,
        )

    def _trace(self, kind: str, key: str, *, tags: Sequence[str] = ()) -> _Trace:
        full_key = f"{kind}:{key}"
        existing = self.traces.get(full_key)
        if existing is not None:
            return existing
        name, root_name = _TRACE_ROOTS[kind]
        seed = f"bugfix:v2:{self.batch_id}:{self.snapshot}:{kind}:{key}"
        trace_id = _hex_id(seed, 32)
        trace = _Trace(
            key=full_key, kind=kind, name=name, root_name=root_name,
            trace_id=trace_id,
            root_id=_hex_id(f"{seed}:root", 16),
            tags=list(tags),
        )
        self.traces[full_key] = trace
        return trace

    # -- entry ---------------------------------------------------------------

    def build(self) -> list[SpanSpec]:
        logs_dir = self.run / "logs"
        if logs_dir.is_dir():
            stems: dict[str, Path] = {}
            for path in sorted(logs_dir.glob("*.jsonl")):
                if path.name.endswith(FULL_SUFFIX):
                    stem = path.name[: -len(FULL_SUFFIX)]
                else:
                    stem = path.name[: -len(".jsonl")]
                stems.setdefault(stem, path)
            for stem, path in stems.items():
                full = logs_dir / f"{stem}{FULL_SUFFIX}"
                source = full if full.is_file() else path
                records = _read_records(source)
                if not records:
                    continue
                kind, key = self._unit_for_log(stem)
                for index, segment in enumerate(_split_segments(records)):
                    self._emit_segment(kind, key, stem, index, segment)
        self._build_report_trace()
        return self._finish()

    def _unit_for_log(self, stem: str) -> tuple[str, str]:
        if stem.startswith("agent2-repository-map"):
            return "map", ""
        if stem.startswith("agent2-"):
            return "group", stem[len("agent2-"):]
        if stem.startswith("agent3-fix-"):
            return "ticket", stem[len("agent3-fix-"):]
        if stem.startswith("agent3-"):
            return "ticket", stem[len("agent3-"):]
        return "ticket", stem

    def _group_tickets(self, group_id: str) -> list[str]:
        for group in (self.progress.get("groups") or []):
            if isinstance(group, dict) and str(group.get("groupId")) == group_id:
                ids = [str(m.get("defectId")) for m in (group.get("matches") or []) if isinstance(m, dict) and m.get("defectId")]
                if ids:
                    return ids
        matches = [str(m.get("defectId")) for m in (self.knowledge.get("defectCodeMatches") or [])
                   if isinstance(m, dict) and m.get("defectId")]
        return matches

    # -- segments ------------------------------------------------------------

    def _emit_segment(
        self, kind: str, key: str, stem: str, index: int, segment: dict[str, Any],
    ) -> None:
        request = segment["request"]
        events = segment["events"]
        context = segment.get("context") or {}
        phase = str(request.get("phase") or "")
        prompt = request.get("prompt")
        tickets = request.get("tickets") or ([key] if kind == "ticket" and key else [])
        tags = {"map": ["agent2", "cartography"], "group": ["agent2", "investigation"],
                "ticket": ["agent3", "analysis"]}.get(kind, ["agent3"])
        trace = self._trace(kind, key, tags=tags)
        self._seed_trace(trace, kind, key, context, tickets)

        agent_start = _record_ms(request, 0)
        agent_end = agent_start
        pending: dict[str, dict[str, Any]] = {}
        turns: dict[int, dict[str, Any]] = {}
        turn_results: dict[int, list[Any]] = {}
        result_record: dict[str, Any] | None = None
        error_text: str | None = None
        event_spans: list[SpanSpec] = []
        agent_id = _hex_id(f"{trace.trace_id}:agent:{stem}:{index}", 16)
        last_ms = agent_start

        for position, record in enumerate(events):
            record_kind = record.get("kind")
            ts = _record_ms(record, last_ms)
            last_ms = ts
            agent_end = max(agent_end, ts)
            if record_kind == "assistant":
                turn = int(record.get("turn") or 0)
                info = turns.setdefault(turn, {"start": ts, "end": ts, "blocks": [], "model": None,
                                               "stopReason": None, "messageId": None})
                info["start"] = min(info["start"], ts)
                info["end"] = max(info["end"], ts)
                for src, dst in (("model", "model"), ("stopReason", "stopReason"), ("messageId", "messageId")):
                    if record.get(src):
                        info[dst] = record[src]
                continue
            if record_kind in ("thinking", "text", "tool_use"):
                turn = int(record.get("turn") or 0)
                info = turns.setdefault(turn, {"start": ts, "end": ts, "blocks": [], "model": None,
                                               "stopReason": None, "messageId": None})
                info["start"] = min(info["start"], ts)
                info["end"] = max(info["end"], ts)
                if record_kind == "thinking":
                    info["blocks"].append({"type": "thinking", "thinking": record.get("text") or ""})
                elif record_kind == "text":
                    info["blocks"].append({"type": "text", "text": record.get("text") or ""})
                else:
                    tool_id = str(record.get("toolUseId") or "")
                    name = str(record.get("name") or "?")
                    info["blocks"].append({
                        "type": "tool_use", "id": tool_id, "name": name, "input": record.get("input"),
                    })
                    pending[tool_id or f"anon-{position}"] = {
                        "name": name, "input": record.get("input"), "start": ts, "turn": turn,
                    }
                continue
            if record_kind == "tool_result":
                tool_id = str(record.get("toolUseId") or "")
                pending_info = pending.pop(tool_id, None)
                content = record.get("content", record.get("preview"))
                normalized = _normalize_content(
                    content, self.attachments, trace_id=trace.trace_id, field="output", media=self.media,
                )
                ok = bool(record.get("ok", True))
                turn = int((pending_info or {}).get("turn") or record.get("turn") or 0)
                turn_results.setdefault(turn, []).append({
                    "role": "tool", "tool_use_id": tool_id,
                    "is_error": not ok, "content": normalized,
                })
                tool_name = (pending_info or {}).get("name")
                start = (pending_info or {}).get("start", ts)
                attrs = self._span_attrs(trace)
                attrs.update(_obs_attrs(
                    type_="tool",
                    input_value={"tool": tool_name, "input": (pending_info or {}).get("input")},
                    output_value=normalized,
                    metadata={"toolUseId": tool_id, "turn": turn, "ok": ok,
                              "bytes": record.get("bytes"), "phase": phase},
                ))
                span = SpanSpec(
                    trace_id=trace.trace_id, span_id=_hex_id(f"{trace.trace_id}:tool:{agent_id}:{tool_id or position}", 16),
                    parent_id=agent_id, name=f"tool:{tool_name or 'unknown'}", kind="tool",
                    start_ms=start, end_ms=ts, attributes=attrs,
                    status="ok" if ok else "error",
                    status_message=None if ok else "tool returned an error",
                )
                trace.children.append(span)
                trace.borrow(start, ts)
                continue
            if record_kind == "result":
                result_record = record
                continue
            if record_kind == "error":
                error_text = str(record.get("text") or "")
                event_spans.append(self._event_span(
                    trace, agent_id, "error", ts, record.get("text"), phase, level="ERROR",
                ))
                continue
            if record_kind == "analysis_timing":
                event_spans.append(self._event_span(trace, agent_id, "timing", ts, record, phase))
                continue
            if record_kind == "skill_usage":
                event_spans.append(self._event_span(trace, agent_id, "skill-usage", ts, record, phase))
                continue
            if record_kind == "system":
                subtype = str(record.get("subtype") or "message")
                name = "system-init" if subtype == "init" else f"system:{subtype}"
                event_spans.append(self._event_span(
                    trace, agent_id, name, ts, record.get("data", record), phase, is_error=subtype == "error",
                ))
                continue

        # 未闭合的 tool_use（会话中断）也要保留参数，输出标 pending。
        for tool_id, info in pending.items():
            attrs = self._span_attrs(trace)
            attrs.update(_obs_attrs(
                type_="tool",
                input_value={"tool": info["name"], "input": info["input"]},
                output_value=_UNSET,
                metadata={"toolUseId": tool_id, "turn": info["turn"], "pending": True, "phase": phase},
            ))
            trace.children.append(SpanSpec(
                trace_id=trace.trace_id, span_id=_hex_id(f"{trace.trace_id}:tool:{agent_id}:{tool_id}", 16),
                parent_id=agent_id, name=f"tool:{info['name']}", kind="tool",
                start_ms=info["start"], end_ms=agent_end, attributes=attrs,
                status="error", status_message="tool result missing (session interrupted)",
            ))

        # 每轮模型输出一个 generation；输入为该轮新增上下文（首轮用户 prompt / 上轮工具结果）。
        ordered_turns = sorted(turns)
        for index_in_order, turn in enumerate(ordered_turns):
            info = turns[turn]
            if turn == ordered_turns[0] and index_in_order == 0:
                generation_input: Any = [{"role": "user", "content": prompt}]
            else:
                generation_input = turn_results.get(turn - 1) or []
            attrs = self._span_attrs(trace)
            attrs.update(_obs_attrs(
                type_="generation",
                input_value=generation_input,
                output_value={"role": "assistant", "content": info["blocks"]},
                metadata={"turn": turn, "stopReason": info.get("stopReason"),
                          "messageId": info.get("messageId"), "phase": phase},
                model=info.get("model") or context.get("model"),
            ))
            span = SpanSpec(
                trace_id=trace.trace_id,
                span_id=_hex_id(f"{trace.trace_id}:turn:{agent_id}:{turn}", 16),
                parent_id=agent_id, name="model-turn", kind="generation",
                start_ms=info["start"], end_ms=max(info["end"], info["start"]),
                attributes=attrs,
            )
            trace.children.append(span)
            trace.borrow(span.start_ms, span.end_ms)

        usage = _usage_details((result_record or {}).get("usage"))
        cost = (result_record or {}).get("cost")
        cost_dict = {"total": float(cost)} if isinstance(cost, (int, float)) and cost else None
        if usage or cost_dict:
            attrs = self._span_attrs(trace)
            attrs.update(_obs_attrs(
                type_="generation",
                input_value={"note": "session-level usage reported once by the gateway at ResultMessage"},
                output_value={"usage": (result_record or {}).get("usage"), "cost": cost,
                              "turns": (result_record or {}).get("turns")},
                metadata={"phase": phase, "turns": (result_record or {}).get("turns"),
                          "reason": "gateway reports session totals only (per-turn usage is zero)"},
                model=context.get("model"),
                usage_details=usage or None,
                cost_details=cost_dict,
            ))
            trace.children.append(SpanSpec(
                trace_id=trace.trace_id,
                span_id=_hex_id(f"{trace.trace_id}:usage:{agent_id}", 16),
                parent_id=agent_id, name="session-usage", kind="generation",
                start_ms=agent_end, end_ms=agent_end, attributes=attrs,
            ))

        is_error = bool((result_record or {}).get("is_error")) or error_text is not None
        agent_input: dict[str, Any] = {"prompt": prompt}
        if context:
            agent_input["context"] = context
        if tickets:
            agent_input["tickets"] = list(tickets)
        agent_output: Any = _UNSET
        if result_record is not None:
            agent_output = {k: v for k, v in result_record.items() if k not in ("kind", "t", "ts")}
        agent_metadata = {
            "phase": phase, "tickets": list(tickets), "model": context.get("model"),
            "cwd": context.get("cwd"), "sessionId": (result_record or {}).get("sessionId"),
            "turns": (result_record or {}).get("turns"), "costUsd": cost,
            "stopReason": (result_record or {}).get("terminalReason"),
        }
        agent_attrs = self._span_attrs(trace)
        agent_attrs.update(_obs_attrs(
            type_="agent", input_value=agent_input, output_value=agent_output,
            metadata=agent_metadata, level="ERROR" if is_error else None,
            status_message=error_text or ((result_record or {}).get("terminalReason") if is_error else None),
        ))
        agent_span = SpanSpec(
            trace_id=trace.trace_id, span_id=agent_id, parent_id=trace.root_id,
            name=_agent_span_name(phase), kind="agent",
            start_ms=agent_start, end_ms=max(agent_end, agent_start), attributes=agent_attrs,
            status="error" if is_error else "ok",
            status_message=error_text or ((result_record or {}).get("terminalReason") if is_error else None),
        )
        trace.children.append(agent_span)
        trace.children.extend(event_spans)
        trace.borrow(agent_start, max(agent_end, agent_start))

    def _event_span(
        self, trace: _Trace, parent_id: str, name: str, ts: int, payload: Any, phase: str,
        *, is_error: bool = False, level: str | None = None,
    ) -> SpanSpec:
        attrs = self._span_attrs(trace)
        attrs.update(_obs_attrs(
            type_="event", output_value=payload, metadata={"phase": phase},
            level=level or ("ERROR" if is_error else None),
        ))
        return SpanSpec(
            trace_id=trace.trace_id, span_id=_hex_id(f"{trace.trace_id}:event:{parent_id}:{name}:{ts}", 16),
            parent_id=parent_id, name=name, kind="event", start_ms=ts, end_ms=ts,
            attributes=attrs, status="error" if is_error or level == "ERROR" else "ok",
        )

    def _seed_trace(self, trace: _Trace, kind: str, key: str, context: dict[str, Any], tickets: Sequence[str]) -> None:
        if trace.metadata:
            return
        trace.metadata.update({
            "batchId": self.batch_id,
            "traceUnit": trace.key,
            "productLine": self.defect_batch.get("productLine"),
            "platformVersion": self.version,
        })
        if self.repo_roots:
            trace.metadata["repoRoots"] = self.repo_roots
        if kind == "ticket":
            trace.metadata["defectId"] = key
            report_ticket = self.report_tickets.get(key) or {}
            for field in ("outcome", "analysisStatus", "verifyStatus", "confidence", "pool"):
                if report_ticket.get(field) is not None:
                    trace.metadata[field] = report_ticket[field]
            trace.root_input = self.tickets.get(key) or {"defectId": key}
            trace.root_output = {
                k: report_ticket.get(k)
                for k in ("defectId", "outcome", "analysisStatus", "verifyStatus",
                          "confidence", "sdkTurnBudgetUsed", "analysisUsage")
                if report_ticket.get(k) is not None
            } or _UNSET
        elif kind == "map":
            trace.metadata["cartographyProfile"] = self.knowledge.get("cartographyProfile")
            trace.root_input = {
                "batchId": self.batch_id,
                "repoRoots": self.repo_roots or self.identity.get("workDir"),
                "cartographyProfile": self.knowledge.get("cartographyProfile"),
            }
        elif kind == "group":
            trace.metadata["groupId"] = key
            group_tickets = list(tickets) or self._group_tickets(key)
            trace.metadata["tickets"] = group_tickets
            trace.root_input = {"batchId": self.batch_id, "groupId": key, "tickets": group_tickets}

    # -- report trace --------------------------------------------------------

    def _build_report_trace(self) -> None:
        report = self.report
        if not report and not self.progress:
            return
        trace = self._trace("report", "", tags=["report"])
        if trace.children:
            return
        summary = report.get("summary") or {}
        trace.metadata.update({
            "batchId": self.batch_id,
            "productLine": self.defect_batch.get("productLine") or report.get("productLine"),
            "platformVersion": self.version,
            "outcome": "batch_report",
        })
        if self.repo_roots:
            trace.metadata["repoRoots"] = self.repo_roots
        trace.root_input = {
            "batchId": self.batch_id,
            "workDir": self.identity.get("workDir"),
            "productLine": self.defect_batch.get("productLine"),
            "ticketCount": len(self.tickets) or None,
        }
        trace.root_output = {
            "summary": summary,
            "applyFix": report.get("applyFix"),
            "integrateMode": report.get("integrateMode"),
            "openMr": report.get("openMr"),
            "batchBranch": report.get("batchBranch"),
            "billing": report.get("billing"),
        }
        now = int(__import__("time").time() * 1000)
        trace.borrow(now, now)

    # -- finish --------------------------------------------------------------

    def _finish(self) -> list[SpanSpec]:
        spans: list[SpanSpec] = []
        for trace in self.traces.values():
            if trace.start_ms is None or trace.end_ms is None:
                continue
            attrs = _base_attrs(
                trace.name, self.batch_id, root=True, metadata=trace.metadata, tags=trace.tags,
                trace_input=trace.root_input, trace_output=trace.root_output, version=self.version,
            )
            attrs.update(_obs_attrs(
                type_="span",
                input_value=trace.root_input, output_value=trace.root_output,
                metadata={"traceUnit": trace.key},
            ))
            spans.append(SpanSpec(
                trace_id=trace.trace_id, span_id=trace.root_id, parent_id=None,
                name=trace.root_name, kind="span",
                start_ms=trace.start_ms, end_ms=trace.end_ms, attributes=attrs,
            ))
            spans.extend(trace.children)
        return spans


def build_spans(run_dir: str | Path, *, snapshot: str = "", media: Any = None) -> list[SpanSpec]:
    """把一次 run 的日志构建成独立的 Langfuse span 列表。

    不传 ``media`` 时不触网（图片保留本地引用）；传入 :class:`LangfuseMedia` 时
    会把日志里的截图上传并替换为 media token。
    """
    run = Path(run_dir)
    if not run.is_dir():
        return []
    return _RunBuilder(run, snapshot, media=media).build()
