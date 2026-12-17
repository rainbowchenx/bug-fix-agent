from hashlib import sha256

from bugfix_platform.sdk.analyze_tools import AnalysisTools


def investigation(tmp_path):
    refs = {}
    for repo in ("web", "client"):
        path = tmp_path / repo / "page.ts"
        path.parent.mkdir()
        path.write_text("\n".join(f"{repo} {i}" for i in range(1, 120)), encoding="utf-8")
        refs[repo] = dict(evidenceId=repo, repoPath=repo, path="page.ts", startLine=1, endLine=1,
                          snippet=repo + " 1", contentDigest=sha256(path.read_bytes()).hexdigest())
    tools = AnalysisTools(str(tmp_path), full_read_paths=[], upstream_references=list(refs.values()))
    return tools, refs


def test_batch_reads_merge_overlap_and_keep_evidence_scoped(tmp_path):
    tools, refs = investigation(tmp_path)
    result = tools.read_batch(refs, [
        {"evidence_id": "web", "offset": 2, "limit": 4},
        {"evidence_id": "web", "offset": 4, "limit": 5},
        {"evidence_id": "client", "offset": 2, "limit": 2},
    ])
    assert len(result) == 2
    assert result[0]["text"].splitlines() == [f"web {i}" for i in range(2, 9)]
    assert result[1]["text"] == "client 2\nclient 3"
    assert tools.usage.batchReadCalls == 1 and tools.usage.readResultLines == 9
    assert len(tools.history("session").reads) == 2
    repeated, = tools.read_batch(refs, [{"evidence_id": "web", "offset": 2, "limit": 7}])
    assert "reuse" in repeated and tools.usage.batchReadRanges == 2
    request = {"tool_name": "Read", "tool_input": {"file_path": "web/page.ts", "offset": 2, "limit": 7}}
    assert tools.before_tool(request)["hookSpecificOutput"]["permissionDecision"] == "deny"
    (tmp_path / "web/page.ts").write_text("changed")
    assert not tools.before_tool(request)


def test_invalid_batch_items_do_not_drop_other_results(tmp_path):
    tools, refs = investigation(tmp_path)
    (tmp_path / "web/page.ts").write_text("changed")
    result = tools.read_batch(refs, [
        {"evidence_id": "web", "offset": 2},
        {"evidence_id": "missing", "offset": 1},
        {"evidence_id": "client", "offset": 1, "limit": 81},
        {"evidence_id": "client", "offset": 2, "limit": 1},
    ])
    assert sum("error" in entry for entry in result) == 3
    assert next(entry["text"] for entry in result if "text" in entry) == "client 2"
    assert len(tools.history("session").reads) == 1


def test_verified_file_text_search_does_not_unlock_other_scopes(tmp_path):
    tools, _ = investigation(tmp_path)
    tools._graph_connected = True
    def grep(path):
        return tools.before_tool({"tool_name": "Grep", "tool_input": {"pattern": "key", "path": path}})
    assert grep("web/page.ts") == {}
    assert "CodeGraph" in str(grep("client"))
    (tmp_path / "client/page.ts").write_text("changed")
    assert "CodeGraph" in str(grep("client/page.ts"))


def test_batch_tool_is_available_without_codegraph_and_reports_usage(tmp_path, monkeypatch):
    import claude_agent_sdk as sdk
    from bugfix_platform.sdk.analyze import AnalyzeRequest, run_claude_analyze
    from tests.platform.test_analyze_sdk import _sdk_ticket, _sdk_routed

    _, refs = investigation(tmp_path)
    registered = {}
    create = sdk.create_sdk_mcp_server

    def capture(name, tools):
        registered.update({tool.name: tool.handler for tool in tools})
        return create(name=name, tools=tools)

    async def query(*, prompt, options):
        assert "mcp__bugfix-evidence__ranges" in options.allowed_tools
        assert "bugfix-evidence" in options.mcp_servers
        assert "mcp__bugfix-evidence__ranges" in prompt
        result = await registered["ranges"]({"ranges": [{"evidence_id": "web", "offset": 3, "limit": 2}]})
        assert "web 3" in result["content"][0]["text"]
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                                num_turns=2, session_id="session", structured_output=_sdk_routed())

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sdk, "create_sdk_mcp_server", capture)
    monkeypatch.setattr(sdk, "query", query)
    result = run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(),
        investigation_packet={"verifiedReferences": list(refs.values())},
    ))
    assert result.ok, result.detail
    assert result.usage.batchReadCalls == result.usage.batchReadRanges == 1


def test_batch_limits_and_repository_boundary(tmp_path):
    tools, refs = investigation(tmp_path)
    entry = {"evidence_id": "web", "offset": 1}
    assert "error" in tools.read_batch(refs, [entry] * 5)[0]
    refs["web"]["path"] = "../client/page.ts"
    refs["web"]["contentDigest"] = refs["client"]["contentDigest"]
    assert "error" in tools.read_batch(refs, [entry])[0]
    assert not tools.read_paths


def test_batch_output_limit_does_not_mark_omitted_text_as_read(tmp_path):
    tools, refs = investigation(tmp_path)
    path = tmp_path / "client/page.ts"
    path.write_text("a" * 12001, encoding="utf-8")
    refs["client"]["contentDigest"] = sha256(path.read_bytes()).hexdigest()
    result = tools.read_batch(refs, [{"evidence_id": "client", "offset": 1}])
    assert "error" in result[0] and not tools.fresh_reads
    assert not tools.history("session").reads


def test_followup_ranges_need_fresh_observation_in_same_scope(tmp_path):
    from types import SimpleNamespace

    tools = AnalysisTools(str(tmp_path), full_read_paths=[])
    path = tmp_path / "new.ts"
    path.write_text("one\ntwo")
    request = [{"path": "new.ts", "offset": 2, "limit": 1}]
    assert "error" in tools.read_batch({}, request)[0]
    tools._observe_block(SimpleNamespace(name="Read", id="r", input={"file_path": "new.ts", "limit": 1}))
    tools._observe_block(SimpleNamespace(tool_use_id="r", content="one"))
    assert tools.read_batch({}, request)[0]["text"] == "two"
    assert "error" in tools.read_batch({}, [dict(request[0], path="../new.ts")])[0]
    path.write_text("one\nupdated")
    assert "error" in tools.read_batch({}, request)[0]
    tools._remember_graph(path.resolve(), [(1, ["one"])])
    assert tools.read_batch({}, request)[0]["text"] == "updated"
    tools.invalidate_search_scopes()
    assert "error" in tools.read_batch({}, request)[0]


def test_followup_rejects_skill_files_and_binary(tmp_path):
    tools = AnalysisTools(str(tmp_path), full_read_paths=[])
    tools.skill_dir = tmp_path / "skill"
    tools.skill_dir.mkdir()
    for rel, content in (("skill/rules.md", b"rules"), ("image.bin", b"abc\x00def")):
        path = tmp_path / rel
        path.write_bytes(content)
        tools._remember_file(path.resolve(), sha256(content).hexdigest())
        assert "error" in tools.read_batch({}, [{"path": rel, "offset": 1}])[0]
    assert not tools.fresh_reads


def test_native_read_window_respects_explicit_limits_large_lines_and_images(tmp_path):
    image = tmp_path / "ticket.png"
    image.write_bytes(b"x" * 70000)
    tools = AnalysisTools(str(tmp_path), full_read_paths=[str(image)])
    source = tmp_path / "page.ts"
    source.write_bytes(b"hello\n" * 510)

    def request(path, **opts):
        return tools.before_tool({"tool_name": "Read", "tool_input": {"file_path": str(path), **opts}}).get(
            "hookSpecificOutput", {}
        )

    assert request(source)["updatedInput"]["limit"] == 160
    assert request(source, limit=999)["updatedInput"]["limit"] == 300
    assert request(source, offset=10, limit=20) == {}
    assert request(image) == {}
    source.write_bytes(b"normal\n" + b"x" * 70000 + b"\nlast")
    assert request(source)["updatedInput"]["limit"] == 1
    assert request(source, offset=2)["permissionDecision"] == "deny"
    assert request(source, offset=3, limit=1) == {}
