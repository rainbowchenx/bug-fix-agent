"""Phase-one analysis budgets and handoff, without a live model."""
import pytest

from bugfix_platform.sdk.cartography import _build_prompt, map_max_turns, resolve_cartography_max_turns
from tests.platform.test_investigation_batches import complete, investigate_groups, request


def test_map_budget_independent_of_group(monkeypatch):
    for name in ("BUGFIX_CARTOGRAPHY_MAX_TURNS", "BUGFIX_MAP_MAX_TURNS"):
        monkeypatch.delenv(name, raising=False)
    assert map_max_turns() == 24
    monkeypatch.setenv("BUGFIX_MAP_MAX_TURNS", "32")
    assert map_max_turns() == 32
    assert resolve_cartography_max_turns(ticket_count=8) == 62
    assert map_max_turns(10) == 10
    monkeypatch.setenv("BUGFIX_MAP_MAX_TURNS", "12")
    assert map_max_turns() == 12


def test_selected_modules_and_map_budget_invalidate_map(tmp_path, monkeypatch):
    req = request(tmp_path / "repo", 4)
    for t, name in zip(req.defect_batch.tickets, ["Settings", "Preview", "Preview", "Hidden"]):
        t.testModule = name
        t.title = "private defect details"
    maps = []
    investigations = []

    def runner(r):
        if r.map_only:
            assert not r.defect_batch.tickets
            maps.append(_build_prompt(r))
        else:
            investigations.extend(t.defectId for t in r.defect_batch.tickets)
        return complete(r)

    def run(ids):
        investigate_groups(req, runner, grouping="cluster", ticket_ids=ids,
                           artifact_dir=tmp_path / "out", resume_dir=tmp_path / "out")

    monkeypatch.setenv("BUGFIX_MAP_MAX_TURNS", "24")
    run(["0", "1", "2"])
    assert maps[0].index("Preview") < maps[0].index("Settings")
    assert "Hidden" not in maps[0] and "private defect details" not in maps[0]
    run(["0", "1", "2"])
    assert len(maps) == 1
    monkeypatch.setenv("BUGFIX_MAP_MAX_TURNS", "32")
    run(["0", "1", "2"])
    assert len(maps) == 2
    run(["3"])
    assert "Hidden" in maps[-1] and "Preview" not in maps[-1]
    run(["0", "1", "2", "3"])
    assert sorted(investigations) == ["0", "1", "2", "3"]


def test_cached_map_loss_still_marks_final_result_partial(tmp_path):
    req = request(tmp_path / "repo", 1)
    calls = []

    def runner(r):
        calls.append(r.map_only)
        result = complete(r)
        if r.map_only:
            result.knowledge.contentLoss = ["architecture.modules[0]:bad_module"]
        result.knowledge.partial = bool(result.knowledge.contentLoss)
        for match in result.knowledge.defectCodeMatches:
            match.investigationRetryable = False
            match.storageStatus = "saved"
        return result

    for _ in range(2):
        result = investigate_groups(req, runner, grouping="cluster", artifact_dir=tmp_path / "art",
                                    resume_dir=tmp_path / "art")
        assert result.knowledge.contentLoss and result.knowledge.partial
        assert result.knowledge.investigationProgress["repositoryMap"]["reused"] is bool(_)
        assert result.knowledge.investigationProgress["stopReason"] == "partial"
    assert calls == [True, False]


def test_prompt_reuses_contained_quote_without_losing_distinct_refs():
    from bugfix_platform.sdk.analyze_evidence import prompt_investigation

    def ref(key, repo, start, text):
        return dict(evidenceId=key, repoPath=repo, path="src/a.ts", startLine=start,
                    endLine=start + text.count("\n"), snippet=text, contentDigest="a"*64, claim=key)

    refs = [ref("a", ".", 5, "line5\nline6\nline7"), ref("b", ".", 6, "line6"),
            ref("c", "other", 6, "line6"), ref("d", ".", 7, "contradiction")]
    packet, deferred = prompt_investigation({"verifiedReferences": refs})
    a, b, c, d = packet["verifiedReferences"]
    assert "line6" in a["snippet"] and "snippet" not in b and b["quotedIn"] == "a"
    assert b["claim"] == "b" and b["evidenceId"] == "b" and refs[1]["snippet"] == "line6"
    assert c["snippet"] == "line6" and d["snippet"] == "contradiction"
    assert not deferred

def test_workflow_timing_survives_publication(tmp_path):
    import json
    from bugfix_platform.workflow import run_three_agent_workflow
    from tests.helpers import defect_batch_from_hc1, ensure_git_repo

    work = ensure_git_repo(tmp_path / "repo")
    out = tmp_path / "out"
    result = run_three_agent_workflow(work_dir=work, artifact_dir=out, defect_batch=defect_batch_from_hc1(),
                                      analyze_mode="heuristic", cartography_mode="heuristic")
    assert result.ok
    progress = json.loads((out / "code-knowledge.json").read_text(encoding="utf-8"))["investigationProgress"]
    profile = json.loads((out / "analysis-report.json").read_text(encoding="utf-8"))["runtimeProfile"]
    assert progress["agent2Seconds"] >= progress["trialSeconds"] >= 0
    assert profile["batchSeconds"] >= profile["agent3Seconds"] >= 0


def test_batch_seconds_survives_wall_clock_skew(tmp_path, monkeypatch):
    """墙钟被校时拉慢时，batchSeconds 仍不得小于 agent3Seconds。"""
    import json
    import time as _time

    from bugfix_platform.workflow import graph as graph_module
    from bugfix_platform.workflow import run_three_agent_workflow
    from tests.helpers import defect_batch_from_hc1, ensure_git_repo

    class SkewedClock:
        monotonic = staticmethod(_time.monotonic)

        @staticmethod
        def time():
            # 墙钟比 monotonic 慢 30 秒，模拟虚机/校时漂移。
            return _time.time() - 30

    ensure_git_repo(tmp_path / "repo")
    monkeypatch.setattr(graph_module, "time", SkewedClock)
    out = tmp_path / "out"
    result = run_three_agent_workflow(work_dir=tmp_path / "repo", artifact_dir=out,
                                      defect_batch=defect_batch_from_hc1(),
                                      analyze_mode="heuristic", cartography_mode="heuristic")
    assert result.ok
    profile = json.loads((out / "analysis-report.json").read_text(encoding="utf-8"))["runtimeProfile"]
    assert profile["batchSeconds"] >= profile["agent3Seconds"] >= 0


@pytest.mark.parametrize("mode", [
    "extend", "no_read", "no_gap", "stale", "complete", "explicit", "cost", "missing",
    "unbound", "again", "failed", "no_session", "unrelated", "history",
])
def test_progress_based_followup(tmp_path, monkeypatch, mode):
    from types import SimpleNamespace
    from bugfix_platform.sdk.analyze import AnalyzeRequest, analysis_budget, run_claude_analyze
    from tests.platform.test_analyze_sdk import _install_fake_sdk, _sdk_ticket, _sdk_routed

    class ResultMessage(SimpleNamespace):
        pass

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.delenv("BUGFIX_ANALYZE_MAX_TURNS", raising=False)
    budget = analysis_budget(24 if mode == "explicit" else None)
    file = tmp_path / "preview.ts"
    file.write_text("export function preview() { return start(); }\nexport const unrelated = 1;")
    history = None
    if mode == "history":
        from bugfix_contracts.repair import AnalysisReadRange, AnalysisToolHistory
        from bugfix_platform.sdk.source_search import file_digest
        history = AnalysisToolHistory(sessionId="old", workDir=str(tmp_path), reads=[
            AnalysisReadRange(path=file.name, digest=file_digest(file), offset=1, limit=1,
                              result="export function preview() { return start(); }"),
        ])
    candidate = {"path": file.name, "symbol": "preview", "snippet": "return start();"}
    partial = _sdk_routed()
    partial.update(outcome="unlocalized", proposedFix=None, localization={"candidates": [candidate]})
    partial["rootCause"]["openQuestions"] = ["Trace preview() caller before deciding."]
    if mode == "unbound":
        candidate["snippet"] = "wrong line"
    if mode == "no_gap":
        partial["rootCause"]["openQuestions"] = []
    if mode == "unrelated":
        partial["rootCause"]["openQuestions"] = ["Check another module"]
    if mode == "complete":
        partial.update(outcome="plan_only", proposedFix={"summary": "fix", "targetFiles": ["preview.ts"]})
    if mode == "missing":
        partial.update(outcome="needs_ticket_info", blockers={"kind": "needs_ticket_info", "detail": "no steps"})
    final = _sdk_routed()
    final["localization"]["candidates"] = [candidate]
    attempts = []
    prompts = []

    async def query(*, prompt, options):
        prompts.append(prompt)
        attempts.append(options)
        turn = len(attempts)
        if turn == 1 and mode != "no_read":
            params = {"file_path": file.name, "offset": 2 if history else 1}
            yield SimpleNamespace(content=[SimpleNamespace(name="Read", id="r", input=params)])
            text = file.read_text().splitlines()[-1] if history else file.read_text()
            yield SimpleNamespace(content=[SimpleNamespace(tool_use_id="r", content=text)])
        if turn == 2 and mode == "stale":
            file.write_text("changed")
        if turn == 3 and mode == "failed":
            raise RuntimeError("extension unavailable")
        stop = turn == 1 or (turn == 3 and mode == "again")
        subtype = "error_max_turns" if stop else "success"
        yield ResultMessage(
            session_id=None if mode == "no_session" else "same", is_error=stop,
            num_turns=options["max_turns"] + 1 if stop else 1,
            subtype="error_max_budget_usd" if mode == "cost" else subtype,
            result="", structured_output=None if stop else partial if turn == 2 else final,
        )

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(
        work_dir=str(tmp_path), ticket=_sdk_ticket(), routed=_sdk_routed(), turn_budget=budget,
        tool_history=history,
    ))
    assert f"Initial analysis budget: {attempts[0]['max_turns']} turns" in prompts[0]
    assert all("Initial analysis budget:" not in text for text in prompts[1:])
    if mode in {"extend", "again", "failed"}:
        assert len(attempts) == 3
        assert attempts[1]["tools"] == [] and "Read" in attempts[2]["allowed_tools"]
        assert attempts[2]["resume"] == "same" and attempts[2]["max_turns"] == 7
        assert budget.used <= 36 and budget.extended
        assert {"analysis", "analysis salvage", "analysis extension"} <= budget.phase_seconds.keys()
        if mode == "extend":
            assert result.source == "sdk" and result.payload["outcome"] == "plan_only"
            assert not result.budget_stopped and "extension" in result.detail
        else:
            assert result.source == "sdk_fallback" and result.payload["localization"]["candidates"]
    else:
        assert len(attempts) <= 2 and budget.used <= (24 if mode == "explicit" else 29)


def test_extension_cannot_also_launch_disposition_probe(tmp_path):
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_disposition_report import disposition, _batch, _knowledge, run_analyst

    calls = []

    def analyze(req):
        calls.append(req)
        req.turn_budget.extended = True
        return AnalyzeResult(ok=True, source="sdk", payload=disposition())

    report = run_analyst(work_dir=tmp_path, defect_batch=_batch(), code_knowledge=_knowledge(tmp_path),
                         analyze_fn=analyze, artifact_dir=tmp_path / "out")
    assert len(calls) == 1
    assert report.tickets[0].outcome == "unlocalized"
