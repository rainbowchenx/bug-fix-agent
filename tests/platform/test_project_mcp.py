import json
import sys
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest

from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_platform.agents.analyst import run_analyst
from bugfix_platform.sdk.analyze import run_claude_analyze
from bugfix_platform.sdk.codegraph import CodeGraphStatus
from bugfix_platform.sdk.fix import FixRequest, run_claude_fix
from bugfix_platform.sdk.project_mcp import installed_plugins, load_project_mcp
from bugfix_platform.sdk.skills import package_skills_root
from bugfix_platform.workflow.run import run_three_agent_workflow
from tests.platform.sdk_prompt import prompt_text
from tests.platform.test_repair_entry import _batch, _knowledge


TOOL = "mcp__business_docs__search"
CODEGRAPH = "mcp__codegraph__codegraph_explore"


def write_mcp(root: Path, servers: dict) -> None:
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def test_local_integrations_respect_checkout_and_git_boundaries(tmp_path, monkeypatch):
    from tests.platform.test_batch_worktree import git, init_repo

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
    source, target = tmp_path / "src", tmp_path / "wt"
    repo = source / "web"
    init_repo(repo, "src/main.js", "main")

    def skill(root, name, text):
        path = root / ".claude" / "skills" / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
        return path.parent

    skill(repo, "target", "---\nname: same\n---\nB")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "B")
    target.mkdir()
    git(repo, "worktree", "add", "--detach", str(target / "web"), "HEAD")
    skill(repo, "only-A", "tracked on A")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "A")
    skill(repo, "other", "---\nname: same\n---\nlocal")
    folder = skill(repo, "extra", "native only")
    (folder / "helper.py").write_text("pass")
    (repo / ".gitignore").write_text(".claude/\n.mcp.json\n")
    write_mcp(repo, {"docs": {"command": "node", "args": ["main.js"]}})
    write_mcp(source, {"global": {"command": "local"}})
    write_mcp(target, {"checkout": {"command": "target"}})
    repos = [RepoRoot(path="web")]
    project = load_project_mcp(target, repos, full_access=True, source_dir=source)
    options = project.sdk_options(str(target))
    assert set(options["mcp_servers"]) == {"docs", "checkout"}
    assert options["mcp_servers"]["docs"]["args"][-3:] == [str(target / "web"), "node", "main.js"]
    assert [s.name for s in project.inherited_skills(target)] == ["extra"]
    opts = SimpleNamespace(cwd=target, allowed_tools=["Skill"], add_dirs=options["add_dirs"])
    with pytest.raises(RuntimeError, match="interrupted"), project.session_skills(opts):
        staging = Path(opts.add_dirs[-1])
        assert {p.name for p in (staging / ".claude/skills").iterdir()} == {"extra"}
        assert (staging / ".claude/skills/extra/helper.py").read_text() == "pass"
        raise RuntimeError("interrupted")
    assert not staging.exists()
    assert opts.add_dirs == [str(target / "web")]
    assert git(target / "web", "status", "--porcelain") == ""
    disabled = load_project_mcp(target, repos, source_dir=source)
    assert not disabled.servers and not disabled.inherited_skills(target)
    git(repo, "add", "-f", ".mcp.json")
    git(repo, "commit", "-m", "tracked MCP on A")
    assert "docs" not in load_project_mcp(target, repos, full_access=True, source_dir=source).servers


def test_plugins_follow_enabled_plugins_setting(tmp_path, monkeypatch):
    """只有 enabledPlugins 显式 true 的插件才加载；false 和未列出的都不加载。"""
    config = tmp_path / "claude"
    registry = config / "plugins" / "installed_plugins.json"
    registry.parent.mkdir(parents=True)
    on, off, unlisted, project_only = [tmp_path / name for name in ("on", "off", "unlisted", "project-only")]
    for plugin in (on, off, unlisted, project_only):
        plugin.mkdir()
    registry.write_text(json.dumps({
        "version": 2,
        "plugins": {
            "on@market": [{"scope": "user", "installPath": str(on)}],
            "off@market": [{"scope": "user", "installPath": str(off)}],
            "unlisted@market": [{"scope": "user", "installPath": str(unlisted)}],
            "project-only@market": [{"scope": "user", "installPath": str(project_only)}],
        },
    }), encoding="utf-8")
    settings = config / "settings.json"
    settings.write_text(json.dumps({
        "enabledPlugins": {"on@market": True, "off@market": False, "project-only@market": False},
    }), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    work = tmp_path / "work"
    work.mkdir()

    assert installed_plugins([work]) == (on.resolve(),)

    # 项目级 settings 可以启用用户级禁用的插件；local 覆盖 project。
    (work / ".claude").mkdir()
    (work / ".claude" / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"project-only@market": True}}), encoding="utf-8")
    assert installed_plugins([work]) == tuple(sorted({on.resolve(), project_only.resolve()}, key=str))

    (work / ".claude" / "settings.local.json").write_text(
        json.dumps({"enabledPlugins": {"project-only@market": False}}), encoding="utf-8")
    assert installed_plugins([work]) == (on.resolve(),)

    # 完全没有 enabledPlugins 时不加载任何插件（与 Claude Code 一致：必须显式启用）。
    settings.write_text("{}", encoding="utf-8")
    (work / ".claude" / "settings.json").unlink()
    (work / ".claude" / "settings.local.json").unlink()
    assert installed_plugins([work]) == ()

    # 非布尔值按未启用处理，不抛异常。
    settings.write_text(json.dumps({"enabledPlugins": {"on@market": "yes"}}), encoding="utf-8")
    assert installed_plugins([work]) == ()


def test_unreadable_settings_warn_and_disable_plugins(tmp_path, monkeypatch):
    config = tmp_path / "claude"
    registry = config / "plugins" / "installed_plugins.json"
    registry.parent.mkdir(parents=True)
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    registry.write_text(json.dumps({
        "version": 2, "plugins": {"on@market": [{"scope": "user", "installPath": str(plugin)}]},
    }), encoding="utf-8")
    (config / "settings.json").write_text("not json", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    work = tmp_path / "work"
    work.mkdir()
    with pytest.warns(RuntimeWarning, match="Cannot read Claude Code settings"):
        assert installed_plugins([work]) == ()


def test_full_integrations_load_all_repo_servers_and_installed_plugins(tmp_path, monkeypatch):
    work = tmp_path / "work"
    nested = work / "nested"
    nested.mkdir(parents=True)
    write_mcp(work, {"docs": {"type": "http", "url": "https://example.invalid/mcp"}})
    write_mcp(nested, {"docs": {"command": "node", "args": ["server.js"]}, "extra": {"command": "extra"}})
    config = tmp_path / "claude"
    registry = config / "plugins" / "installed_plugins.json"
    registry.parent.mkdir(parents=True)
    user_plugin, project_plugin, other_plugin = [tmp_path / name for name in ("user", "project", "other")]
    for plugin in (user_plugin, project_plugin, other_plugin):
        plugin.mkdir()
    registry.write_text(json.dumps({
        "version": 2,
        "plugins": {
            "preview@company": [
                {"scope": "user", "installPath": str(user_plugin)},
                {"scope": "project", "projectPath": str(nested), "installPath": str(project_plugin)},
            ],
            "other@company": [
                {"scope": "local", "projectPath": str(tmp_path), "installPath": str(other_plugin)},
            ],
        },
    }), encoding="utf-8")
    # Claude Code 只激活 enabledPlugins 里显式 true 的插件；平台必须遵守。
    (config / "settings.json").write_text(json.dumps({
        "enabledPlugins": {"preview@company": True, "other@company": True},
    }), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    project = load_project_mcp(work, [RepoRoot(path="nested")], full_access=True)
    isolated = tmp_path / "isolated"
    (isolated / "nested").mkdir(parents=True)
    options = project.sdk_options(str(isolated))
    assert options["strict_mcp_config"] is False
    assert options["setting_sources"] == ["user", "project", "local"]
    assert options["plugins"] == [{"type": "local", "path": str(project_plugin)},
                                  {"type": "local", "path": str(package_skills_root())}]
    assert options["add_dirs"] == [str(isolated / "nested")]
    assert {"docs", "extra"} < set(options["mcp_servers"])
    alias, = set(options["mcp_servers"]) - {"docs", "extra"}
    assert alias.startswith("docs-")
    assert options["mcp_servers"][alias]["args"][-3:] == [str(isolated / "nested"), "node", "server.js"]
    assert f"mcp__{alias}__*" in project.allowed_tools()
    approve = options["can_use_tool"]
    assert anyio.run(approve, "mcp__a-native-plugin__new-tool", {}, None).behavior == "allow"
    assert anyio.run(approve, "Skill", {}, None).behavior == "allow"
    # shell 工具放行（命令级黑名单由 Agent-3 的 PreToolUse hook 把关）
    assert anyio.run(approve, "Bash", {}, None).behavior == "allow"
    assert anyio.run(approve, "PowerShell", {}, None).behavior == "allow"
    assert anyio.run(approve, "Edit", {}, None).behavior == "deny"
    unmounted = project.sdk_options(str(tmp_path / "no-submodule"))
    assert unmounted["add_dirs"] == []
    assert set(unmounted["mcp_servers"]) == {"docs"}


def test_agent2_sdk_receives_full_integrations(tmp_path, monkeypatch):
    from claude_agent_sdk import ResultMessage

    import claude_agent_sdk
    from bugfix_platform.sdk.cartography import query_cartography
    from tests.platform.test_investigation_batches import request

    from tests.platform.test_batch_worktree import git, init_repo

    source, work = tmp_path / "repo", tmp_path / "checkout"
    init_repo(source, "src/index.js", "code")
    git(source, "worktree", "add", "--detach", str(work), "HEAD")
    write_mcp(source, {"docs": {"type": "http", "url": "https://example.invalid/mcp"}})
    local = source / ".claude/skills/native/SKILL.md"
    local.parent.mkdir(parents=True)
    local.write_text("Native skill")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty"))
    project = load_project_mcp(work, [], full_access=True, source_dir=source)
    seen = []

    async def query(*, prompt, options):
        assert str(source) not in options.add_dirs
        assert "Skill" in options.allowed_tools
        assert "Available package skills" not in prompt_text(options.system_prompt)
        assert {"type": "local", "path": str(package_skills_root())} in options.plugins
        assert (Path(options.add_dirs[-1]) / ".claude/skills/native/SKILL.md").read_text() == "Native skill"
        seen.append(options)
        yield SimpleNamespace(content=[dict(name="Skill", input={"skill": "native"}, id="native-1")])
        yield SimpleNamespace(content=[dict(tool_use_id="native-1", is_error=False)])
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1,
            is_error=False, num_turns=1, session_id="s",
            structured_output={"defectCodeMatches": [{"defectId": "0"}]},
        )

    monkeypatch.setattr(claude_agent_sdk, "query", query)
    req = request(work, 1)
    req.project_mcp = project
    result = query_cartography(req)
    assert result.parsed is not None
    assert project.skill_events[0]["name"] == "native"
    assert project.skill_events[0]["status"] == "succeeded"
    assert seen[0].strict_mcp_config is False
    assert "mcp__docs__*" in seen[0].allowed_tools and "Bash" in seen[0].disallowed_tools
    assert seen[0].permission_mode == "default"


@pytest.mark.parametrize("enable_graph", [False, True])
@pytest.mark.parametrize("hook_on_failure", [False, True])
def test_agent3_keeps_approved_business_mcp_and_skills(tmp_path, monkeypatch, enable_graph, hook_on_failure):
    from bugfix_platform.agents.analyst import run as analyst_run
    from bugfix_platform.sdk import claude_cli

    monkeypatch.setattr(claude_cli, "hook_on_failure_supported", lambda: hook_on_failure)
    work = tmp_path / "project"
    skill = work / ".claude" / "skills" / "business-rule" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: business-rule\ndescription: use approved tools\nprofiles: [analyze]\n---\nBusiness rule.\n",
        encoding="utf-8",
    )
    write_mcp(work, {
        "business_docs": {"type": "http", "url": "http://localhost:12345/mcp"},
        "other": {"command": "unused"},
        "codegraph": {"command": "repository-version"},
    })
    status = CodeGraphStatus(ready=enable_graph, bin="bundled-codegraph")
    monkeypatch.setattr(analyst_run, "ensure_codegraph", lambda *_: status)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    seen = []

    async def query(*, prompt, options):
        seen.append(options)
        yield result

    result = SimpleNamespace(
        is_error=False, result="", structured_output={
            "outcome": "plan_only",
            "rootCause": {"summary": "inspected", "claims": [], "questions": []},
            "proposedFix": {"summary": "review", "steps": [], "targetFiles": []},
            "localization": {"candidates": []},
        },
    )
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", SimpleNamespace(
        ClaudeAgentOptions=dict, HookMatcher=SimpleNamespace, ResultMessage=SimpleNamespace, query=query,
    ))
    report = run_analyst(
        work_dir=work, defect_batch=_batch(), code_knowledge=_knowledge(work),
        analyze_fn=run_claude_analyze, agent3_mcp_tools=[TOOL], apply_fix=False,
    )
    assert report.tickets[0].analysisStatus == "completed"
    assert "business-rule" in report.boundSkills
    assert len(seen) == 1
    options = seen[0]
    assert options["strict_mcp_config"] is True
    assert "business-rule" in prompt_text(options["system_prompt"])
    assert set(options["mcp_servers"]) == ({"business_docs", "codegraph"} if enable_graph else {"business_docs"})
    assert TOOL in options["allowed_tools"]
    assert (CODEGRAPH in options["allowed_tools"]) == enable_graph
    hook = options["hooks"]["PreToolUse"][0]
    assert getattr(hook, "on_failure", None) == ("block" if hook_on_failure else None)
    callback = hook.hooks[0]
    assert anyio.run(callback, {"tool_name": TOOL}, None, None) == {}
    denied = anyio.run(callback, {"tool_name": "mcp__business_docs__write"}, None, None)
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_project_stdio_uses_own_repo_and_fix_copy(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", SimpleNamespace(HookMatcher=SimpleNamespace))
    source = tmp_path / "source"
    child = source / "business"
    child.mkdir(parents=True)
    write_mcp(child, {"business_docs": {"command": "node", "args": ["./mcp.js"]}})
    project = load_project_mcp(source, [RepoRoot(path="business")], [TOOL])
    fix = tmp_path / "fix"
    (fix / "business").mkdir(parents=True)
    for root in (source, fix):
        args = project.sdk_options(str(root))["mcp_servers"]["business_docs"]["args"]
        assert args[-3:] == [str(root / "business"), "node", "./mcp.js"]


@pytest.mark.parametrize("bad_tool", ["business_docs", "mcp__business_docs__*", CODEGRAPH])
def test_mcp_approval_requires_an_exact_business_tool(tmp_path, bad_tool):
    with pytest.raises(ValueError, match="must use"):
        load_project_mcp(tmp_path, [], [bad_tool])


def test_project_mcp_ignores_files_without_approval_and_rejects_ambiguous_sources(tmp_path):
    root = tmp_path / "repo"
    sub = root / "sub"
    sub.mkdir(parents=True)
    (root / ".mcp.json").write_text("not JSON", encoding="utf-8")
    assert not load_project_mcp(root, []).servers
    write_mcp(root, {"business_docs": {"command": "one"}})
    write_mcp(sub, {"business_docs": {"command": "two"}})
    with pytest.raises(ValueError, match="more than one repository"):
        load_project_mcp(root, [RepoRoot(path="sub")], [TOOL])
    with pytest.raises(ValueError, match="not found"):
        load_project_mcp(root, [], ["mcp__unknown__search"])


def test_fix_uses_the_same_explicit_business_tool_selection(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    write_mcp(tmp_path, {"business_docs": {"type": "http", "url": "http://localhost:12345/mcp"}})
    project = load_project_mcp(tmp_path, [], [TOOL])

    async def query(*, prompt, options):
        assert options["strict_mcp_config"]
        assert list(options["mcp_servers"]) == ["business_docs"]
        assert TOOL in options["allowed_tools"]
        yield SimpleNamespace(is_error=False, result="{}")

    monkeypatch.setitem(sys.modules, "claude_agent_sdk", SimpleNamespace(
        ClaudeAgentOptions=dict, HookMatcher=SimpleNamespace, ResultMessage=SimpleNamespace, query=query,
    ))
    result = run_claude_fix(FixRequest(
        work_dir=str(tmp_path), worktree_path=str(tmp_path), ticket=_batch().tickets[0],
        analysis={}, project_mcp=project,
    ))
    assert result.source == "sdk"


def test_workflow_forwards_approval_to_agent3_only(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    work = tmp_path / "repo"
    work.mkdir()
    write_mcp(work, {"business_docs": {"type": "http", "url": "http://localhost:12345/mcp"}})
    approvals = []

    def cartographer(**kwargs):
        assert "agent3_mcp_tools" not in kwargs
        return _knowledge(work)

    def analyst(**kwargs):
        approvals.extend(kwargs["agent3_mcp_tools"])
        return run_analyst(**kwargs, analyze_mode="heuristic")

    result = run_three_agent_workflow(
        work_dir=work, product_line="hc", defect_batch=_batch(),
        agent2=cartographer, agent3=analyst, agent3_mcp_tools=[TOOL], artifact_dir=tmp_path / "artifacts",
    )
    assert result.ok, result.error
    assert approvals == [TOOL]


def test_resume_cli_forwards_new_run_approval(monkeypatch):
    from bugfix_platform import cli

    captured = []

    def resume(*args, agent3_mcp_tools, **kwargs):
        captured.extend(agent3_mcp_tools)
        return 0

    monkeypatch.setattr(cli, "_cmd_resume", resume)
    assert cli.main([
        "resume", "--root", "unused", "--defect-id", "D1", "--execute",
        "--agent3-mcp-tool", TOOL,
    ]) == 0
    assert captured == [TOOL]


def test_optional_mcp_config_and_plugin_errors_keep_healthy_services(tmp_path, monkeypatch):
    from bugfix_contracts.code_knowledge import RepoRoot

    missing = tmp_path / "broken"
    missing.mkdir()
    (missing / ".mcp.json").write_text("invalid JSON", encoding="utf-8")
    write_mcp(tmp_path, {
        "broken": {"type": "stdio", "command": "node", "args": [3]},
        "docs": {"type": "http", "url": "http://localhost:1/mcp"},
    })
    registry = tmp_path / "claude" / "plugins" / "installed_plugins.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(registry.parent.parent))
    with pytest.warns(RuntimeWarning) as logged:
        mcp = load_project_mcp(tmp_path, [RepoRoot(path="broken")], full_access=True)
    assert set(mcp.servers) == {"docs"}
    assert not mcp.plugin_dirs
    assert len(logged) == 3
