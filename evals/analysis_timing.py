"""Summarize a run directory or a detailed SDK log ZIP, without extracting files."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import zipfile


def _events(path: Path):
    if path.is_file():
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith(".jsonl"):
                    with archive.open(name) as stream:
                        yield name, stream
    else:
        for log in (path / "logs" if (path / "logs").is_dir() else path).glob("*.jsonl"):
            with log.open("rb") as stream:
                yield log.name, stream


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
    def read(name):
        path = root / name
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}

    report = read("analysis-report.json")
    profile = report.get("runtimeProfile", {})
    progress = read("code-knowledge.json").get("investigationProgress", {})
    tickets = report.get("tickets", [])
    ticket_seconds = Counter()
    for ticket in tickets:
        ticket_seconds.update(ticket.get("phaseSeconds") or {})

    phases = Counter()
    intervals = []
    stops = salvaged = incomplete = 0
    for _, stream in _events(root):
        start = phase = None
        seen_analysis = False
        for line in stream:
            try:
                event = json.loads(line)
                kind = event.get("kind")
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
            elif start is not None:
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
    return {
        "batchSeconds": profile.get("batchSeconds"),
        "agent2Seconds": progress.get("agent2Seconds"),
        "preparationSeconds": progress.get("preparationSeconds"),
        "trialSeconds": progress.get("trialSeconds"),
        "agent3Seconds": profile.get("agent3Seconds"),
        "ticketPhaseSeconds": {k: round(v, 3) for k, v in ticket_seconds.items()},
        "finalIncompleteTickets": sum(t.get("analysisStatus") == "incomplete" for t in tickets) if report else None,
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
    print(json.dumps(summarize_run(source), ensure_ascii=False, indent=2))
