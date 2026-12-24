"""Bound Agent-3 source exploration and measure the SDK traffic per ticket."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from collections.abc import Sequence
from typing import Any

from bugfix_contracts.analysis_report import AnalysisUsage
from bugfix_contracts.repair import AnalysisReadRange, AnalysisSearchRecord, AnalysisToolHistory
from bugfix_platform.sdk.codegraph import CODEGRAPH_MCP_TOOLS
from bugfix_platform.sdk.trace import record_sdk_usage
from bugfix_platform.sdk.graph_evidence import verified_graph_ranges
from bugfix_platform.sdk.shell import (
    GIT_HISTORY, SHELL_TOOL_PATTERN, ShellPhase, is_shell_tool, shell_command, shell_command_allowed,
)
from bugfix_platform.sdk.source_search import (
    FALLBACK_TOOLS as _FALLBACK_TOOLS, GRAPH_TOOLS as _GRAPH_TOOLS,
    SEARCH_TOOLS as _SEARCH_TOOLS, file_digest as _file_digest,
    reusable_text, scope_digest, search_identity,
)

_MAX_BATCH_LINES = 80
_DEFAULT_READ_LINES = 160
_MAX_READ_LINES = 300
_MAX_WINDOW_BYTES = 64 * 1024
_TRACKED = _SEARCH_TOOLS | {"Read"}
_ROOT_FIND = re.compile(r"""(?:^|[;&|\n])\s*find\s+['"]?/(?:['"])?(?=\s|$)""")
_HISTORY_TIMEOUT_MS = 30_000


class AnalysisTools:
    def __init__(
        self, work_dir: str, *, full_read_paths: list[str], source_digest: str | None = None, graph_root: str | None = None,
        upstream_references: Sequence[dict[str, Any]] = (), upstream_searches: Sequence[AnalysisSearchRecord] = (),
        prefer_codegraph: bool = False, shell: bool = False, shell_phase: ShellPhase = "analysis",
    ) -> None:
        self.work_dir = Path(work_dir).resolve()
        self.full_read_paths = {self.resolve(path) for path in full_read_paths}
        self.skill_dir: Path | None = None
        self.native_skill = False
        self.source_digest = source_digest
        self.graph_root = self.resolve(graph_root) if graph_root else self.work_dir
        self.prefer_codegraph = prefer_codegraph
        self.shell = shell
        self.shell_phase = shell_phase
        self.upstream_ranges: dict[Path, list[dict[str, Any]]] = {}
        for ref in upstream_references:
            if ref.get("startLine") is not None and ref.get("endLine") is not None:
                path = self.resolve(str(Path(ref["repoPath"]) / ref["path"]))
                self.upstream_ranges.setdefault(path, []).append(ref)
        self.upstream_searches = {record.identity: record for record in upstream_searches if record.result}
        self._observed_files: dict[str, str] = {}
        self.graph_ranges: dict[Path, list[tuple[int, list[str]]]] = {}
        self.usage = AnalysisUsage()
        self.read_paths: set[str] = set()
        # Preserve observations through output-only salvage, never restore them from prior sessions.
        self.fresh_reads: dict[Path, list[tuple[str, str]]] = {}
        self.begin_query()

    def resolve(self, path: str) -> Path:
        return (self.work_dir / path).resolve()

    def begin_query(self, resume: str | None = None, history: AnalysisToolHistory | None = None,
                    *, turns: int = 0, locating: bool = False) -> None:
        self._turns = turns
        self._locating = locating
        self._rounds = 0
        self._after_result = True
        self._history_requests = 0
        self.reminders = 0
        if not resume:
            self.graph_ranges.clear()
            self._observed_files.clear()
        self.graph_tried = False
        self._graph_connected = False
        self._resume = resume
        self._history = history
        self._queries: set[tuple[str, str]] = set()
        self._completed_queries: dict[tuple[str, str], AnalysisSearchRecord] = {}
        self._read_ranges: dict[tuple[Path, int, int], str | None] = {}
        self._read_results: dict[tuple[Path, int, int], str] = {}
        self._previous_reads = {
            (path, item.offset, item.limit): item
            for item in (history.reads if history else [])
            if item.result and (path := self.resolve(item.path)).is_relative_to(self.work_dir)
        }
        self._previous_searches = {
            record.identity: record for record in (history.queries if history else []) if record.result
        }
        self._requests: dict[str, tuple[str, dict[str, Any]]] = {}
        self._blocked: set[str] = set()
        self._results: dict[str, Any] = {}

    def _restore(self, session_id: str | None) -> None:
        history, self._history = self._history, None
        if not history or not session_id or session_id != self._resume or history.sessionId != session_id:
            return
        if Path(history.workDir) != self.work_dir:
            return
        for item in history.reads:
            path = self.resolve(item.path)
            if path.is_relative_to(self.work_dir) and _seen_in_session(item, session_id):
                self._read_ranges[path, item.offset, item.limit] = item.digest
                if item.result:
                    self._read_results[path, item.offset, item.limit] = item.result
        if self.source_digest and history.sourceDigest == self.source_digest:
            self.graph_tried = history.graphTried
        for record in history.queries:
            if _seen_in_session(record, session_id):
                self._completed_queries[record.identity] = record

    def history(self, session_id: str) -> AnalysisToolHistory:
        reads = dict(self._previous_reads)
        reads.update({
            (path, offset, limit): AnalysisReadRange(
                path=path.relative_to(self.work_dir).as_posix(), digest=digest, offset=offset, limit=limit,
                result=self._read_results.get((path, offset, limit)), sessionId=session_id,
            )
            for (path, offset, limit), digest in self._read_ranges.items()
            if digest and path.is_relative_to(self.work_dir)
        })
        return AnalysisToolHistory(
            sessionId=session_id, workDir=str(self.work_dir), sourceDigest=self.source_digest,
            reads=list(reads.values()),
            queries=list({
                **self._previous_searches,
                **{identity: record.model_copy(update={"sessionId": session_id})
                   for identity, record in self._completed_queries.items()},
            }.values()),
            graphTried=self.graph_tried,
        )

    def _record_search(self, tool: str, params: dict[str, Any], content: Any) -> None:
        if identity := search_identity(self.work_dir, self.graph_root, tool, params):
            key, scope = identity
            if digest := scope_digest(self.work_dir, scope):
                self._completed_queries[identity] = AnalysisSearchRecord(
                    key=key, scope=scope, digest=digest, codeGraph=tool in _GRAPH_TOOLS,
                    result=reusable_text(content, self.work_dir),
                )

    def invalidate_search_scopes(self) -> None:
        self._previous_searches.update(
            (identity, record) for identity, record in self._completed_queries.items() if record.result
        )
        self._queries.clear()
        self._completed_queries.clear()
        self.source_digest = None
        self.graph_ranges.clear()
        self._observed_files.clear()
        self.graph_tried = False

    def hooks(self, *, output_only: bool) -> list[Any]:
        try:
            from claude_agent_sdk import HookMatcher
        except ImportError:
            return []
        from bugfix_platform.sdk.claude_cli import hook_on_failure_supported

        async def before_tool(payload: dict[str, Any], tool_id: str | None, _context: Any) -> dict[str, Any]:
            tool = payload.get("tool_name")
            tool_id = tool_id or payload.get("tool_use_id")
            decision = self.before_tool(payload, output_only=output_only, tool_id=tool_id)
            if not output_only and self._after_result:
                # One reminder per tool round, even when several tools run in parallel.
                self._after_result = False
                self._rounds += 1
                note = ""
                if self._turns > 3 and self._rounds == self._turns - 2:
                    note = ("Near the turn limit. Finish the complete structured result now with verified "
                            "evidence. Report unresolved links explicitly. Do not start a new investigation.")
                elif self._locating and self._rounds == 4:
                    note = ("Check whether a new source lead connects this trigger to the workspace. "
                            "If so, follow it. Otherwise stop repeating excluded paths and report the "
                            "decisive missing input or unresolved location.")
                if note and decision.get("hookSpecificOutput", {}).get("permissionDecision") != "deny":
                    decision.setdefault("hookSpecificOutput", {"hookEventName": "PreToolUse"})["additionalContext"] = note
            if decision.get("hookSpecificOutput", {}).get("additionalContext"):
                self.reminders += 1
            # The SDK can report permission denials without a matching assistant frame.
            if tool_id and tool in _TRACKED:
                params = decision.get("hookSpecificOutput", {}).get("updatedInput", payload.get("tool_input") or {})
                self._requests[tool_id] = (tool, params)
                if decision.get("hookSpecificOutput", {}).get("permissionDecision") == "deny":
                    self._blocked.add(tool_id)
            return decision

        matcher = ".*" if output_only else "Read|Grep|Glob|" + "|".join(CODEGRAPH_MCP_TOOLS)
        if self.shell and not output_only:
            matcher += "|" + SHELL_TOOL_PATTERN
        kwargs = {"on_failure": "block"} if hook_on_failure_supported() else {}
        return [HookMatcher(matcher=matcher, hooks=[before_tool], **kwargs)]

    def graph_hooks(self) -> list[Any]:
        try:
            from claude_agent_sdk import HookMatcher
        except ImportError:
            return []

        async def after_tool(payload: dict[str, Any], _id: str | None, _context: Any) -> dict[str, Any]:
            if payload.get("tool_name") not in _GRAPH_TOOLS:
                return {}
            params = payload.get("tool_input") or {}
            project = self.resolve(params["projectPath"]) if params.get("projectPath") else self.graph_root
            ranges = verified_graph_ranges(payload.get("tool_response"), self.work_dir, project)
            locations = []
            for path, blocks in ranges.items():
                self._remember_graph(path, blocks)
                for start, lines in blocks:
                    locations.append(f"{path.relative_to(self.work_dir).as_posix()}:{start}-{start + len(lines) - 1}")
            if not locations:
                return {}
            return {"hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": (
                    "Agent3 verified these CodeGraph source lines against the live worktree: "
                    + ", ".join(locations[:20])
                    + ". Cite their exact snippet as evidence without repeating Read. "
                    "Use a local Read only for source outside these verified ranges."
                ),
            }}

        return [HookMatcher(matcher="|".join(CODEGRAPH_MCP_TOOLS), hooks=[after_tool])]

    def is_graph_quote(self, candidate: dict[str, Any]) -> bool:
        snippet = str(candidate.get("snippet") or candidate.get("excerpt") or "").strip()
        if not snippet:
            return False
        path = self.resolve(str(Path(candidate.get("repoPath") or ".") / candidate["path"]))
        return any(snippet in "\n".join(lines) for _, lines in self.graph_ranges.get(path, ()))

    def _remember_graph(self, path: Path, blocks: list[tuple[int, list[str]]]) -> None:
        self.graph_ranges.setdefault(path, []).extend(blocks)
        if blocks and path.is_relative_to(self.work_dir) and (digest := _file_digest(path)):
            self._remember_file(path, digest)

    def _remember_file(self, path: Path, digest: str) -> None:
        if path not in self.full_read_paths and not (self.skill_dir and path.is_relative_to(self.skill_dir)):
            self._observed_files[path.relative_to(self.work_dir).as_posix()] = digest

    def read_batch(self, references: dict[str, dict], requests: list[dict]) -> list[dict]:
        """Read bounded windows in this ticket's verified files, never a model-provided path."""
        if not isinstance(requests, list) or not 1 <= len(requests) <= 4:
            return [{"error": "Request 1 to 4 ranges."}]
        self.usage.batchReadCalls += 1
        result = []
        windows: dict[Path, list[tuple[int, int, str, str]]] = {}
        for index, item in enumerate(requests):
            item = item if isinstance(item, dict) else {}
            key = item.get("evidence_id")
            ref = references.get(key) if isinstance(key, str) else None
            rel = item.get("path")
            if isinstance(rel, str) and "evidence_id" not in item and rel in self._observed_files:
                key = rel
                ref = {"path": rel, "repoPath": ".", "contentDigest": self._observed_files[rel]}
            elif "path" in item:
                ref = None
            start, size = item.get("offset"), item.get("limit", _MAX_BATCH_LINES)
            if (not ref or type(start) is not int or start < 1
                    or type(size) is not int or not 1 <= size <= _MAX_BATCH_LINES):
                result.append({"index": index, "error": "Unknown evidence ID or invalid line range."})
                continue
            repo = self.resolve(ref["repoPath"])
            path = (repo / ref["path"]).resolve()
            valid = path in self.upstream_ranges if rel is None else path == self.work_dir / rel
            if not repo.is_relative_to(self.work_dir) or not path.is_relative_to(repo) or not valid:
                result.append({"index": index, "error": "Outside verified files."})
                continue
            windows.setdefault(path, []).append((start, start + size, key, ref.get("contentDigest") or ""))

        remaining = 12000
        for path, ranges in windows.items():
            try:
                content = path.read_bytes()
                if b"\0" in content:
                    raise ValueError("Binary source")
                lines = content.decode("utf-8").splitlines()
            except (OSError, ValueError):
                result.append({"error": "Cannot read source.", "ids": [key for _, _, key, _ in ranges]})
                continue
            digest = hashlib.sha256(content).hexdigest()
            merged: list[tuple[int, int]] = []
            for start, end, key, expected in sorted(ranges):
                if digest != expected or start > len(lines):
                    result.append({"source": key, "error": "Changed file or offset past EOF. Use Read."})
                    continue
                end = min(end, len(lines) + 1)
                if merged and start <= merged[-1][1] and end - merged[-1][0] <= _MAX_BATCH_LINES:
                    start, previous = merged.pop()
                    end = max(previous, end)
                merged.append((start, end))
            for start, end in merged:
                text = "\n".join(lines[start - 1:end - 1])
                location = {"path": path.relative_to(self.work_dir).as_posix(), "startLine": start, "endLine": end - 1}
                if self._read_ranges.get((path, start, end - start)) == digest:
                    self.usage.duplicateReadsBlocked += 1
                    result.append({**location, "reuse": "Already returned in this session on unchanged source."})
                    continue
                if len(text) > remaining:
                    result.append({**location, "error": "Output budget exceeded. Request a narrower range."})
                    continue
                remaining -= len(text)
                result.append({**location, "text": text})
                self.usage.batchReadRanges += 1
                self._measure_read(str(path), text)
                self._read_ranges[path, start, end - start] = digest
                self.fresh_reads.setdefault(path, []).append((digest, text))
                if reusable := reusable_text(text, self.work_dir):
                    self._read_results[path, start, end - start] = reusable
        return result

    def before_tool(self, payload: dict[str, Any], *, output_only: bool = False, tool_id: str | None = None) -> dict[str, Any]:
        tool = payload.get("tool_name")
        params = payload.get("tool_input") or {}
        if output_only:
            # 收尾轮只允许「把已有证据写成结构化结果」，不再检索。
            # ``StructuredOutput`` 必须放行：``--json-schema`` 模式下它是唯一合法出口，
            # 拦掉它会让收尾轮空转到 max_turns 才失败。
            if tool == "StructuredOutput":
                return {}
            return _deny("Return the structured analysis using evidence already collected.")
        if self.shell and is_shell_tool(tool):
            command = shell_command(params)
            ok, reason = shell_command_allowed(command, phase=self.shell_phase)
            if not ok:
                return _deny(reason)
            if _ROOT_FIND.search(command):
                return _deny("Scope file discovery to the relevant workspace directory with Glob.")
            if GIT_HISTORY.search(command):
                output: dict[str, Any] = {}
                self._history_requests += 1
                if self._history_requests == 2:
                    output["additionalContext"] = ("Reuse prior history results. Only search history again "
                                                   "if a specific revision could change the diagnosis.")
                timeout = params.get("timeout")
                if tool == "Bash" and (timeout is None or (
                        isinstance(timeout, (int, float)) and timeout > _HISTORY_TIMEOUT_MS)):
                    output["updatedInput"] = {**params, "timeout": _HISTORY_TIMEOUT_MS}
                if output:
                    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", **output}}
            return {}
        if tool == "Read" and isinstance(path := params.get("file_path"), str):
            resolved = self.resolve(path)
            if (resolved in self.full_read_paths
                    or self.skill_dir and resolved.is_relative_to(self.skill_dir)
                    or self.native_skill and not resolved.is_relative_to(self.work_dir)):
                return {}
            start, limit = _read_window(params)
            if resolved.is_relative_to(self.work_dir):
                limit = _bounded_source_lines(resolved, start, limit)
            if not limit:
                return _deny("Source line exceeds 64 KiB. Use focused Grep or the original unbundled source.")
            reason, upstream = self._covered_read(resolved, start, limit)
            if reason:
                if tool_id not in self._blocked:
                    self.usage.duplicateReadsBlocked += 1
                    self.usage.upstreamReadsBlocked += int(upstream)
                return _deny(reason)
            key = (resolved, start, limit)
            if key in self._read_ranges:
                digest = self._read_ranges[key]
                if digest is None or digest == _file_digest(resolved):
                    if tool_id not in self._blocked:
                        self.usage.duplicateReadsBlocked += 1
                    return _deny("This source range was already returned. Use it or request a different range.")
                del self._read_ranges[key]
                self._read_results.pop(key, None)
            if (previous := self._previous_reads.get(key)) and previous.digest == _file_digest(resolved):
                if tool_id not in self._blocked:
                    self.usage.duplicateReadsBlocked += 1
                return _deny("Previous Agent3 Read result on unchanged source:\n" + previous.result)
            if params.get("offset") != start or params.get("limit") != limit:
                return {"hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "updatedInput": {**params, "offset": start, "limit": limit},
                }}
        if tool in _SEARCH_TOOLS:
            if tool in _FALLBACK_TOOLS and not params.get("path"):
                return _deny("Set path to the relevant repository or module for fallback search.")
            identity = search_identity(self.work_dir, self.graph_root, tool, params)
            if identity in self._queries:
                if tool_id not in self._blocked:
                    self.usage.duplicateSearchesBlocked += 1
                return _deny("This search is already pending. Use its result or narrow the query.")
            records = (
                (self._completed_queries.get(identity), None),
                (self.upstream_searches.get(identity), "Agent2"),
                (self._previous_searches.get(identity), "previous Agent3"),
            )
            digest = scope_digest(self.work_dir, identity[1]) if identity and any(r for r, _ in records) else None
            for record, stage in records:
                if record and record.digest == digest:
                    if tool_id not in self._blocked:
                        self.usage.duplicateSearchesBlocked += 1
                        self.usage.upstreamSearchesReused += int(stage == "Agent2")
                    self.graph_tried |= record.codeGraph
                    if stage is None:
                        return _deny("This search already ran in this session. Use its result or narrow the query.")
                    if record.codeGraph:
                        ranges = verified_graph_ranges(record.result, self.work_dir, self.resolve(record.scope))
                        for path, blocks in ranges.items():
                            self._remember_graph(path, blocks)
                    return _deny(f"Reused {stage} search result on unchanged source:\n{record.result}")
            if self._graph_connected and not self.graph_tried and tool in _FALLBACK_TOOLS:
                # A text lookup inside one already verified file does not require
                # a graph round trip. Keep structural discovery gated elsewhere.
                path = self.resolve(params["path"])
                refs = self.upstream_ranges.get(path, ()) if tool == "Grep" else ()
                if not refs or not (digest := _file_digest(path)) or not any(
                    ref.get("contentDigest") == digest for ref in refs
                ):
                    return _deny("Use the connected CodeGraph server first for structural search.")
            if identity:
                self._completed_queries.pop(identity, None)
                self._queries.add(identity)
        return {}

    def _covered_read(self, path: Path, start: int, limit: int) -> tuple[str | None, bool]:
        upstream = self.upstream_ranges.get(path, ())
        graph = self.graph_ranges.get(path, ())
        if not upstream and not graph:
            return None, False
        try:
            content = path.read_bytes()
        except OSError:
            return None, False
        lines = content.decode("utf-8", errors="replace").splitlines()
        end = min(start + limit - 1, len(lines))
        if end < start:
            return None, False
        digest = hashlib.sha256(content).hexdigest() if upstream else None
        ranges = [
            (ref["startLine"], ref["endLine"], ref["evidenceId"])
            for ref in upstream if ref["contentDigest"] == digest
        ]
        ranges.extend((first, first + len(block) - 1, None)
                      for first, block in graph if lines[first - 1:first - 1 + len(block)] == block)
        covered = start - 1
        cited = []
        for first, last, evidence_id in sorted(ranges, key=lambda item: (item[0], -item[1])):
            if first > covered + 1:
                break
            if last <= covered:
                continue
            covered = last
            if evidence_id:
                cited.append(evidence_id)
            if covered >= end:
                if cited:
                    return ("These verified source lines were already supplied. Reuse CodeGraph excerpts and "
                            f"cite Agent2 evidence: {', '.join(cited)}."), True
                return "CodeGraph already returned and verified this source range. Cite it directly.", False
        return None, False

    def observe(self, message: Any) -> None:
        if getattr(message, "subtype", None) == "init":
            data = getattr(message, "data", None) or {}
            self._restore(data.get("session_id"))
            self._graph_connected = self.prefer_codegraph and any(
                server.get("name") == "codegraph" and server.get("status") == "connected"
                for server in data.get("mcp_servers") or [] if isinstance(server, dict)
            )
        content = getattr(message, "content", None)
        for block in content if isinstance(content, list) else ():
            self._observe_block(block)

    def _observe_block(self, block: Any) -> None:
        tool = getattr(block, "name", None)
        if tool in _TRACKED:
            self._requests.setdefault(block.id, (tool, block.input or {}))
            return
        tool_id = getattr(block, "tool_use_id", None)
        if tool_id:
            self._after_result = True
        if tool_id not in self._requests or tool_id in self._blocked or tool_id in self._results:
            return
        self._results[tool_id] = block
        tool, params = self._requests[tool_id]
        if tool in _GRAPH_TOOLS:
            self.graph_tried = True
        if tool in _SEARCH_TOOLS:
            identity = search_identity(self.work_dir, self.graph_root, tool, params)
            self._queries.discard(identity)
        if getattr(block, "is_error", False):
            return
        if tool in _SEARCH_TOOLS:
            self._record_search(tool, params, getattr(block, "content", None))
            return
        if not getattr(block, "content", None) or not params.get("file_path"):
            return
        path = self.resolve(params["file_path"])
        if path not in self.full_read_paths:
            start, limit = _read_window(params)
            self._read_ranges[path, start, limit] = _file_digest(path) if path.is_relative_to(self.work_dir) else None
            if digest := self._read_ranges[path, start, limit]:
                self._remember_file(path, digest)
            if result := reusable_text(block.content, self.work_dir):
                self._read_results[path, start, limit] = result
                if digest := self._read_ranges[path, start, limit]:
                    self.fresh_reads.setdefault(path, []).append((digest, result))

    def finish_query(self) -> None:
        for tool_id, (tool, params) in self._requests.items():
            prefix = "read" if tool == "Read" else "codeGraph" if tool in _GRAPH_TOOLS else "grepGlob"
            self._increment(prefix + "Requests")
            if tool_id in self._blocked:
                self._increment(prefix + "Blocked")
                continue
            block = self._results.get(tool_id)
            if block is None:
                continue
            self._increment(prefix + "Calls")
            if tool == "Read" and not getattr(block, "is_error", False) and params.get("file_path"):
                self._measure_read(params["file_path"], getattr(block, "content", None))

    def _increment(self, name: str) -> None:
        setattr(self.usage, name, getattr(self.usage, name) + 1)

    def _measure_read(self, path: str, content: Any) -> None:
        if not content:
            return
        self.read_paths.add(str(self.resolve(path)))
        text = content if isinstance(content, str) else "\n".join(
            item["text"] for item in content
            if isinstance(item, dict) and isinstance(item.get("text"), str)
        )
        self.usage.readResultLines += len(text.splitlines())
        self.usage.readResultBytes += len(text.encode("utf-8"))

    def observe_result(self, message: Any) -> None:
        for denial in getattr(message, "permission_denials", None) or []:
            if isinstance(denial, dict) and (tool_id := denial.get("tool_use_id")):
                self._blocked.add(tool_id)
                tool = denial.get("tool_name")
                if tool in _TRACKED:
                    self._requests.setdefault(tool_id, (tool, denial.get("tool_input") or {}))
        record_sdk_usage(self.usage, message)


def _bounded_source_lines(path: Path, start: int, limit: int) -> int:
    """Keep native Read on whole lines even for generated or minified source."""
    try:
        if not path.is_file() or path.stat().st_size <= _MAX_WINDOW_BYTES:
            return limit
        with path.open("rb") as stream:
            for _ in range(start - 1):
                chunk = stream.readline(_MAX_WINDOW_BYTES)
                if not chunk:
                    return limit
                while chunk and not chunk.endswith(b"\n"):
                    chunk = stream.readline(_MAX_WINDOW_BYTES)
            remaining = _MAX_WINDOW_BYTES
            for count in range(limit):
                line = stream.readline(remaining + 1)
                if len(line) > remaining:
                    return count
                if not line:
                    break
                remaining -= len(line)
    except OSError:
        pass  # Let Read report the original file error.
    return limit


def _read_window(params: dict[str, Any]) -> tuple[int, int]:
    offset, limit = params.get("offset"), params.get("limit")
    offset = offset if type(offset) is int and offset > 0 else 1
    limit = limit if type(limit) is int and limit > 0 else _DEFAULT_READ_LINES
    return offset, min(limit, _MAX_READ_LINES)


def _seen_in_session(record: AnalysisReadRange | AnalysisSearchRecord, session_id: str) -> bool:
    # Older histories without a text payload could only retain same-session entries.
    return record.sessionId == session_id or (record.sessionId is None and record.result is None)


def _deny(reason: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}
