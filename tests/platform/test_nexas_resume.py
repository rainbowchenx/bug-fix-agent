import json
import runpy
from pathlib import Path

import pytest
from claude_agent_sdk import ResultMessage

from bugfix_contracts import env
from tests.helpers import ensure_git_repo
from tests.platform.sdk_prompt import prompt_text
from tests.platform.test_agent3_sdk_report import _batch, _mini_repo
from tests.platform.test_batch_worktree import git, init_repo


@pytest.mark.parametrize("feedback_format,integrations", [
    ("json", None), ("md", False), ("named", True), ("xlsx", None),
])
def test_nexas_resumes_ticket_and_injects_separate_repair_skill(
    tmp_path, monkeypatch, feedback_format, integrations, offline_cartography,
):
    import claude_agent_sdk
    from bugfix_contracts.repair import VerificationRun

    monkeypatch.setattr(env, "load_env_file", lambda: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.attempt.platform_checks",
        lambda *_a, **_k: [VerificationRun(command=["syntax"], result="passed", coverage="syntax", exitCode=0)],
    )
    work = _mini_repo(tmp_path)
    source = work / "src" / "preview-player.ts"
    original = "function preview() { return; }\n"
    source.write_text(original, encoding="utf-8")
    init_repo(work, "src/preview-player.ts", original)
    git(work, "branch", "release/B")
    project_skill = work / ".claude" / "skills" / "preview" / "SKILL.md"
    project_skill.parent.mkdir(parents=True)
    project_skill.write_text("---\nname: preview\ndescription: Diagnose preview problems\n---\nProject preview convention.", encoding="utf-8")
    repair_skill = tmp_path / "user-skill" / "SKILL.md"
    repair_skill.parent.mkdir()
    repair_skill.write_text("---\nname: preview\nprofiles: unrelated\n---\nUser requires a retry guard.", encoding="utf-8")
    (work / ".mcp.json").write_text(json.dumps({
        "mcpServers": {"docs": {"type": "http", "url": "http://localhost:1/mcp"}},
    }), encoding="utf-8")
    base_sha = git(work, "rev-parse", "HEAD")
    batch = tmp_path / "batch.json"
    batch.write_text(_batch(work).model_dump_json(), encoding="utf-8")
    output = tmp_path / "round-1"
    if feedback_format == "xlsx":
        output = work / ".bugfix-runs" / "round-1"
    phases = []
    skill_roots = []
    resumed = False

    async def query(*, prompt, options):
        system = prompt_text(options.system_prompt)
        if Path(options.cwd) != work:
            assert str(work) not in options.add_dirs
            staging, = [Path(d) for d in options.add_dirs if (Path(d) / ".claude/skills/preview/SKILL.md").exists()]
            skill_roots.append(staging)
            assert "Project preview convention." in (staging / ".claude/skills/preview/SKILL.md").read_text()
            assert "Project preview convention." not in system
            assert "docs" in options.mcp_servers
        if "Agent-3 fix editor" in system:
            phases.append("fix")
            assert resumed
            isolated = Path(options.cwd)
            assert isolated != work
            (isolated / source.relative_to(work)).write_text(
                "function preview() { guard(); return; }\n", encoding="utf-8",
            )
            payload = {
                "commitMessage": "fix: restore preview retry (D1)",
                "targetQuote": "smooth",
                "changedLine": "function preview() { guard(); return; }",
                "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
                "semanticReview": "guard restores preview retry without changing the success path",
            }
        else:
            phases.append("analyze")
            if resumed:
                assert "Only fails after switching devices" in prompt
                if feedback_format == "xlsx":
                    screenshots = json.loads(prompt.split("\nscreenshots: ", 1)[1].splitlines()[0])
                    assert len(screenshots) == 2
                    assert all(Path(ref).is_file() for ref in screenshots)
                assert "Only investigate evidence affected by the new feedback" in prompt
                assert "preview loses state on device switch" in prompt
            payload = {
                "outcome": "plan_only",
                "rootCause": {"summary": "preview loses state on device switch", "questions": [], "claims": []},
                "proposedFix": {"summary": "Guard preview retry", "targetFiles": ["src/preview-player.ts"]},
                "localization": {"candidates": [{
                    "path": "src/preview-player.ts", "symbol": "preview", "source": "grep", "snippet": original.strip(),
                }]},
            }
        if resumed:
            assert "Project preview convention." not in system
            assert any((Path(p["path"]) / ".claude-plugin/plugin.json").is_file() for p in options.plugins)
            assert "## Required user repair Skill" in system
            if feedback_format == "named":
                assert "'work:preview'" in system
            else:
                assert "SKILL.md" in system
                assert str(repair_skill.parent) in options.add_dirs
            assert "User requires a retry guard." not in system
            assert "Skill" in options.allowed_tools
            # 分析与修复阶段都开放 shell（Windows 上工具名是 PowerShell）
            assert {"Bash", "PowerShell"} <= set(options.allowed_tools)
            assert not ({"Bash", "PowerShell", "Shell"} & set(options.disallowed_tools))
            assert options.strict_mcp_config is False
            assert {"docs"} <= set(options.mcp_servers)
            assert options.setting_sources == ["user", "project", "local"]
        else:
            assert options.strict_mcp_config is (integrations is False)
            assert ("docs" in options.mcp_servers) is (integrations is not False)
            assert "User requires a retry guard." not in system
        if resumed:
            from types import SimpleNamespace
            yield SimpleNamespace(content=[{"id": "preview-call", "name": "Skill", "input": {"skill": "preview"}}])
            yield SimpleNamespace(content=[{"tool_use_id": "preview-call", "is_error": False}])
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=1, session_id="session", result=json.dumps(payload), structured_output=payload,
            usage={"input_tokens": 12, "output_tokens": 4},
        )

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    graph_path = Path(__file__).resolve().parents[2] / "packaging" / "platform" / "graph.py"
    graph = runpy.run_path(str(graph_path))["graph"]

    def invoke(params):
        config = tmp_path / "params.json"
        config.write_text(json.dumps(params), encoding="utf-8")
        return graph.invoke({"input": str(config)})

    first = invoke({
        **({"fix_branch": "release/B"} if feedback_format == "xlsx" else {}),
        **({"project_integrations": integrations} if integrations is not None else {}),
        "work_dir": str(work), "defect_batch": "batch.json", "artifact_dir": str(output),
        "cartography_profile": "electron_node",
        "apply_fix": False,
    })
    assert first["ok"], first["result"]
    latest = output / "defects" / "D1" / "latest.json"
    parent = json.loads(latest.read_text(encoding="utf-8"))["attemptId"]
    feedback = tmp_path / ("feedback.md" if feedback_format == "md" else "feedback.json")
    if feedback_format == "xlsx":
        from tests.platform.test_workbook_resume import _fill
        feedback = tmp_path / "feedback.xlsx"
        feedback.write_bytes(next(output.glob("*-r1.xlsx")).read_bytes())
        _fill(feedback, {"D1": "Only fails after switching devices"})
        from openpyxl import load_workbook
        from tests.platform.test_feedback_images import PNG, Screenshot
        book = load_workbook(feedback)
        for data in (PNG, PNG + b"extra"):
            book.active.add_image(Screenshot(data), "I2")
        book.save(feedback)
    elif feedback_format != "md":
        feedback.write_text(json.dumps({
            "defectId": "D1", "feedbackId": "f1", "kind": "supplement_fact",
            "observed": "Only fails after switching devices", "attemptId": parent,
        }), encoding="utf-8")
    else:
        from bugfix_platform.agents.analyst.analysis_store import create_feedback_form
        form = create_feedback_form(output, "D1").read_text(encoding="utf-8")
        feedback.write_text(form.replace(
            "<!-- ANSWER:observed -->\n",
            "<!-- ANSWER:observed -->\nOnly fails after switching devices\n",
        ), encoding="utf-8")
    params = {
        "action": "resume", "artifact_dir": "round-1", "defect_id": "D1",
        "feedback_file": feedback.name, "repair_skill": "work:preview" if feedback_format == "named" else "user-skill",
        "apply_fix": True,
    }
    if feedback_format == "xlsx":
        params.pop("artifact_dir")
        params.pop("defect_id")
        params["work_dir"] = str(work)
    invalid = invoke({**params, "repair_skill": "missing/SKILL.md"})
    assert not invalid["ok"] and "repair_skill" in invalid["result"]
    assert not latest.with_name("feedback-latest.json").exists()

    resumed = True
    second = invoke(params)
    assert second["ok"], second["result"]
    assert phases == ["analyze", "analyze", "fix"]
    assert len(skill_roots) == (3 if feedback_format == "xlsx" else 1)
    assert all(not root.exists() for root in skill_roots)
    if feedback_format == "xlsx":
        assert "本轮处理 1 票" in second["summary"]
        assert "没有新增" in invoke(params)["result"]
        assert phases == ["analyze", "analyze", "fix"]
    else:
        assert "续跑票号：D1" in second["result"]
    assert source.read_text(encoding="utf-8") == original
    report = json.loads((output / "analysis-report.json").read_text(encoding="utf-8"))
    assert report["tickets"][0]["outcome"] == "patch_ready"
    assert report["tickets"][0]["baselineShas"] == {".": base_sha}
    batch_head = git(Path(report["batchWorktree"]), "rev-parse", "HEAD")
    assert not (Path(report["batchWorktree"]) / ".mcp.json").exists()
    assert not (Path(report["batchWorktree"]) / ".claude/skills/preview").exists()
    assert report["tickets"][0]["repairShas"] == {".": batch_head}
    assert git(work, "rev-parse", "HEAD") == base_sha
    usage = report["tickets"][0]["analysisUsage"]
    assert (usage["turns"], usage["inputTokens"], usage["readCalls"]) == (1, 12, 0)
    repair_usage = report["tickets"][0]["repairUsage"]
    assert (repair_usage["turns"], repair_usage["inputTokens"], repair_usage["outputTokens"]) == (1, 12, 4)
    markdown = (output / "analysis-report.md").read_text(encoding="utf-8")
    assert "analysisUsage:" not in markdown and "缺陷处理清单" in markdown
    assert usage["turns"] == 1
    assert any(item.get("source") == "user_repair" for item in report["skillDiscovery"])
    assert [(event["name"], event["phase"], event["status"]) for event in report["skillUsage"]] == [
        ("preview", "analysis", "succeeded"), ("preview", "repair", "succeeded"),
    ]
    attempt_id = json.loads(latest.read_text(encoding="utf-8"))["attemptId"]
    attempt = json.loads((latest.parent / "attempts" / attempt_id / "attempt.json").read_text(encoding="utf-8"))
    assert attempt["parentAttemptId"] == parent
    if feedback_format == "xlsx":
        feedback.write_bytes(next(output.glob("*-r2.xlsx")).read_bytes())
        _fill(feedback, {"D1": "Still reproducible after commit"})
        third = invoke({**params, "apply_fix": False})
        assert third["ok"], third["result"]
        assert phases == ["analyze", "analyze", "fix", "analyze"]
        assert next(output.glob("*-r3.xlsx")).is_file()
        assert git(Path(report["batchWorktree"]), "rev-parse", "HEAD") == batch_head


@pytest.mark.parametrize("change", ["none", "unrelated", "relevant", "new_session", "third_round"])
def test_nexas_resume_reuses_tool_results_on_unchanged_source(tmp_path, monkeypatch, change, offline_cartography):
    from types import SimpleNamespace

    import claude_agent_sdk
    from bugfix_platform.agents.analyst.attempt_store import load_attempt

    monkeypatch.setattr(env, "load_env_file", lambda: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = ensure_git_repo(_mini_repo(tmp_path))
    batch = tmp_path / "batch.json"
    batch.write_text(_batch(work).model_dump_json(), encoding="utf-8")
    output = tmp_path / "round-1"
    source = work / "src" / "preview-player.ts"
    actions = [
        ("Read", {"file_path": str(source), "offset": 1, "limit": 20}, change != "relevant"),
        ("Grep", {"path": str(source.parent), "pattern": "preview"}, change != "relevant"),
    ]
    rounds = 0

    async def query(*, prompt, options):
        nonlocal rounds
        rounds += 1
        session = "session-1"
        resumed = options.resume is not None
        if resumed and change in {"new_session", "third_round"}:
            session = "session-2"
        if change == "third_round" and rounds == 3:
            assert options.resume == session
        yield SimpleNamespace(subtype="init", data={"session_id": session, "mcp_servers": []})
        hook = options.hooks["PreToolUse"][-1].hooks[0]
        current_actions = [] if change == "third_round" and rounds == 2 else actions
        for tool, params, should_dedupe in current_actions:
            tool_id = tool.lower()
            decision = await hook({"tool_name": tool, "tool_input": params}, tool_id, None)
            blocked = decision.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"
            assert blocked == (resumed and should_dedupe)
            if blocked and change in {"new_session", "third_round"}:
                assert "source result" in decision["hookSpecificOutput"]["permissionDecisionReason"]
            if not blocked:
                yield SimpleNamespace(content=[SimpleNamespace(tool_use_id=tool_id, is_error=False, content="source result")])
        data = {
            "outcome": "needs_ticket_info",
            "rootCause": {"summary": "Missing detail", "claims": [], "questions": []},
            "localization": {"candidates": []},
            "blockers": {"kind": "needs_ticket_info", "detail": "Which device?"},
        }
        yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                            num_turns=1, session_id=session, structured_output=data)

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    graph = runpy.run_path(str(Path(__file__).resolve().parents[2] / "packaging/platform/graph.py"))["graph"]

    def invoke(params):
        result = graph.invoke({"input": json.dumps(params)})
        assert result["ok"], result["result"]
        return json.loads((output / "analysis-report.json").read_text(encoding="utf-8"))["tickets"][0]

    first = invoke({"work_dir": str(work), "defect_batch": str(batch), "artifact_dir": str(output)})
    attempt = load_attempt(output / "defects" / "D1" / "attempts" / first["attemptId"] / "attempt.json")
    assert attempt.analysisToolHistory.reads[0].path == "src/preview-player.ts"
    assert attempt.analysisToolHistory.queries[0].scope == "src"
    if change == "relevant":
        source.write_text("export const preview = 2;", encoding="utf-8")
    elif change == "unrelated":
        (work / "other.ts").write_text("export const other = 1;", encoding="utf-8")
    params = {"action": "resume", "artifact_dir": str(output), "defect_id": "D1"}
    resumed = invoke(params)
    if change == "third_round":
        attempt = load_attempt(output / "defects" / "D1" / "attempts" / resumed["attemptId"] / "attempt.json")
        assert attempt.analysisToolHistory.sessionId == "session-2"
        assert attempt.analysisToolHistory.reads[0].sessionId == "session-1"
        assert attempt.analysisToolHistory.queries[0].sessionId == "session-1"
        resumed = invoke(params)
    stats = resumed["analysisUsage"]
    assert (stats["readRequests"], stats["grepGlobRequests"]) == (1, 1)
    assert (stats["readBlocked"], stats["grepGlobBlocked"]) == tuple(int(blocked) for _, _, blocked in actions)
    assert (stats["readCalls"], stats["grepGlobCalls"]) == tuple(int(not blocked) for _, _, blocked in actions)


def test_nexas_cites_deep_agent2_evidence_and_only_searches_changed_scope(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import claude_agent_sdk
    from bugfix_contracts.repair import VerificationRun
    from bugfix_platform.agents.analyst.attempt_store import load_attempt

    monkeypatch.setattr(env, "load_env_file", lambda: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.attempt.platform_checks",
        lambda *_a, **_k: [VerificationRun(command=["syntax"], result="passed", coverage="syntax", exitCode=0)],
    )
    work = _mini_repo(tmp_path)
    paths = [f"src/stage-{i}.ts" for i in range(1, 6)]
    lines = [f"export const previewStage{i} = {i};" for i in range(1, 6)]
    for path, line in zip(paths, lines):
        (work / path).write_text(line + "\n", encoding="utf-8")
    init_repo(work, paths[0], lines[0] + "\n")
    batch = tmp_path / "batch.json"
    batch.write_text(_batch(work).model_dump_json(), encoding="utf-8")
    output = tmp_path / "run"
    phases = []
    calls = []
    ids = []
    grep = [{"path": path, "pattern": "previewStage"} for path in (paths[3], paths[4])]

    def event(**block):
        return SimpleNamespace(content=[SimpleNamespace(**block)])

    async def query(*, prompt, options):
        if "This request has zero tickets" in prompt:
            phases.append("agent2-map")
            payload = {"architecture": {"summary": "Shared preview map", "entryPoints": [paths[0]]}}
        elif "Agent-2 Code Cartographer" in prompt_text(options.system_prompt):
            phases.append("agent2")
            assert "reliable starting point" in prompt_text(options.system_prompt)
            assert "Shared preview map" in prompt
            for index, params in enumerate(grep):
                tool_id = f"investigation-{index}"
                yield event(name="Grep", id=tool_id, input=params)
                yield event(tool_use_id=tool_id, is_error=False, content=lines[index + 3])
            payload = {"defectCodeMatches": [{
                "defectId": "D1", "confidence": "high",
                "searchedScopes": ["src"],
                "facts": [{"claim": f"execution step {index}", "reference": {
                    "repoId": ".", "path": path, "snippet": line,
                }} for index, (path, line) in enumerate(zip(paths, lines))],
            }]}
        elif "Agent-3 fix editor" in prompt_text(options.system_prompt):
            phases.append("fix")
            assert ids[0] in prompt and lines[3] in prompt
            (Path(options.cwd) / paths[3]).write_text(lines[3].replace("= 4", "= 400") + "\n", encoding="utf-8")
            payload = {
                "commitMessage": "fix: restore preview transition",
                "targetQuote": "smooth",
                "changedLine": lines[3].replace("= 4", "= 400"),
                "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
                "semanticReview": "previewStage4 now reflects the intended transition",
            }
        else:
            resumed = "previousAttempt:" in prompt
            phases.append("resume" if resumed else "first")
            packet = json.loads(next(line.split(": ", 1)[1] for line in prompt.splitlines()
                                     if line.startswith("upstreamInvestigation: ")))
            available = {item["path"]: item["evidenceId"] for item in packet["verifiedReferences"]}
            assert packet["searchedScopes"] == ["src"]
            if resumed:
                assert "Only fails after switching inputs" in prompt
                assert len(available) == 4 and paths[4] not in available
                assert ids == [available[paths[3]]]
            else:
                assert len(available) == 5
                ids.append(available[paths[3]])
            yield SimpleNamespace(subtype="init", data={"session_id": phases[-1]})
            hook = options.hooks["PreToolUse"][-1].hooks[0]
            read = await hook({"tool_name": "Read", "tool_input": {
                "file_path": paths[3], "offset": 1, "limit": 1,
            }}, "attempt-read", None)
            assert ids[0] in read["hookSpecificOutput"]["permissionDecisionReason"]
            for index, params in enumerate(grep):
                tool_id = f"search-{index}"
                decision = await hook({"tool_name": "Grep", "tool_input": {
                    **params, "path": str(Path(options.cwd) / params["path"]),
                }}, tool_id, None)
                if index == 1 and resumed:
                    assert decision == {}
                    calls.append(params["path"])
                    yield event(tool_use_id=tool_id, is_error=False, content="previewStage5 = 50")
                else:
                    assert "Reused Agent2 search result" in decision["hookSpecificOutput"]["permissionDecisionReason"]
            payload = {
                "outcome": "plan_only",
                "rootCause": {"summary": "preview uses an outdated stage", "questions": [], "claims": [{
                    "claimId": "c1", "statement": "preview uses stage four", "role": "conclusion",
                    "status": "supported", "evidenceRefs": ids,
                }]},
                "proposedFix": {"summary": "Update the transition guard", "targetFiles": [paths[3]]},
                "localization": {"candidates": []},
            }
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=2, session_id=phases[-1], result=json.dumps(payload), structured_output=payload,
            usage={"input_tokens": 31, "output_tokens": 11},
        )

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    graph = runpy.run_path(str(Path(__file__).resolve().parents[2] / "packaging/platform/graph.py"))["graph"]

    def invoke(params):
        result = graph.invoke({"input": json.dumps(params)})
        assert result["ok"], result["result"]
        report = json.loads((output / "analysis-report.json").read_text(encoding="utf-8"))["tickets"][0]
        attempt = load_attempt(output / "defects" / "D1" / "attempts" / report["attemptId"] / "attempt.json")
        assert report["rootCause"]["claims"][0]["status"] == "supported"
        assert report["rootCause"]["claims"][0]["evidenceRefs"] == ids
        assert report["localization"]["candidates"][0]["snippet"] == lines[3]
        assert any(ev.evidenceId == ids[0] and ev.validity == "valid" for ev in attempt.evidence)
        return report

    first = invoke({"work_dir": str(work), "defect_batch": str(batch), "artifact_dir": str(output),
                    "cartography_profile": "electron_node"})
    first_usage = first["analysisUsage"]
    assert (first_usage["reusedReferences"], first_usage["upstreamReferencesUsed"]) == (5, 1)
    assert (first_usage["upstreamReadsBlocked"], first_usage["upstreamSearchesReused"]) == (1, 2)
    assert (first_usage["readCalls"], first_usage["grepGlobCalls"]) == (0, 0)
    assert (first_usage["turns"], first_usage["inputTokens"], first_usage["outputTokens"]) == (2, 31, 11)
    knowledge = json.loads((output / "code-knowledge.json").read_text(encoding="utf-8"))
    assert ids[0] == knowledge["defectCodeMatches"][0]["facts"][3]["evidenceId"]

    (work / paths[4]).write_text("export const previewStage5 = 50;\n", encoding="utf-8")
    git(work, "add", paths[4])
    git(work, "commit", "-m", "Update the fifth stage")
    second = invoke({"action": "resume", "artifact_dir": str(output), "defect_id": "D1", "apply_fix": True,
                     "feedback": {"kind": "supplement_fact", "observed": "Only fails after switching inputs"}})
    assert phases == ["agent2-map", "agent2", "first", "resume", "fix"]
    assert second["outcome"] == "patch_ready" and second["repairShas"]
    assert (work / paths[3]).read_text(encoding="utf-8").strip() == lines[3]
    assert calls == [paths[4]]
    second_usage = second["analysisUsage"]
    assert (second_usage["reusedReferences"], second_usage["upstreamReferencesUsed"]) == (4, 1)
    assert (second_usage["duplicateReadsBlocked"], second_usage["duplicateSearchesBlocked"]) == (1, 1)
    assert (second_usage["readCalls"], second_usage["grepGlobCalls"]) == (0, 1)
