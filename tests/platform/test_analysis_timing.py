import json
import zipfile

from evals.analysis_timing import summarize_run


def test_intervals_overlap_and_unfinished_calls_stay_unknown(tmp_path):
    def events(start, end=None):
        yield {"t": start, "kind": "request", "phase": "analysis"}
        if end:
            yield {"t": end, "kind": "result", "terminalReason": "max_turns", "phase": "analysis"}

    log = tmp_path / "logs"
    log.mkdir()
    for name, rows in {
        "a": events("23:59:50", "00:00:00"),
        "b": events("23:59:54", "00:00:04"),
        "c": events("23:59:54"),
    }.items():
        (log / f"agent3-{name}.jsonl").write_text("\n".join(map(json.dumps, rows)))
    result = summarize_run(tmp_path)
    assert result["observedSdkSeconds"] == 14
    assert result["phaseSeconds"]["analysis"] == 20
    assert result["incompleteCalls"] == 1 and result["initialTurnStops"] == 2
    assert result["batchSeconds"] is None and result["finalIncompleteTickets"] is None
    with zipfile.ZipFile(tmp_path / "logs.zip", "w") as z:
        for f in log.iterdir():
            z.write(f, f"logs/{f.name}")
    assert summarize_run(tmp_path / "logs.zip") == result


def test_report_metrics_are_distinct_from_historical_trace(tmp_path):
    (tmp_path / "analysis-report.json").write_text(json.dumps({
        "runtimeProfile": {"agent3Seconds": 8},
        "tickets": [{"analysisStatus": "incomplete", "phaseSeconds": {"analysis": 2.25},
                     "analysisUsage": {"readCalls": 3, "batchReadCalls": 1, "batchReadRanges": 2}},
                    {"analysisStatus": "completed", "phaseSeconds": {"repair": 3}, "defectId": "D",
                     "repairUsage": {"elapsedMs": 2200, "firstEditMs": 1250, "shellEditCalls": 1}}],
    }))
    (tmp_path / "code-knowledge.json").write_text(json.dumps({
        "investigationProgress": {"agent2Seconds": 3, "trialSeconds": 0.25},
    }))
    result = summarize_run(tmp_path)
    assert result["finalIncompleteTickets"] == 1
    assert result["agent3Seconds"] == 8 and result["agent2Seconds"] == 3
    assert result["ticketPhaseSeconds"] == {"analysis": 2.25, "repair": 3}
    assert result["ticketRepair"]["D"]["firstEditMs"] == 1250
    assert result["ticketRepair"]["D"]["shellEditCalls"] == 1
    assert result["ticketReads"] == {"readCalls": 3, "batchReadCalls": 1, "batchReadRanges": 2}
    assert result["observedSdkSeconds"] is None


def test_count_only_first_analysis_in_each_ticket_trace(tmp_path):
    events = [
        {"t": "10:00:00", "kind": "request", "phase": "analysis"},
        {"t": "10:00:01", "kind": "result", "terminalReason": "max_turns"},
        {"t": "10:00:03", "kind": "request", "phase": "analysis"},
        {"t": "10:00:04", "kind": "result", "terminalReason": "max_turns"},
    ]
    (tmp_path / "agent3-D1.jsonl").write_text("\n".join(map(json.dumps, events)))
    result = summarize_run(tmp_path)
    assert result["initialTurnStops"] == 1
    assert result["observedSdkSeconds"] == 2


def test_legacy_streams_share_a_midnight_boundary(tmp_path):
    for name, start, end in [("a", "23:59:50", "00:00:10"), ("b", "00:00:05", "00:00:15")]:
        rows = [{"kind": "request", "t": start}, {"kind": "result", "t": end}]
        (tmp_path / f"{name}.jsonl").write_text("\n".join(map(json.dumps, rows)))
    assert summarize_run(tmp_path)["observedSdkSeconds"] == 25


def test_summary_trace_times_requests_without_recording_prompt(tmp_path):
    from bugfix_platform.sdk.trace import TraceRecorder, trace_output

    with trace_output("summary"):
        recorder = TraceRecorder(tmp_path, "sdk")
        recorder.begin("analysis", "sensitive content", tickets=["D1"])
        recorder.close()
    content = (tmp_path / "sdk.jsonl").read_text(encoding="utf-8")
    assert "sensitive" not in content
    assert summarize_run(tmp_path)["incompleteCalls"] == 1


def test_nested_archive_matches_directory_and_keeps_report_separate(tmp_path):
    run = tmp_path / "run"
    (run / "logs").mkdir(parents=True)
    (run / "analysis-report.json").write_text(json.dumps({
        "runtimeProfile": {"batchSeconds": 17},
        "tickets": [{"analysisStatus": "incomplete", "sdkTurnBudgetUsed": 19}],
    }), encoding="utf-8-sig")
    (run / "code-knowledge.json").write_text(json.dumps({"investigationProgress": {"agent2Seconds": 5}}))
    events = []
    for i, (phase, session, cost, turns) in enumerate([
        ("analysis", "a", 1, 29), ("analysis salvage", "a", 1.5, 3),
        ("repair", "b", 2, 7), ("repair report recovery", "b", 2.5, 3),
    ]):
        events.extend([{"kind": "request", "phase": phase, "timestamp": i * 2},
                       {"kind": "result", "timestamp": i * 2 + 1, "subtype": "success",
                        "sessionId": session, "cost": cost, "turns": turns}])
    trace = run / "logs/agent3-A.jsonl"
    trace.write_text("\n".join(map(json.dumps, events)))
    archive = tmp_path / "run.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for f in run.rglob("*"):
            if f.is_file():
                z.write(f, f"wrapper/{f.relative_to(tmp_path).as_posix()}")
        z.write(trace, "wrapper/run/agent2/attempts/transcript.jsonl")
    summary = summarize_run(archive)
    assert summary == summarize_run(run)
    assert summary["batchSeconds"] == 17 and summary["agent2Seconds"] == 5
    assert summary["salvageReturns"] == summary["finalIncompleteTickets"] == 1
    assert summary["repairReportRecoveryCalls"] == 1
    assert summary["sdkCostUsd"] == 4
    assert summary["reportedSdkTurns"] == 36 and summary["ticketBudgetUsed"] == 19


def test_ambiguous_archive_does_not_mix_runs(tmp_path):
    import pytest

    archive = tmp_path / "two.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("A/analysis-report.json", "{}")
        z.writestr("B/code-knowledge.json", "{}")
    with pytest.raises(ValueError, match="multiple runs"):
        summarize_run(archive)


def test_archive_rejects_separate_direct_trace_and_report(tmp_path):
    import pytest

    archive = tmp_path / "mixed.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("one/analysis-report.json", "{}")
        z.writestr("two/agent3-D.jsonl", "{}")
    with pytest.raises(ValueError, match="multiple runs"):
        summarize_run(archive)


def test_screened_tickets_are_not_analysis_failures_on_old_or_new_runs(tmp_path):
    data = {"runtimeProfile": {"agent3Seconds": 20, "agent3SetupSeconds": 3},
            "tickets": [
                {"analysisStatus": "incomplete", "blockers": {"kind": "excluded"}},
                {"analysisStatus": "not_executed", "blockers": {"kind": "duplicate"}},
                {"analysisStatus": "not_executed", "blockers": {"kind": "needs_ticket_info"}},
                {"analysisStatus": "incomplete", "phaseSeconds": {"analysis": 10, "delivery": 2}},
            ]}
    (tmp_path / "analysis-report.json").write_text(json.dumps(data))
    result = summarize_run(tmp_path)
    assert result["finalIncompleteTickets"] == 1
    assert result["screenedTickets"] == 2 and result["notExecutedTickets"] == 1
    assert result["agent3SetupSeconds"] == 3
    assert result["agent3UnattributedSeconds"] == 5


def test_sideline_keeps_not_executed_status():
    from bugfix_platform.agents.analyst.attempt import _sideline_entry, _attempt_from_entry, _persist_ticket_entry
    from tests.platform.test_analyze_sdk import _sdk_ticket

    for pool in ("excluded", "duplicate", "hard_reject", "security"):
        ticket = _sdk_ticket().model_copy(update={"pool": pool})
        entry = _sideline_entry(ticket)
        attempt = _attempt_from_entry(entry, revision=None, session_id=None)
        result = _persist_ticket_entry(None, entry, attempt, already_locked=False)
        assert result["analysisStatus"] == "not_executed"


def test_resume_remainder_uses_this_run_only(tmp_path):
    data = {"runtimeProfile": {"agent3Seconds": 10, "agent3SetupSeconds": 1,
                               "agent3PersistenceSeconds": 2, "agent3UnattributedSeconds": 1},
            "tickets": [{"phaseSeconds": {"analysis": 99}}, {"phaseSeconds": {"analysis": 6}}]}
    (tmp_path / "analysis-report.json").write_text(json.dumps(data))
    result = summarize_run(tmp_path)
    assert result["agent3UnattributedSeconds"] == 1
    assert result["ticketPhaseSeconds"]["analysis"] == 105
