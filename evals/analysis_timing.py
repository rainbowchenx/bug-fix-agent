"""Summarize a run directory or a detailed SDK log ZIP, without extracting files."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import zipfile


def _archive_root(archive: zipfile.ZipFile) -> zipfile.Path:
    """Choose a single run. Never combine separate batches or replay attempt transcripts."""
    roots = set()
    direct = set()
    for name in archive.namelist():
        parent, _, leaf = name.rpartition("/")
        if leaf in {"analysis-report.json", "code-knowledge.json"}:
            roots.add(parent)
        elif leaf.endswith(".jsonl"):
            if parent.rpartition("/")[2] == "logs":
                roots.add(parent.rpartition("/")[0])
            elif leaf.startswith(("agent2-", "agent3-")):
                roots.add(parent)
            elif leaf != "transcript.jsonl":
                direct.add(parent)
    roots = roots or direct
    if len(roots) > 1:
        raise ValueError("ZIP contains multiple runs. Supply a single run directory or archive.")
    prefix = next(iter(roots), "")
    return zipfile.Path(archive, prefix + "/" if prefix else "")


def _events(root):
    logs = root / "logs"
    for log in (logs if logs.is_dir() else root).iterdir():
        if log.is_file() and log.name.endswith(".jsonl"):
            with log.open("rb") as stream:
                yield stream


def _union_seconds(intervals: list[tuple[float, float]]) -> float | None:
    if not intervals:
        return None
    total = end = 0.0
    for start, stop in sorted(intervals):
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return round(total, 3)


def summarize_run(root: Path) -> dict:
    """Log totals may span retries and resumes. Report metrics describe the latest published state."""
    if root.is_file():
        with zipfile.ZipFile(root) as archive:
            return _summarize(_archive_root(archive))
    return _summarize(root)


def _summarize(root: Path | zipfile.Path) -> dict:
    def read(name):
        path = root / name
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}

    report = read("analysis-report.json")
    profile = report.get("runtimeProfile", {})
    progress = read("code-knowledge.json").get("investigationProgress", {})
    tickets = report.get("tickets", [])
    # Older reports also labeled screened tickets as other_blocked/incomplete.
    screened = incomplete_analysis = not_executed = 0
    ticket_seconds = Counter()
    reads = Counter()
    repairs = {}
    for ticket in tickets:
        if (ticket.get("blockers") or {}).get("kind") in {"excluded", "duplicate", "security", "hard_reject"}:
            screened += 1
        elif ticket.get("analysisStatus") == "incomplete":
            incomplete_analysis += 1
        elif ticket.get("analysisStatus") == "not_executed":
            not_executed += 1
        ticket_seconds.update(ticket.get("phaseSeconds") or {})
        repair = ticket.get("repairUsage") or {}
        if "elapsedMs" in repair:
            repairs[ticket.get("defectId")] = {key: repair.get(key) for key in (
                "elapsedMs", "firstEditMs", "afterLastEditMs", "readCalls", "grepGlobCalls", "shellCalls", "shellEditCalls", "editCalls",
            )}
        usage = ticket.get("analysisUsage") or {}
        for key in ("readCalls", "batchReadCalls", "batchReadRanges", "readResultLines", "readResultBytes",
                    "duplicateReadsBlocked", "duplicateSearchesBlocked"):
            if key in usage:
                reads[key] += usage[key] or 0

    phases = Counter()
    analysis_timings = []
    intervals = []
    stops = salvaged = incomplete = recoveries = 0
    costs, turns = {}, {}
    missing_cost = missing_turns = False
    for stream in _events(root):
        start = phase = None
        seen_analysis = False
        for line in stream:
            try:
                event = json.loads(line)
                kind = event.get("kind")
                if kind == "analysis_timing":
                    analysis_timings.append({k: event.get(k) for k in (
                        "tickets", "phase", "reminders", "initSeconds", "toolSeconds", "gitHistorySeconds",
                        "nonToolSeconds", "cleanupSeconds",
                    )})
                    continue
                if kind not in {"request", "result"}:
                    continue
                if "timestamp" in event:
                    stamp = float(event["timestamp"])
                else:
                    h, m, s = map(int, event["t"].split(":"))
                    stamp = (h * 3600 + m * 60 + s)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if kind == "request":
                incomplete += int(start is not None)
                start, phase = stamp, event.get("phase", "unknown")
                recoveries += int(phase == "repair report recovery")
            elif start is not None:
                # SDK results are cumulative snapshots within a session, including recovery.
                session = event.get("sessionId")
                cost, count = event.get("cost"), event.get("turns")
                if session and isinstance(cost, (float, int)) and cost >= 0:
                    costs[session] = max(costs.get(session, 0), cost)
                else:
                    missing_cost = True
                if session and type(count) is int and count >= 0:
                    turns[session] = max(turns.get(session, 0), count)
                else:
                    missing_turns = True
                if stamp < start and "timestamp" not in event:
                    stamp += 86400
                if stamp >= start:
                    intervals.append((start, stamp))
                    phases[phase] += stamp - start
                else:
                    incomplete += 1
                reason = event.get("terminalReason") or event.get("subtype")
                if phase == "analysis" and not seen_analysis:
                    stops += int(reason in ("max_turns", "error_max_turns"))
                    seen_analysis = True
                salvaged += int(phase == "analysis salvage" and reason in ("completed", "success"))
                start = None
        incomplete += int(start is not None)

    # Legacy clocks omit dates. Anchor other calls to a session spanning midnight.
    midnight = [start for start, stop in intervals if start < 86400 <= stop]
    if midnight:
        cutoff = min(midnight) - 43200
        intervals = [(a + 86400, b + 86400) if a < cutoff else (a, b) for a, b in intervals]
    elapsed = profile.get("agent3Seconds")
    setup = profile.get("agent3SetupSeconds")
    persistence = profile.get("agent3PersistenceSeconds")
    remainder = profile.get("agent3UnattributedSeconds")
    if remainder is None and elapsed is not None:
        # Legacy merged reports can include more ticket time than this invocation.
        delta = elapsed - (setup or 0) - (persistence or 0) - sum(ticket_seconds.values())
        if delta >= 0:
            remainder = round(delta, 3)
    budgets = [t["sdkTurnBudgetUsed"] for t in tickets if t.get("sdkTurnBudgetUsed") is not None]
    return {
        "ticketReads": dict(reads),
        "ticketRepair": repairs,
        "ticketBudgetUsed": sum(budgets) if budgets else None,
        "reportedSdkTurns": sum(turns.values()) if turns and not missing_turns and not incomplete else None,
        "sdkCostUsd": round(sum(costs.values()), 6) if costs and not missing_cost and not incomplete else None,
        "repairReportRecoveryCalls": recoveries if intervals or incomplete else None,
        "batchSeconds": profile.get("batchSeconds"),
        "agent2Seconds": progress.get("agent2Seconds"),
        "preparationSeconds": progress.get("preparationSeconds"),
        "trialSeconds": progress.get("trialSeconds"),
        "agent3Seconds": elapsed,
        "agent3SetupSeconds": setup,
        "agent3PersistenceSeconds": persistence,
        "agent3UnattributedSeconds": remainder,
        "ticketPhaseSeconds": {k: round(v, 3) for k, v in ticket_seconds.items()},
        "analysisTimings": analysis_timings,
        "screenedTickets": screened if report else None,
        "notExecutedTickets": not_executed if report else None,
        "finalIncompleteTickets": incomplete_analysis if report else None,
        "observedSdkSeconds": _union_seconds(intervals),
        "phaseSeconds": {k: round(v, 3) for k, v in phases.items()},
        "initialTurnStops": stops if "analysis" in phases else None,
        "salvageReturns": salvaged if intervals else None,
        "incompleteCalls": incomplete,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    source = parser.parse_args().path
    if not source.exists():
        parser.error("path does not exist")
    try:
        print(json.dumps(summarize_run(source), ensure_ascii=False, indent=2))
    except (ValueError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
