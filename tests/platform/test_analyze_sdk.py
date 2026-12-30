import json
import pytest
from pathlib import Path

from bugfix_platform.agents.analyst import run_analyst
from bugfix_contracts import CodeKnowledge, DefectBatch
from bugfix_platform.sdk.analyze import (
    ANALYZE_TOOLS,
    DEFAULT_ANALYZE_MAX_TURNS,
    AnalyzeRequest,
    AnalyzeResult,
    _SYSTEM_PROMPT,
    _build_prompt,
    analyze_allowed_tools,
    analyze_mode_from_env,
    heuristic_analyze,
    parse_analyze_payload,
    run_claude_analyze,
    select_ticket_spec_dirs,
)
from bugfix_platform.sdk.codegraph import ensure_codegraph
from bugfix_platform.workflow import run_three_agent_workflow

ROOT = Path(__file__).resolve().parents[2]
HC1 = ROOT / "tests" / "fixtures" / "defect-batch" / "hc1-raw.json"


def test_analyze_prompt_includes_architecture_map():
    from bugfix_contracts.defect_batch import BatchTicket

    ticket = BatchTicket(
        defectId="1",
        title="osd overlay",
        pool="strict",
        expectQuality="explicit",
        intentRationale="小图上拖动 OSD 后消失，是叠加位置交互问题",
    )
    req = AnalyzeRequest(
        work_dir="/tmp",
        ticket=ticket,
        routed={"outcome": "plan_only", "localization": {"candidates": []}},
        cartography_profile="device_web",
        architecture={
            "summary": "Device-web dual-entry map",
            "entryPoints": ["src/main-pc.js"],
            "modules": [{"id": "Config", "path": "src/Config", "role": "route_module"}],
        },
        reading_playbook="device_web read order: split PC vs mobile",
    )
    prompt = _build_prompt(req)
    assert "An empty candidate list alone" in prompt
    assert "Device-web dual-entry map" in prompt
    assert "src/Config" in prompt
    assert "device_web" in prompt
    assert "叠加位置交互" in prompt
    assert "upstreamInvestigation and any previousAttempt" in _SYSTEM_PROMPT
    assert "without searching or reading code again" in _SYSTEM_PROMPT
    assert "Follow applicable project instructions from CLAUDE.md" in _SYSTEM_PROMPT
    assert "AGENTS.md" in _SYSTEM_PROMPT
    assert "required project rules" in _SYSTEM_PROMPT
    assert "suggestedVerify.behavior" in _SYSTEM_PROMPT
    assert ANALYZE_TOOLS == ["Read", "Glob", "Grep"]
    assert "Reuse verifiedReferences as live source quotations" in _SYSTEM_PROMPT
    assert "Read that range directly" in _SYSTEM_PROMPT
    assert "newEvidenceRefs" in _SYSTEM_PROMPT
    assert "candidate:1" in _SYSTEM_PROMPT


def test_analyze_prompt_carries_distilled_fields_and_source_document():
    from bugfix_contracts.defect_batch import BatchTicket, SourceDocument

    ticket = BatchTicket(
        defectId="1",
        title="osd overlay",
        pool="strict",
        expectQuality="explicit",
        observed="蒸馏后的现象",
        sourceDocument=SourceDocument(recordId="1", description="原始现象全文XYZ", sha256="0" * 64),
    )
    prompt = _build_prompt(
        AnalyzeRequest(
            work_dir="/tmp",
            ticket=ticket,
            routed={"outcome": "plan_only", "localization": {"candidates": []}},
        )
    )
    assert "蒸馏后的现象" in prompt
    assert "sourceDocument:" in prompt
    assert "原始现象全文XYZ" in prompt


def test_analyze_prompt_includes_only_ticket_spec_dirs():
    from bugfix_contracts.defect_batch import BatchTicket

    ticket = BatchTicket(
        defectId="1",
        title="回放灰屏",
        pool="strict",
        expectQuality="explicit",
    )
    req = AnalyzeRequest(
        work_dir="/tmp",
        ticket=ticket,
        routed={
            "outcome": "plan_only",
            "localization": {
                "candidates": [
                    {"repoPath": ".", "path": "src/HCBVideo/player.vue", "why": "token"}
                ]
            },
        },
        architecture={
            "summary": "mf",
            "modules": [
                {
                    "id": "HCBVideo",
                    "path": "src/HCBVideo",
                    "notes": "回放; spec: .trellis/spec/src/HCBVideo/frontend",
                }
            ],
        },
        spec_atlas={
            "frameworkId": "trellis",
            "entries": [
                {"path": ".trellis/spec/src/HCBVideo/frontend", "kind": "doc_ref"},
                {"path": ".trellis/spec/src/HCBPortal/frontend", "kind": "doc_ref"},
            ],
        },
    )
    prompt = _build_prompt(req)
    assert "specAtlas" not in prompt
    assert "strongest candidate" in prompt
    verified = _build_prompt(req, investigation={"verifiedReferences": [
        {"repoPath": ".", "path": "src/HCBVideo/player.vue", "evidenceId": "C1"},
    ]})
    assert "Start from verifiedReferences" in verified and "C1" in verified
    assert "HCBPortal/frontend" not in prompt
    assert "HCBVideo/frontend" in prompt
    assert "ticketSpecDirs" in prompt
    dirs = select_ticket_spec_dirs(
        req.spec_atlas, req.architecture, req.routed
    )
    assert dirs
    assert any("HCBVideo/frontend" in p for p in dirs)
    assert not any("HCBPortal" in p for p in dirs)


def test_flat_trellis_indexes_are_offered_when_no_module_spec_matches():
    dirs = select_ticket_spec_dirs(
        {
            "frameworkId": "trellis",
            "entries": [
                {"path": ".trellis/spec/index.md", "kind": "doc_ref"},
                {"path": ".trellis/spec/guides", "kind": "doc_ref"},
                {"path": ".trellis/spec/frontend", "kind": "doc_ref"},
                {"path": ".trellis/spec/backend", "kind": "doc_ref"},
            ],
        },
        {"modules": [{"id": "Playback", "path": "src/Playback"}]},
        {"localization": {"candidates": [{"repoPath": ".", "path": "src/Playback/useTimeline.js"}]}},
    )
    assert dirs
    assert len(dirs) <= 2
    assert all(item.startswith(".trellis/spec/") for item in dirs)


def test_analyze_tools_include_codegraph_only_when_ready():
    from bugfix_platform.sdk.codegraph import CodeGraphStatus

    assert analyze_allowed_tools(None) == ["Read", "Glob", "Grep"]
    assert "codegraph_explore" not in analyze_allowed_tools(
        CodeGraphStatus(ready=False, bin="/usr/bin/codegraph")
    )
    ready = analyze_allowed_tools(CodeGraphStatus(ready=True, bin="/usr/bin/codegraph"))
    assert ready[:3] == ["Read", "Glob", "Grep"]
    assert "codegraph_explore" in ready
    assert "codegraph_callers" in ready


def test_analyze_system_prompt_prefers_codegraph_for_structural_questions():
    text = _SYSTEM_PROMPT.lower()
    assert text.index("upstreaminvestigation") < text.index("prefer codegraph")
    assert text.index("prefer codegraph") < text.index("path-scoped grep/glob")


def test_parse_analyze_payload_fence():
    text = """Here is the analysis:
```json
{"outcome":"plan_only","rootCause":{"summary":"null deref","ruledOut":[],"openQuestions":[],"questions":[],"claims":[]},"proposedFix":{"summary":"guard null","steps":["add check"],"targetFiles":["a.ts"]},"confidence":"medium"}
```
"""
    parsed = parse_analyze_payload(text)
    assert parsed is not None
    assert parsed["outcome"] == "plan_only"
    assert parsed["proposedFix"]["summary"] == "guard null"


def test_parse_keeps_candidate_snippet_and_prompt_requires_it():
    from bugfix_contracts.analysis_report import LocCandidate
    from bugfix_platform.sdk.analyze import _merge_with_routed

    assert "snippet" in _SYSTEM_PROMPT.lower() or "excerpt" in _SYSTEM_PROMPT.lower()
    text = """```json
{"outcome":"plan_only","rootCause":{"summary":"handleFail swallows","ruledOut":[],"openQuestions":[],"questions":[],"claims":[]},"proposedFix":{"summary":"rethrow","steps":[],"targetFiles":["src/a.ts"]},"localization":{"candidates":[{"repoPath":".","path":"src/a.ts","symbol":"handleFail","why":"empty catch","snippet":"function handleFail() { return; }"}],"notes":""},"confidence":"medium"}
```"""
    parsed = parse_analyze_payload(text)
    assert parsed is not None
    cand = parsed["localization"]["candidates"][0]
    assert cand.get("snippet") == "function handleFail() { return; }"
    merged = _merge_with_routed(
        {"outcome": "plan_only", "localization": {"candidates": []}},
        parsed,
        apply_fix=True,
    )
    kept = LocCandidate.model_validate(merged["localization"]["candidates"][0])
    assert kept.snippet == "function handleFail() { return; }"


def test_heuristic_analyze_annotates(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert analyze_mode_from_env("heuristic") == "heuristic"

    from bugfix_contracts.defect_batch import BatchTicket

    ticket = BatchTicket(
        defectId="1",
        title="t",
        pool="strict",
        expectQuality="explicit",
    )
    routed = {
        "outcome": "plan_only",
        "proposedFix": {"summary": "s", "steps": [], "targetFiles": ["a.ts"]},
        "rootCause": {"summary": "pending", "ruledOut": [], "openQuestions": [], "questions": [], "claims": []},
        "localization": {"candidates": [{"repoPath": ".", "path": "a.ts"}]},
        "confidence": "medium",
        "verifyStatus": "skipped",
        "suggestedVerify": {"steps": [], "executed": False},
        "blockers": None,
        "patch": None,
    }
    result = heuristic_analyze(AnalyzeRequest(work_dir="/tmp", ticket=ticket, routed=routed))
    assert result.source == "heuristic"
    assert "heuristic mode" in " ".join(result.payload["rootCause"]["openQuestions"])


def test_analyst_uses_injected_analyze_fn(tmp_path: Path):
    work = tmp_path / "repo"
    work.mkdir()
    (work / "package.json").write_text(
        json.dumps({"name": "x", "dependencies": {"electron": "1"}}), encoding="utf-8"
    )
    (work / "src").mkdir()
    (work / "src" / "preview-player.ts").write_text("export {}\n", encoding="utf-8")

    batch = DefectBatch.model_validate(
        {
            "schemaVersion": "0.5.0",
            "productLine": "hc",
            "posture": "alpha",
            "generatedAt": "2026-01-01T00:00:00Z",
            "funnel": {"total": 1, "strict": 1},
            "tickets": [
                {
                    "defectId": "D1",
                    "title": "[回放] preview glitch",
                    "pool": "strict",
                    "expectQuality": "explicit",
                    "testModule": "回放",
                    "titleTag": "回放",
                    "intent": "ui_layout",
                    "observed": "glitch",
                    "expected": "smooth",
                    "steps": "open preview",
                }
            ],
        }
    )
    knowledge = CodeKnowledge.model_validate(
        {
            "schemaVersion": "0.4.0",
            "productLine": "hc",
            "workDir": str(work),
            "partial": False,
            "generatedAt": "2026-01-01T00:00:00Z",
            "repoRoots": [{"path": "."}],
            "cartographyProfile": "electron_node",
            "secondaryHints": [],
            "techStack": {"languages": ["ts"], "frameworks": ["electron"]},
            "architecture": {"summary": "mini", "entryPoints": [], "modules": []},
            "conventions": {"fromClaudeMd": [], "fromRules": []},
            "boundSkills": [],
            "specAtlas": {"frameworkId": "unknown", "entries": []},
            "capabilities": {"codeGraph": False, "runtimeVerify": False},
            "defectCodeMatches": [
                {
                    "defectId": "D1",
                    "candidates": [
                        {
                            "repoPath": ".",
                            "path": "src/preview-player.ts",
                            "why": "token",
                            "source": "heuristic",
                        }
                    ],
                    "confidence": "medium",
                }
            ],
        }
    )

    calls = {"n": 0}

    def fake_analyze(req: AnalyzeRequest) -> AnalyzeResult:
        calls["n"] += 1
        assert req.cartography_profile == "electron_node"
        assert req.architecture is not None
        return AnalyzeResult(
            ok=True,
            source="sdk",
            payload={
                **req.routed,
                "outcome": "plan_only",
                "rootCause": {
                    "summary": "Race in preview player init",
                    "ruledOut": ["network"],
                    "openQuestions": [], "questions": [], "claims": [],
                },
                "proposedFix": {
                    "summary": "Serialize init before play()",
                    "steps": ["guard re-entry"],
                    "targetFiles": ["src/preview-player.ts"],
                },
                "confidence": "high",
            },
        )

    report = run_analyst(
        work_dir=work,
        defect_batch=batch,
        code_knowledge=knowledge,
        analyze_fn=fake_analyze,
    )
    assert calls["n"] == 1
    assert report.tickets[0].rootCause.summary == "Race in preview player init"
    assert report.tickets[0].confidence == "high"
    assert "analyze=sdk" in (report.tickets[0].localization.notes or "")


def test_analyst_forwards_spec_atlas_and_codegraph(tmp_path: Path, monkeypatch):
    from bugfix_platform.sdk.codegraph import CodeGraphStatus

    work = tmp_path / "repo"
    work.mkdir()
    (work / "package.json").write_text(json.dumps({"name": "x"}), encoding="utf-8")
    (work / "src").mkdir()
    (work / "src" / "HCBVideo").mkdir()
    (work / "src" / "HCBVideo" / "player.vue").write_text("<template></template>\n", encoding="utf-8")

    batch = DefectBatch.model_validate(
        {
            "schemaVersion": "0.5.0",
            "productLine": "hc",
            "posture": "alpha",
            "generatedAt": "2026-01-01T00:00:00Z",
            "funnel": {"total": 1, "strict": 1},
            "tickets": [
                {
                    "defectId": "D1",
                    "title": "回放灰屏",
                    "pool": "strict",
                    "expectQuality": "explicit",
                    "intent": "logic",
                    "observed": "grey",
                    "expected": "ok",
                    "steps": "play",
                }
            ],
        }
    )
    knowledge = CodeKnowledge.model_validate(
        {
            "schemaVersion": "0.4.0",
            "productLine": "hc",
            "workDir": str(work),
            "partial": False,
            "generatedAt": "2026-01-01T00:00:00Z",
            "repoRoots": [{"path": "."}],
            "cartographyProfile": "micro_frontend",
            "secondaryHints": [],
            "techStack": {"languages": ["js"], "frameworks": ["vue"]},
            "architecture": {
                "summary": "mf",
                "entryPoints": [],
                "modules": [{"id": "HCBVideo", "path": "src/HCBVideo"}],
            },
            "conventions": {"fromClaudeMd": [], "fromRules": []},
            "boundSkills": [],
            "specAtlas": {
                "frameworkId": "trellis",
                "entries": [
                    {
                        "path": ".trellis/spec/src/HCBVideo/frontend",
                        "kind": "doc_ref",
                    }
                ],
            },
            "capabilities": {"codeGraph": True, "runtimeVerify": False},
            "defectCodeMatches": [
                {
                    "defectId": "D1",
                    "candidates": [
                        {
                            "repoPath": ".",
                            "path": "src/HCBVideo/player.vue",
                            "why": "token",
                            "source": "codegraph",
                        }
                    ],
                    "confidence": "medium",
                }
            ],
        }
    )
    ready = CodeGraphStatus(ready=True, bin="/usr/bin/codegraph", roots=[str(work)])
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.run.ensure_codegraph",
        lambda *a, **k: ready,
    )
    seen: dict = {}

    def fake_analyze(req: AnalyzeRequest) -> AnalyzeResult:
        seen["spec"] = req.spec_atlas
        seen["cg"] = req.codegraph
        return AnalyzeResult(
            ok=True,
            source="sdk",
            payload={
                **req.routed,
                "outcome": "plan_only",
                "rootCause": {
                    "summary": "decoder stall",
                    "ruledOut": [],
                    "openQuestions": [], "questions": [], "claims": [],
                },
                "proposedFix": {
                    "summary": "reset decoder",
                    "steps": [],
                    "targetFiles": ["src/HCBVideo/player.vue"],
                },
                "confidence": "medium",
            },
        )

    report = run_analyst(
        work_dir=work,
        defect_batch=batch,
        code_knowledge=knowledge,
        analyze_fn=fake_analyze,
    )
    assert report.tickets[0].outcome == "plan_only"
    assert seen["spec"]["frameworkId"] == "trellis"
    assert seen["cg"] is ready


def test_workflow_heuristic_analyze_mode(tmp_path: Path, monkeypatch):
    from tests.helpers import ensure_git_repo

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    work = ensure_git_repo(tmp_path / "mini")
    (work / "src").mkdir(parents=True, exist_ok=True)
    (work / "package.json").write_text(
        json.dumps({"name": "mini-hc", "version": "0.0.1", "dependencies": {"electron": "30.0.0"}}),
        encoding="utf-8",
    )
    (work / "CLAUDE.md").write_text("# Mini\nUse CodeGraph for search.\n", encoding="utf-8")
    (work / "src" / "preview-player.ts").write_text("export const preview = 1;\n", encoding="utf-8")
    (work / "src" / "回放.ts").write_text("export {}\n", encoding="utf-8")
    (work / "src" / "检索.ts").write_text("export {}\n", encoding="utf-8")

    from tests.helpers import defect_batch_from_hc1

    result = run_three_agent_workflow(
        work_dir=work,
        product_line="hc",
        posture="alpha",
        defect_batch=defect_batch_from_hc1(),
        analyze_mode="heuristic",
    )
    assert result.ok is True
    assert result.artifacts.analysis_report is not None
    planish = [t for t in result.artifacts.analysis_report.tickets if t.outcome == "plan_only"]
    assert planish
    assert any("heuristic" in (t.localization.notes or "") for t in planish)


def _sdk_ticket():
    from bugfix_contracts.defect_batch import BatchTicket

    return BatchTicket(
        defectId="D1",
        title="t",
        pool="strict",
        expectQuality="explicit",
        observed="preview glitch",
    )


def _sdk_routed() -> dict:
    return {
        "outcome": "plan_only",
        "proposedFix": {"summary": "inspect", "steps": [], "targetFiles": []},
        "rootCause": {"summary": "pending", "ruledOut": [], "openQuestions": [], "questions": [], "claims": []},
        "localization": {"candidates": [], "notes": ""},
        "confidence": "low",
        "verifyStatus": "skipped",
        "suggestedVerify": {"steps": [], "executed": False},
        "blockers": None,
        "patch": None,
    }


def _install_fake_sdk(monkeypatch, options_cls, query_fn, result_message_cls):
    import sys
    import types

    fake = types.ModuleType("claude_agent_sdk")
    fake.ClaudeAgentOptions = options_cls
    fake.ResultMessage = result_message_cls
    fake.query = query_fn
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", fake)


@pytest.mark.parametrize("investigation", [
    {},
    {"candidates": [{"repoPath": "app", "path": "boot.py", "source": "grep", "symbol": "boot"}]},
    {"verifiedReferences": [{"evidenceId": "a2:boot", "repoPath": "app", "path": "boot.py", "snippet": "pass"}]},
    {"candidates": [{"repoPath": "web", "path": "web.py"}, {"repoPath": "api", "path": "api.py"}]},
])
@pytest.mark.parametrize("apply_fix", [False, True])
def test_analysis_offers_same_turns_for_all_standard_tickets(tmp_path, monkeypatch, investigation, apply_fix):
    from claude_agent_sdk import ResultMessage
    from bugfix_platform.sdk import analyze

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(analyze, "_select_investigation", lambda _req: investigation)
    offered = []

    async def query(*, prompt, options):
        offered.append(options["max_turns"])
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=14, session_id="session", structured_output=_sdk_routed(),
        )

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(), apply_fix=apply_fix,
    ))
    assert result.ok
    assert offered == [24]


def test_rejected_credentials_block_the_ticket_and_skip_the_next(tmp_path, monkeypatch):
    from bugfix_platform.sdk import credentials

    monkeypatch.setattr(credentials, "_rejected", {})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-bad")
    sessions = []

    class SystemMessage:
        subtype = "api_retry"
        data = {"attempt": 1, "max_retries": 10, "error_status": 401, "error": "authentication_failed"}

    class ResultMessage:
        pass

    async def query(*, prompt, options):
        sessions.append(prompt)
        for _ in range(10):
            yield SystemMessage()

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    results = [
        run_claude_analyze(AnalyzeRequest(str(tmp_path), _sdk_ticket(), _sdk_routed(), artifact_dir=str(tmp_path)))
        for _ in range(2)
    ]

    assert len(sessions) == 1
    for result in results:
        assert result.payload["outcome"] == "other_blocked"
        assert "rejected the credentials (HTTP 401)" in result.detail


def test_analyze_success_prints_final_trace_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_TRACE", "1")
    ticket = _sdk_ticket()

    class AssistantMessage:
        content = []

    class ResultMessage:
        session_id = "test-session"
        structured_output = _sdk_routed()
        result = ""
        subtype = ""
        terminal_reason = ""
        is_error = False

    async def fake_query(*, prompt, options):
        yield AssistantMessage()
        yield ResultMessage()

    _install_fake_sdk(monkeypatch, dict, fake_query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(
        work_dir=str(tmp_path), ticket=ticket, routed=_sdk_routed(), artifact_dir=str(tmp_path),
    ))

    assert result.ok
    assert capsys.readouterr().out.splitlines() == ["[agent3] turn 1"]
    trace = tmp_path / "logs" / f"agent3-{ticket.defectId}.jsonl"
    records = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
    assert [event["kind"] for event in records[-2:]] == ["result", "analysis_timing"]


@pytest.mark.parametrize("salvage", [False, True])
def test_analyze_drains_sdk_error_before_returning_failure(tmp_path, monkeypatch, salvage):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    drained = []

    class ResultMessage:
        session_id = "test-session"
        structured_output = None
        result = ""
        subtype = ""
        terminal_reason = ""
        is_error = True
        errors = ["model service rejected the request"]

    async def fake_query(*, prompt, options):
        result = ResultMessage()
        if salvage and "resume" not in options:
            result.subtype = "error_max_turns"
            yield result
            return
        yield result
        # Code after the terminal frame runs only if the caller drains the stream.
        drained.append(True)

    _install_fake_sdk(monkeypatch, dict, fake_query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(
        work_dir=str(tmp_path), ticket=_sdk_ticket(), routed=_sdk_routed(),
    ))
    assert drained == [True]
    assert result.source == "sdk_fallback"
    if not salvage:
        assert "model service rejected the request" in result.detail


@pytest.mark.parametrize("apply_fix", [False, True])
def test_analysis_keeps_budget_and_recovers_split_answer(tmp_path, monkeypatch, apply_fix):
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("BUGFIX_AGENT3_SHELL", raising=False)
    calls = []
    answer = json.dumps({**_sdk_routed(), "defectId": "D1"})

    async def query(*, prompt, options):
        calls.append(options.max_turns)
        hook = next(h for h in options.hooks["PreToolUse"] if "Read" in (h.matcher or "") and "Bash" in h.matcher)
        event = {"tool_name": "Bash", "tool_input": {"command": "git log -S symbol -- src"}}
        decision = await hook.hooks[0](event, "git", None)
        assert decision["hookSpecificOutput"]["updatedInput"]["timeout"] == 30_000
        for command in ("npm run build", "tsc --noEmit", "echo data > tracked.txt"):
            event = {"tool_name": "Bash", "tool_input": {"command": command}}
            decision = await hook.hooks[0](event, "build", None)
            assert decision["hookSpecificOutput"]["permissionDecision"] == "deny"
        for part in (answer[:31], answer[31:]):
            yield AssistantMessage(content=[TextBlock(text=part)], model="m")
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                            num_turns=3, session_id="s1")

    monkeypatch.setattr("claude_agent_sdk.query", query)
    result = run_claude_analyze(AnalyzeRequest(
        work_dir=str(tmp_path), ticket=_sdk_ticket(), routed=_sdk_routed(), apply_fix=apply_fix,
        investigation_packet={"investigationDisposition": "handoff", "candidates": [], "ruledOut": ["old"]},
    ))
    assert result.ok, result.detail
    assert calls == [24]


def test_detailed_analyze_records_salvage(tmp_path, monkeypatch, capsys):
    from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock

    from bugfix_platform.sdk.trace import trace_output

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    ticket = _sdk_ticket()
    payload = _sdk_routed()
    payload["rootCause"]["summary"] = "Salvaged root cause"

    async def query(*, prompt, options):
        assert options.include_partial_messages
        assert options.thinking == ({"type": "disabled"} if options.resume else None)
        if options.resume:
            yield AssistantMessage(content=[TextBlock(text="Reformatting the report")], model="m")
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=1, session_id="s1", structured_output=payload if options.resume else None,
        )

    _install_fake_sdk(monkeypatch, ClaudeAgentOptions, query, ResultMessage)
    with trace_output("detailed"):
        result = run_claude_analyze(AnalyzeRequest(
            work_dir=str(tmp_path), ticket=ticket, routed=_sdk_routed(), artifact_dir=str(tmp_path),
        ))

    assert result.ok and "salvaged" in result.detail
    live = capsys.readouterr()
    assert f"analysis salvage [{ticket.defectId}]" in live.err
    assert "Reformatting the report" in live.err
    path = tmp_path / "logs" / f"agent3-{ticket.defectId}.jsonl"
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [event["phase"] for event in events if event["kind"] == "request"] == [
        "analysis", "analysis salvage",
    ]
    assert events[-2]["structuredOutput"] == payload
    assert events[-1]["kind"] == "analysis_timing"
    assert events[-1]["cleanupSeconds"] >= 0


def test_resume_unsupported_records_degrade_and_starts_new(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    payload = {
        "outcome": "plan_only",
        "rootCause": {"summary": "race in preview", "ruledOut": [], "openQuestions": [], "questions": [], "claims": []},
        "proposedFix": {"summary": "serialize init", "steps": [], "targetFiles": []},
        "localization": {"candidates": []},
    }

    class ResultMessage:
        pass

    class Result(ResultMessage):
        session_id = "new-sess"
        structured_output = payload
        result = json.dumps(payload)
        is_error = False
        errors: list[str] = []
        subtype = ""
        terminal_reason = ""

    class Opts:
        def __init__(self, **kwargs):
            if "resume" in kwargs:
                raise TypeError("resume not supported")
            self.kwargs = kwargs

    async def fake_query(*, prompt, options):
        assert "resume" not in options.kwargs
        assert options.kwargs["strict_mcp_config"] is True
        assert json.loads(options.kwargs["mcp_servers"]) == {"mcpServers": {}}
        yield Result()

    _install_fake_sdk(monkeypatch, Opts, fake_query, ResultMessage)
    result = run_claude_analyze(
        AnalyzeRequest(
            work_dir=str(tmp_path),
            ticket=_sdk_ticket(),
            routed=_sdk_routed(),
            codegraph=ensure_codegraph(tmp_path),
            resume_session_id="old-sess",
        )
    )
    assert result.source == "sdk"
    assert result.detail and "resume unsupported" in result.detail
    assert "starting new session" in (result.detail or "")
    assert result.payload.get("rootCause", {}).get("summary") == "race in preview"


def test_inaccessible_session_starts_new_with_ticket_state(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    payload = {
        "outcome": "plan_only",
        "rootCause": {"summary": "loaded current defect", "ruledOut": [], "openQuestions": [], "questions": [], "claims": []},
        "proposedFix": {"summary": "retry path", "steps": [], "targetFiles": []},
        "localization": {"candidates": []},
    }
    seen_resume: list[bool] = []

    class ResultMessage:
        pass

    class Result(ResultMessage):
        session_id = "fresh-sess"
        structured_output = payload
        result = json.dumps(payload)
        is_error = False
        errors: list[str] = []
        subtype = ""
        terminal_reason = ""

    class Opts:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    async def fake_query(*, prompt, options):
        resumed = bool((getattr(options, "kwargs", {}) or {}).get("resume"))
        seen_resume.append(resumed)
        if resumed:
            raise RuntimeError("session not found")
        assert "preview glitch" in prompt
        yield Result()

    _install_fake_sdk(monkeypatch, Opts, fake_query, ResultMessage)
    result = run_claude_analyze(
        AnalyzeRequest(
            work_dir=str(tmp_path),
            ticket=_sdk_ticket(),
            routed=_sdk_routed(),
            resume_session_id="dead-sess",
        )
    )
    assert seen_resume == [True, False]
    assert result.source == "sdk"
    assert result.detail and "session inaccessible" in result.detail
    assert "starting new session" in (result.detail or "")
    assert result.payload.get("rootCause", {}).get("summary") == "loaded current defect"


def test_missing_claims_gets_one_format_repair_then_incomplete(tmp_path,monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY','test-key')
    payload={'outcome':'plan_only','rootCause':{'summary':'known partial fact','questions':[]},
        'proposedFix':{'summary':'investigate'},'localization':{'candidates':[]}}
    calls=[]
    class ResultMessage: pass
    class Result(ResultMessage):
        session_id='s';structured_output=payload;result='';is_error=False;errors=[];subtype='';terminal_reason=''
        num_turns=1
    class Opts:
        def __init__(self,**kwargs): self.kwargs=kwargs
    async def query(*,prompt,options):
        calls.append(prompt);yield Result()
    _install_fake_sdk(monkeypatch,Opts,query,ResultMessage)
    result=run_claude_analyze(AnalyzeRequest(str(tmp_path),_sdk_ticket(),_sdk_routed()))
    # 首答缺 claims → 定向纠错；连续相同错误两次即停（1 次探索 + 2 次纠错）。
    assert len(calls) == 3 and result.payload['outcome']=='other_blocked'
    assert 'contract_rejected' in (result.detail or '') or 'claims' in (result.detail or '')
    assert 'known partial fact' in result.payload['rootCause']['summary']
    assert (result.format_repair_usage or {}).get('attempts') == 2


def test_image_configuration_error_not_retried_as_budget_or_session_failure(tmp_path,monkeypatch):
    monkeypatch.setenv('ANTHROPIC_API_KEY','test-key')
    calls=[]
    class ResultMessage: pass
    class Opts:
        def __init__(self,**kwargs): self.kwargs=kwargs
    async def query(*,prompt,options):
        calls.append(prompt)
        raise RuntimeError('model only supports text; image input is unsupported')
        yield
    _install_fake_sdk(monkeypatch,Opts,query,ResultMessage)
    result=run_claude_analyze(AnalyzeRequest(str(tmp_path),_sdk_ticket(),_sdk_routed(),resume_session_id='old'))
    assert len(calls)==1 and 'modality configuration' in result.detail
    assert 'max_turns' not in result.detail


@pytest.mark.parametrize("relative", [False, True])
@pytest.mark.parametrize("complete", [False, True])
def test_skill_read_requires_successful_tool_result(tmp_path,monkeypatch,relative,complete):
    from types import SimpleNamespace
    from bugfix_platform.sdk.skill_inject import InjectedSkill
    monkeypatch.setenv('ANTHROPIC_API_KEY','test-key')
    skill_path=tmp_path/'SKILL.md';skill_path.write_text('Read business setup.')
    skill=InjectedSkill('business',skill_path,'explicit','setup','Read business setup.',('analyze',))
    payload={'outcome':'plan_only','rootCause':{'summary':'hypothesis','questions':[],'claims':[]},
        'proposedFix':{'summary':'investigate'},'localization':{'candidates':[]}}
    class ResultMessage: pass
    class Result(ResultMessage):
        session_id='s';structured_output=payload if complete else None;result='';is_error=False;errors=[];subtype='';terminal_reason=''
    class Opts:
        def __init__(self,**kwargs): self.kwargs=kwargs
    failed=[True]
    async def query(*,prompt,options):
        yield SimpleNamespace(content=[SimpleNamespace(name='Read',id='r1',input={'file_path':'SKILL.md' if relative else str(skill_path)})])
        yield SimpleNamespace(content=[SimpleNamespace(tool_use_id='r1',is_error=failed[0],content='tool response')])
        yield Result()
    _install_fake_sdk(monkeypatch,Opts,query,ResultMessage)
    req=AnalyzeRequest(str(tmp_path),_sdk_ticket(),_sdk_routed(),injected_skills=(skill,))
    assert run_claude_analyze(req).skill_reads==[]
    failed[0]=False
    assert run_claude_analyze(req).skill_reads==[str(skill_path.resolve())]


def test_parse_reports_contract_rejection_reason():
    """JSON 合法但违反契约时，要把原因说出来。

    以前 `_normalize_payload` 抛的 ValueError 被吞成 None，上层统一报
    "sdk returned no parseable JSON analysis" —— 明明解析到了合法 JSON，
    查日志却往"模型没输出 JSON"这个错误方向走。
    """
    dup = {
        "rootCause": {
            "summary": "x",
            "claims": [
                {"claimId": "c1", "statement": "a", "role": "fact",
                 "status": "supported", "evidenceRefs": ["candidate:1"]},
                {"claimId": "c1", "statement": "b", "role": "fact",
                 "status": "supported", "evidenceRefs": ["candidate:1"]},
            ],
            "questions": [],
        }
    }
    notes: list[str] = []
    assert parse_analyze_payload(dup, notes) is None
    assert len(notes) == 1
    assert "duplicate claimId" in notes[0]
    # 明确说是"被契约拒绝"，不是"没解析到 JSON"
    assert "rejected by contract" in notes[0]


def test_parse_no_note_when_input_is_not_json():
    """非 JSON 输入不产生契约拒绝记录 —— 两者必须能区分开。"""
    notes: list[str] = []
    assert parse_analyze_payload("这里没有任何 JSON", notes) is None
    assert notes == []


@pytest.mark.parametrize("salvage_returns_invalid_fields", [False, True])
def test_analysis_preserves_usable_evidence_after_failed_validation(
    tmp_path, monkeypatch, salvage_returns_invalid_fields,
):
    from claude_agent_sdk import ResultMessage
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_TRACE", "off")
    payload = _sdk_routed()
    claim = {"claimId": "C1", "statement": "state is cleared early", "role": "fact", "status": "supported"}
    payload["rootCause"] = {"summary": "state cleared too early", "claims": [claim, claim]}
    (tmp_path / "state.py").write_text("state = None\n", encoding="utf-8")
    payload["localization"]["candidates"] = [{"path": "state.py", "snippet": "state = None"}]
    late = {
        "rootCause": {"summary": "state cleared too early on retry", "claims": []},
        "localization": {"notes": {"invalid": "object"}, "candidates": [
            {"path": "state.py"}, {"path": "missing.py"},
        ]},
    }
    calls = []

    async def query(*, prompt, options):
        calls.append(options["max_turns"])
        # 首答始终是重复 claimId；后续纠错轮按参数决定是否继续返回无效字段。
        body = payload if len(calls) == 1 or salvage_returns_invalid_fields else late
        yield ResultMessage(
            subtype="error_max_turns" if len(calls) == 1 else "success",
            duration_ms=1, duration_api_ms=1, is_error=len(calls) == 1,
            num_turns=2, session_id="analysis",
            structured_output=body,
        )

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    limit = 4 if salvage_returns_invalid_fields else 2
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(), artifact_dir=str(tmp_path / "art"),
        max_turns=limit, turn_budget=TicketTurnBudget(configured_limit=limit),
    ))
    # 完整候选的格式纠错不占分析预算：即使 limit=2 也会再发纠错轮（max_turns=3）。
    assert calls[0] == 1
    assert all(turn == 3 for turn in calls[1:])
    assert len(calls) >= 2
    assert result.source == "sdk_fallback" and result.payload["outcome"] == "other_blocked"
    assert "state cleared too early" in result.payload["rootCause"]["summary"]
    assert [claim["claimId"] for claim in result.payload["rootCause"]["claims"]] == ["C1"]
    assert result.payload["localization"]["candidates"][0]["path"] == "state.py"
    assert result.payload["proposedFix"] == payload["proposedFix"]
    raw, = (tmp_path / "art" / ".bugfix" / "analysis-responses").glob("*.json")
    assert json.loads(raw.read_text(encoding="utf-8"))["responses"][0]["structured_output"] == payload


def test_ticket_validation_keeps_independently_valid_analysis():
    from bugfix_platform.agents.analyst.attempt import _coerce_ticket_entry

    entry = _coerce_ticket_entry({
        **_sdk_routed(), "defectId": "D1", "attemptId": "test-attempt",
        "confidence": "invalid",
        "localization": {"candidates": [{"path": "state.py"}, {"path": []}]},
        "actionability": {"allowed": True},
    })
    assert entry["attemptId"] == "test-attempt"
    assert entry["rootCause"]["summary"] == "pending"
    assert entry["proposedFix"]["summary"] == "inspect"
    assert [item["path"] for item in entry["localization"]["candidates"]] == ["state.py"]
    assert entry["analysisStatus"] == "incomplete"
    assert entry["outcome"] == "other_blocked"
    assert entry["actionability"]["allowed"] is False


def test_parse_unknown_claim_reference_reported():
    bad = {
        "rootCause": {
            "summary": "x",
            "claims": [],
            "questions": [
                {"id": "q1", "kind": "verification", "reason": "r",
                 "relatedClaimIds": ["c9"], "requestedEvidence": "e",
                 "category": "fact", "status": "open",
                 "predecessorId": None, "newEvidenceRefs": []}
            ],
        }
    }
    notes: list[str] = []
    assert parse_analyze_payload(bad, notes) is None
    assert "question references unknown claim" in notes[0]


def test_ticket_usage_and_bounded_tool_policy_include_salvage(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from claude_agent_sdk import HookMatcher
    from bugfix_platform.sdk.codegraph import CodeGraphStatus

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    (tmp_path / "src").mkdir()
    graph_tool = "mcp__codegraph__codegraph_explore"
    attempts = []

    class ResultMessage:
        session_id = "test-session"
        result = ""
        terminal_reason = ""
        is_error = False

        def __init__(self, *, usage, turns, structured_output=None, subtype=""):
            self.usage = usage
            self.num_turns = turns
            self.structured_output = structured_output
            self.subtype = subtype

    def event(**block):
        return SimpleNamespace(content=[SimpleNamespace(**block)])

    async def query(*, prompt, options):
        attempts.append(options["max_turns"])
        if not options.get("resume"):
            # agent3 分析阶段现在带 shell（Windows 上是 PowerShell）
            assert {"Bash", "PowerShell"} <= set(options["allowed_tools"])
            assert not ({"Bash", "PowerShell", "Shell"} & set(options["disallowed_tools"]))
        hook = options["hooks"]["PreToolUse"][-1].hooks[0]

        async def use(tool, params, tool_id):
            result = await hook({"tool_name": tool, "tool_input": params}, tool_id, None)
            return result.get("hookSpecificOutput", {})

        read = {"file_path": "src/a.py", "offset": 30}
        if options.get("resume"):
            assert (await use("Read", read, "salvage-denied"))["permissionDecision"] == "deny"
            yield ResultMessage(usage={"prompt_tokens": 5, "completion_tokens": 7}, turns=1,
                                structured_output=_sdk_routed())
            return

        fallback = {"path": "src", "pattern": "save"}
        assert (await use("Grep", {"pattern": "save"}, "grep-unscoped"))["permissionDecision"] == "deny"
        assert await use("Grep", fallback, "grep") == {}
        yield event(tool_use_id="grep", is_error=False, content="src/a.py")
        search = {"task": "Locate save"}
        assert await use(graph_tool, search, "g") == {}
        yield event(name=graph_tool, id="g", input=search)
        yield event(tool_use_id="g", is_error=False, content="No match")
        assert (await use(graph_tool, search, "g-duplicate"))["permissionDecision"] == "deny"
        assert (await use("Grep", fallback, "grep-duplicate"))["permissionDecision"] == "deny"

        effective = (await use("Read", read, "r"))["updatedInput"]
        assert effective == {**read, "limit": 160}
        yield event(name="Read", id="r", input=effective)
        body = "first\n第二行"
        yield event(tool_use_id="r", is_error=False, content=[{"type": "text", "text": body}])
        assert (await use("Read", effective, "r-duplicate"))["permissionDecision"] == "deny"
        assert await use("Read", {**effective, "offset": 120}, "r-pending") == {}
        yield ResultMessage(usage={"input_tokens": 20, "output_tokens": 4, "cache_read_input_tokens": 100},
                            turns=4, subtype="error_max_turns")

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    import claude_agent_sdk
    claude_agent_sdk.HookMatcher = HookMatcher
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(),
        codegraph=CodeGraphStatus(ready=True, roots=[str(tmp_path)]),
    ))
    assert result.ok
    assert attempts == [24, 3]
    usage = result.usage
    # 同会话账单取累计快照（先 4 轮/20+4+100，再 1 轮/5+7）→ turns/tokens 取较大值，不跨段相加。
    assert (usage.sdkResults, usage.turns, usage.inputTokens, usage.outputTokens, usage.cacheReadTokens) == (2, 4, 20, 7, 100)
    assert (usage.readCalls, usage.readResultLines, usage.readResultBytes) == (1, 2, len("first\n第二行".encode()))
    assert usage.duplicateReadsBlocked == 1
    assert (usage.readRequests, usage.readBlocked, usage.readCalls) == (4, 2, 1)
    assert (usage.codeGraphRequests, usage.codeGraphBlocked, usage.codeGraphCalls) == (2, 1, 1)
    assert (usage.grepGlobRequests, usage.grepGlobBlocked, usage.grepGlobCalls) == (3, 2, 1)


def test_disconnected_codegraph_allows_scoped_search(tmp_path):
    from types import SimpleNamespace
    from bugfix_platform.sdk.analyze_tools import AnalysisTools

    tools = AnalysisTools(str(tmp_path), full_read_paths=["attachment.png"])
    tools.observe(SimpleNamespace(subtype="init", data={"mcp_servers": [{"name": "codegraph", "status": "failed"}]}))
    assert tools.before_tool({"tool_name": "Glob", "tool_input": {"path": "src", "pattern": "*.py"}}) == {}
    assert tools.before_tool({"tool_name": "Read", "tool_input": {"file_path": "attachment.png"}}) == {}


def test_connected_codegraph_precedes_fallback_for_a_search_gap(tmp_path):
    from types import SimpleNamespace
    from bugfix_platform.sdk.analyze_tools import AnalysisTools

    tools = AnalysisTools(str(tmp_path), full_read_paths=[], prefer_codegraph=True)
    tools.observe(SimpleNamespace(subtype="init", data={"mcp_servers": [{"name": "codegraph", "status": "connected"}]}))
    grep = {"tool_name": "Grep", "tool_input": {"path": "src", "pattern": "transition"}}
    assert tools.before_tool(grep)["hookSpecificOutput"]["permissionDecision"] == "deny"
    graph = "mcp__codegraph__codegraph_explore"
    params = {"task": "Find callers of transition"}
    assert tools.before_tool({"tool_name": graph, "tool_input": params}) == {}
    tools.observe(SimpleNamespace(content=[SimpleNamespace(name=graph, id="g", input=params)]))
    tools.observe(SimpleNamespace(content=[SimpleNamespace(tool_use_id="g", is_error=False, content="No matches")]))
    assert tools.before_tool(grep) == {}


@pytest.mark.parametrize("scope", ["src", "."])
def test_search_replays_only_until_a_build_directory_source_changes(tmp_path, scope):
    from types import SimpleNamespace

    from bugfix_platform.sdk.analyze_tools import AnalysisTools
    from bugfix_platform.sdk.source_search import SearchObservations
    from bugfix_platform.workspace_fingerprint import workspace_digest

    source = tmp_path / "src" / "build" / "config.ts"
    source.parent.mkdir(parents=True)
    source.write_text("export const timeout = 5;\n", encoding="utf-8")
    snapshot_digest = workspace_digest(tmp_path)
    params = {"path": scope, "pattern": "timeout"}
    request = {"tool_name": "Grep", "tool_input": params}
    observations = SearchObservations(str(tmp_path))
    observations.observe({"name": "Grep", "id": "a2", "input": params})
    observations.observe({"tool_use_id": "a2", "content": "timeout = 5"})
    tools = AnalysisTools(
        str(tmp_path), full_read_paths=[], source_digest=snapshot_digest,
        upstream_searches=list(observations.records.values()),
    )
    assert "timeout = 5" in tools.before_tool(request)["hookSpecificOutput"]["permissionDecisionReason"]
    source.write_text("export const timeout = 9;\n", encoding="utf-8")
    assert workspace_digest(tmp_path) == snapshot_digest
    assert tools.before_tool(request) == {}
    tools.observe(SimpleNamespace(content=[
        SimpleNamespace(name="Grep", id="live", input=params),
        SimpleNamespace(tool_use_id="live", is_error=False, content="timeout = 9"),
    ]))
    assert tools.before_tool(request)["hookSpecificOutput"]["permissionDecision"] == "deny"
    source.write_text("export const timeout = 3;\n", encoding="utf-8")
    assert tools.before_tool(request) == {}


def test_default_read_of_a_short_file_deduplicates_only_fully_covered_current_lines(tmp_path):
    from bugfix_platform.sdk.analyze_tools import AnalysisTools
    from bugfix_platform.sdk.source_search import file_digest

    source = tmp_path / "short.ts"
    source.write_bytes(b"const a = 1;\r\nconst b = 2;\r\n")
    refs = [
        {"repoPath": ".", "path": source.name, "evidenceId": f"a2:{line}",
         "startLine": line, "endLine": line, "contentDigest": file_digest(source)}
        for line in (1, 2)
    ]
    read = {"tool_name": "Read", "tool_input": {"file_path": source.name}}
    partial = AnalysisTools(str(tmp_path), full_read_paths=[], upstream_references=refs[:1])
    assert partial.before_tool(read)["hookSpecificOutput"]["updatedInput"]["limit"] == 160
    complete = AnalysisTools(str(tmp_path), full_read_paths=[], upstream_references=refs)
    denied = complete.before_tool(read)["hookSpecificOutput"]
    assert denied["permissionDecision"] == "deny"
    assert "a2:1, a2:2" in denied["permissionDecisionReason"]
    assert complete.usage.upstreamReadsBlocked == complete.usage.duplicateReadsBlocked == 1
    source.write_bytes(b"const a = 1;\r\nconst b = 3;\r\n")
    assert complete.before_tool(read)["hookSpecificOutput"]["updatedInput"]["limit"] == 160

def test_graph_quotation_must_match_live_file_at_reported_lines(tmp_path):
    from bugfix_platform.sdk.graph_evidence import verified_graph_ranges

    work = tmp_path / "repo"
    work.mkdir()
    source = work / "current.py"
    source.write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("outside", encoding="utf-8")
    payload = {"content": [{"type": "text", "text": (
        "**`current.py`** — foo\n\n```python\n1\talpha\n2\tstale\n3\tgamma\n```\n"
        "**`../outside.py`** — foo\n\n```python\n1\toutside\n```"
    )}]}
    assert verified_graph_ranges(payload, work, work) == {source: [(1, ["alpha"]), (3, ["gamma"])]}


@pytest.mark.parametrize("limit,initial_turns,retry_turns", [
    (None, 24, 16),
    (28, 23, 15),
])
def test_analysis_retry_and_salvage_share_the_ticket_budget(
    tmp_path, monkeypatch, limit, initial_turns, retry_turns,
):
    """首轮分析、会话恢复重试和 salvage 共用逐票预算；改码完全在预算之外。

    改码曾被算进这个池子：``agent3_max_turns`` 既被分析吃掉，又要给改码留 6 轮，
    结果多改动一次就撞 ``can_edit``。现在改码不发 ``--max-turns``、也不扣预算。

    首轮预留按「扣完仍够 salvage 发满 3 轮」算；``budget.used`` 仍是 20。
    """
    from claude_agent_sdk import ResultMessage
    from bugfix_platform.sdk.fix import FixRequest, run_claude_fix
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    budget = TicketTurnBudget(configured_limit=limit)
    attempts = []

    async def query(*, prompt, options):
        attempts.append(options.get("max_turns"))
        call = len(attempts)
        result = ResultMessage(
            subtype="error_max_turns" if call == 2 else "success", duration_ms=1, duration_api_ms=1,
            is_error=call == 1, num_turns=(8, 10, 2, 6)[call-1], session_id="session",
            errors=["session unavailable"] if call == 1 else None,
            structured_output=_sdk_routed() if call == 3 else None,
            result=(
                '{"semanticReviewStatus":"passed","semanticReviewExecuted":true,'
                '"semanticReview":"The changed guard prevents duplicate submission."}'
            ) if call == 4 else None,
        )
        yield result

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(),
        apply_fix=True, max_turns=limit or DEFAULT_ANALYZE_MAX_TURNS,
        resume_session_id="expired", turn_budget=budget,
    ))
    assert result.ok and budget.used == 20
    req = FixRequest(str(tmp_path), _sdk_ticket(), result.payload, str(tmp_path), turn_budget=budget)
    assert run_claude_fix(req).ok
    # 改码会话不带 --max-turns（None），预算也不因它变化。
    assert attempts == [initial_turns, retry_turns, 3, None]
    assert budget.used == 20 and budget.remaining == (limit or 29) - 20


@pytest.mark.parametrize("resume_unavailable", [False, True])
def test_fix_forks_analysis_and_falls_back_when_session_is_missing(tmp_path, monkeypatch, resume_unavailable):
    from claude_agent_sdk import ResultMessage
    from bugfix_platform.sdk.fix import FixRequest, run_claude_fix
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    budget = TicketTurnBudget(configured_limit=8)
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        if resume_unavailable and options.get("resume"):
            yield ResultMessage(
                subtype="error_during_execution", duration_ms=1, duration_api_ms=1,
                is_error=True, num_turns=0, session_id="analysis",
                errors=["No conversation found with session ID: analysis"],
            )
            return
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=2, session_id="repair", result='{"semanticReviewStatus":"passed","semanticReview":"checked"}',
        )

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = run_claude_fix(FixRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(), str(tmp_path),
        max_turns=8, turn_budget=budget, analysis_session_id="analysis",
    ))
    assert result.ok and budget.used == 2
    assert calls[0]["resume"] == "analysis" and calls[0]["fork_session"] is True
    assert len(calls) == (2 if resume_unavailable else 1)
    if resume_unavailable:
        assert "resume" not in calls[1] and "fork_session" not in calls[1]
        assert calls[1]["max_turns"] == 7


def test_unknown_sdk_turn_count_charges_all_offered_turns():
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    budget = TicketTurnBudget()
    budget.charge(23, None)
    assert budget.offer(16) == 4


def test_salvage_allows_structured_output_but_no_retrieval(tmp_path):
    """salvage 轮必须放行 ``StructuredOutput``（schema 模式的唯一合法出口），
    同时继续拦掉检索类工具。

    早先无条件 deny 所有工具，导致每票 salvage 空转两轮才被 max_turns 掐掉。
    """
    from bugfix_platform.sdk.analyze_tools import AnalysisTools

    tools = AnalysisTools(str(tmp_path), full_read_paths=[])
    assert tools.before_tool(
        {"tool_name": "StructuredOutput", "tool_input": {}}, output_only=True
    ) == {}
    denied = tools.before_tool(
        {"tool_name": "Read", "tool_input": {"file_path": "a.py"}}, output_only=True
    )
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("limit,apply_fix,offered", [
    (None, False, 24), (None, True, 24),
    (48, False, 43), (48, True, 43),
    (6, False, 1), (6, True, 1),
])
def test_null_questions_is_a_complete_analysis_not_a_format_failure(tmp_path, monkeypatch, limit, apply_fix, offered):
    """模型把 ``questions`` 留成 null（合规）时不应触发格式补救或判 incomplete。"""
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    payload = {
        "outcome": "plan_only",
        "rootCause": {
            "summary": "known fact", "ruledOut": [], "openQuestions": [], "questions": None,
            "claims": [{"claimId": "C1", "statement": "s", "role": "fact",
                        "status": "supported", "evidenceRefs": []}],
        },
        "proposedFix": {"summary": "fix it"},
        "localization": {"candidates": []},
    }
    calls = []

    class ResultMessage:
        pass

    class Result(ResultMessage):
        session_id = "s"
        structured_output = payload
        result = ""
        is_error = False
        errors = []
        subtype = ""
        terminal_reason = ""
        num_turns = 5

    async def query(*, prompt, options):
        calls.append(options["max_turns"])
        yield Result()

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(),
        max_turns=limit or DEFAULT_ANALYZE_MAX_TURNS,
        apply_fix=apply_fix,
        turn_budget=TicketTurnBudget(configured_limit=limit),
    ))

    assert calls == [offered]
    assert result.payload["outcome"] != "other_blocked"
    assert "incomplete" not in (result.detail or "")


def test_json_schema_retries_do_not_drain_the_salvage_reserve():
    """``num_turns`` 含 ``--json-schema`` 的校验重试，不能按它全额扣预算。

    实测 ``--max-turns 18`` 的单轮返回 ``num_turns=31`` 且 ``subtype=success``；
    早先按 reported 扣，一次就把 24 轮预算打光，salvage/format-repair 发不出去。
    """
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    budget = TicketTurnBudget()
    offered = budget.offer(18)
    budget.charge(offered, 31)
    assert offered == 18
    assert budget.remaining > 0 and budget.can_start

    # 只有 CLI 多算的那个终止轮允许溢出，其余截断
    budget = TicketTurnBudget()
    budget.charge(18, 500)
    assert budget.remaining == TicketTurnBudget().remaining - 19


@pytest.mark.parametrize("failure", ["schema_retries", "schema_support", "mcp_startup"])
def test_analyze_recovers_from_schema_or_optional_startup_failure(tmp_path, monkeypatch, failure):
    from types import SimpleNamespace
    from bugfix_platform.sdk.project_mcp import ProjectMcp
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    (tmp_path / "route.ts").write_text("export const route = 404;\n", encoding="utf-8")
    payload = {
        "outcome": "plan_only",
        "rootCause": {"summary": "bad route", "claims": [], "questions": []},
        "proposedFix": {"summary": "correct route", "targetFiles": ["route.ts"]},
        "localization": {"candidates": [{"path": "route.ts", "snippet": "export const route = 404;"}]},
    }
    calls = []

    async def query(*, prompt, options):
        calls.append(options)
        if len(calls) == 1:
            assert options["output_format"]["type"] == "json_schema"
            if failure == "schema_support":
                raise ValueError("JSON schema is not supported")
            if failure == "mcp_startup":
                raise RuntimeError("Cannot load optional MCP configuration")
            yield SimpleNamespace(
                session_id="session", subtype="error_max_structured_output_retries",
                is_error=True, num_turns=35, result="", structured_output=None,
            )
            return
        if failure == "schema_retries":
            assert options["resume"] == "session"
            assert options["max_turns"] <= 3
            assert "Stop exploring" in prompt
        if failure == "mcp_startup":
            assert options["strict_mcp_config"] is True
        else:
            assert "output_format" not in options
        yield SimpleNamespace(
            session_id="session", subtype="success", is_error=False, num_turns=1,
            result=json.dumps(payload), structured_output=None,
        )

    _install_fake_sdk(monkeypatch, dict, query, SimpleNamespace)
    budget = TicketTurnBudget()
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(), turn_budget=budget,
        project_mcp=ProjectMcp(full_access=failure == "mcp_startup"),
    ))
    assert result.source == "sdk", result.detail
    assert len(calls) == 2 and budget.used <= DEFAULT_ANALYZE_MAX_TURNS
    if failure == "schema_retries":
        # Initial offer + one CLI terminal turn + one output-only recovery turn.
        assert budget.used == calls[0]["max_turns"] + 2 == 26
    assert result.payload["localization"]["candidates"][0]["path"] == "route.ts"


@pytest.mark.parametrize("limit", [24, 40, 48])
def test_first_pass_always_leaves_room_to_send_salvage(tmp_path, monkeypatch, limit):
    """首轮最坏扣完（CLI 多算一个终止轮）后，salvage 必须还发得出满 2 轮。

    实测（transport 20261204T094102Z-cca8，``agent3_max_turns=40``）：首轮拿 38、
    报 39、扣 39、remaining=1 → ``can_start`` False → 两张票的 salvage 一轮都没发，
    直接判 ``other_blocked``。旧算术只留 ``reserve=2``，扣掉 ``offer()`` 内部的
    ``-1`` 和终止轮的 ``+1`` 后正好归零 —— 预算给得越多越容易全丢。
    """
    from claude_agent_sdk import ResultMessage
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    budget = TicketTurnBudget(configured_limit=limit)
    calls = []

    async def query(*, prompt, options):
        calls.append(options["max_turns"])
        yield ResultMessage(
            subtype="error_max_turns" if len(calls) == 1 else "success",
            duration_ms=1, duration_api_ms=1, is_error=len(calls) == 1,
            num_turns=options["max_turns"] + 1 if len(calls) == 1 else 2,
            session_id="analysis",
            structured_output=None if len(calls) == 1 else _sdk_routed(),
        )

    _install_fake_sdk(monkeypatch, dict, query, ResultMessage)
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(),
        max_turns=limit, turn_budget=budget,
    ))
    # 首轮撞顶 + CLI 多算一个终止轮，正是本轮两张票的实际情况。
    assert len(calls) == 2, f"salvage was never sent (offered={calls})"
    assert calls[1] == 3, "salvage must get its full 3 turns"
    assert result.ok


def test_salvage_reserve_is_not_spent_by_the_cli_terminal_turn(tmp_path, monkeypatch):
    """逐轮核对预留：扣完 ``offered + 1`` 之后余额仍够 ``offer(SALVAGE_RESERVE_TURNS)``。"""
    from bugfix_platform.sdk.analyze import SALVAGE_RESERVE_TURNS
    from bugfix_platform.sdk.turn_budget import TicketTurnBudget

    for limit in (24, 40, 48):
        budget = TicketTurnBudget(configured_limit=limit)
        offered = budget.offer(min(limit, max(1, budget.remaining - SALVAGE_RESERVE_TURNS - 2)))
        budget.charge(offered, offered + 1)
        assert budget.can_start, f"limit={limit}: salvage blocked after first pass"
        assert budget.offer(SALVAGE_RESERVE_TURNS) == SALVAGE_RESERVE_TURNS, (
            f"limit={limit}: salvage got fewer than {SALVAGE_RESERVE_TURNS} turns"
        )


def test_imported_consistent_target_is_a_quote_not_proof_of_the_failing_step():
    from bugfix_contracts.defect_batch import SourceDocument
    from bugfix_platform.sdk.fix import _ticket_goal
    from tests.platform.test_analyze_prompt_upstream import _req, _ticket

    ticket = _ticket()
    ticket = ticket.model_copy(update={
        "observed": "追加后有权限的用户看不到封面",
        "expected": "封面是加密状态",
        "inputQuality": ticket.inputQuality.model_copy(update={
            "expectedOrigin": "explicit", "expectedRelevance": "consistent",
        }),
        "sourceDocument": SourceDocument(recordId="D1", description="封面", sha256="0" * 64),
    })
    for prompt in (_build_prompt(_req(ticket=ticket)), _ticket_goal(ticket)):
        assert ticket.observed in prompt and ticket.expected in prompt
        assert "even when marked consistent" in prompt
        assert "user-confirmed" in prompt
    assert "reverse the assumption" in _SYSTEM_PROMPT
