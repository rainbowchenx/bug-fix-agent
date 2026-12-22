import asyncio
import json
from pathlib import Path

import pytest

from bugfix_contracts.analysis_report import RepairUsage
from bugfix_platform import component_libraries
from bugfix_platform.agents.analyst.attempt import _repair_targets
from bugfix_platform.agents.analyst.feedback_workbook import _analysis_text, _result_text
from bugfix_platform.agents.analyst.report import render_report
from bugfix_platform.component_libraries import LibraryEvidence
from bugfix_platform.sdk.analyze import AnalyzeResult, _merge_with_routed
from bugfix_platform.sdk.repair_progress import RepairProgress
from tests.platform.test_behavior_verify import FIXED, _deliver
from tests.platform.test_disposition_report import disposition, investigate
from tests.platform.test_repair_entry import _batch, _knowledge, run_analyst


ASSET = "static/widget.css"
NPM = "app/node_modules/@org/widgets"
RULE = ".widget { height: 10px; overflow: hidden; }"


@pytest.fixture(autouse=True)
def platform_config(tmp_path, monkeypatch):
    config = tmp_path / "component-libraries.json"
    config.write_text(json.dumps({"libraries": [{
        "name": "Widgets", "packages": ["@org/widgets"], "umdFiles": [ASSET], "umdGlobals": ["WidgetUI"],
    }]}), encoding="utf-8")
    monkeypatch.setattr(component_libraries, "DEFAULT_CONFIG", config)
    return config


def prepare(source, checkout):
    for path, text in (
        (source / NPM / "package.json", '{"name":"@org/widgets","version":"1.2.0","style":"dist/ui.css"}'),
        (source / NPM / "dist/ui.css", RULE),
        (checkout / ASSET, RULE),
        (checkout / "app/package-lock.json", '{"packages":{"node_modules/@org/widgets":{"version":"1.2.0"}}}'),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return LibraryEvidence(source, checkout)


def test_reads_are_limited_to_platform_list_even_with_workspace_override(tmp_path):
    source, checkout = tmp_path / "source", tmp_path / "worktree"
    prepare(source, checkout)
    (source / ".bugfix").mkdir()
    (source / ".bugfix/component-libraries.json").write_text('{"libraries":[]}')
    evidence = LibraryEvidence(source, checkout)
    assert ASSET not in evidence.hints()
    assert evidence.read("", "Widgets")["hints"][0]["umdFiles"] == [ASSET]
    assert "libraryRef" not in evidence.read(NPM + "/package.json")
    assert evidence.read(NPM + "/dist/ui.css", "height")["version"] == "1.2.0"
    assert evidence.read(ASSET)["format"] == "umd"
    assert evidence.protected(Path("repo") / ASSET)
    assert not evidence.protected(Path("src/widget.css"))
    for path in ("../" + ASSET, str(checkout / ASSET), NPM + "/../../private.js",
                 "node_modules/unknown/ui.css", NPM + "/.env", "file.js"):
        assert "error" in evidence.read(path)
    (checkout / "app/package-lock.json").write_text('{"packages":{}}')
    assert evidence.read(NPM + "/dist/ui.css")["versionStatus"] == "unknown"
    assert evidence.validate({"libraryRef": "library-1", "libraryQuote": RULE}, [])


@pytest.mark.parametrize("spec,status", [
    ("^1.0.0", "unknown"), ("latest", "unknown"), ("1.2.0", "match"), ("2.3.4", "mismatch"),
])
def test_version_is_observed_not_a_read_permission(tmp_path, spec, status):
    source, checkout = tmp_path / "source", tmp_path / "worktree"
    evidence = prepare(source, checkout)
    (checkout / "app/package-lock.json").unlink()
    (checkout / "app/package.json").write_text(json.dumps({"dependencies": {"@org/widgets": spec}}))
    read = evidence.read(NPM + "/dist/ui.css")
    assert read["version"] == "1.2.0" and read["versionStatus"] == status
    blocker = {"libraryRef": read["libraryRef"], "libraryQuote": RULE, "detail": "文字被裁切"}
    callers = [(Path("app/page.vue"), "import Widget from '@org/widgets'")]
    gap = evidence.validate(blocker, callers)
    if status == "mismatch":
        assert "1.2.0" in gap and spec in gap
    else:
        assert not gap
        assert ("未核实" in blocker["detail"]) == (status == "unknown")


def test_mixed_locations_only_infer_local_targets(tmp_path):
    evidence = prepare(tmp_path, tmp_path)
    entry = {"localization": {"candidates": [{"path": ASSET}, {"path": "src/Form.vue"}]}}

    def targets():
        return _repair_targets(entry, tmp_path, tmp_path, (Path("."),), libraries=evidence)

    assert targets() == (Path("src/Form.vue"),)
    entry["localization"]["candidates"].pop()
    with pytest.raises(ValueError, match="只读"):
        targets()
    entry["proposedFix"] = {"targetFiles": [ASSET, "src/Form.vue"]}
    with pytest.raises(ValueError, match="只读"):
        targets()


def test_library_reference_alone_keeps_missing_info_outcome():
    entry = {"outcome": "needs_ticket_info", "blockers": {
        "kind": "needs_ticket_info", "detail": "请提供运行时入口", "libraryRef": "library-1", "libraryQuote": RULE,
    }}
    assert _merge_with_routed({}, entry)["outcome"] == "needs_ticket_info"


def test_lock_mismatch_preserves_investigation_but_does_not_confirm_transfer(tmp_path):
    evidence = prepare(tmp_path, tmp_path)
    lock = tmp_path / "app/package-lock.json"
    lock.write_text('{"packages":{"node_modules/@org/widgets":{"version":"1.3.1"}}}')
    read = evidence.read(NPM + "/dist/ui.css")
    assert read["versionStatus"] == "mismatch" and read["excerpt"] == RULE
    blocker = {"libraryRef": read["libraryRef"], "libraryQuote": RULE, "detail": "高度异常"}
    gap = evidence.validate(blocker, [(Path("app/page.ts"), "const Widget = require('@org/widgets')")])
    assert "1.3.1" in gap and "1.2.0" in gap
    lock.write_text("{")
    assert evidence.read(NPM + "/dist/ui.css")["versionStatus"] == "unknown"


def test_sdk_exposes_lookup_without_full_asset_list(tmp_path, monkeypatch):
    import claude_agent_sdk as sdk
    from bugfix_platform.sdk.analyze import AnalyzeRequest, run_claude_analyze
    from tests.platform.test_analyze_sdk import _sdk_ticket, _sdk_routed

    evidence = prepare(tmp_path, tmp_path)
    registered = {}
    create = sdk.create_sdk_mcp_server

    def capture(name, tools):
        registered.update({item.name: item.handler for item in tools})
        return create(name=name, tools=tools)

    async def query(*, prompt, options):
        assert "@org/widgets" in prompt and ASSET not in prompt
        assert "mcp__bugfix-evidence__library" in options.allowed_tools
        result = await registered["library"]({"path": "", "find": "Widgets"})
        assert ASSET in result["content"][0]["text"]
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                                num_turns=2, session_id="session", structured_output=_sdk_routed())

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sdk, "create_sdk_mcp_server", capture)
    monkeypatch.setattr(sdk, "query", query)
    result = run_claude_analyze(AnalyzeRequest(str(tmp_path), _sdk_ticket(), _sdk_routed(),
                                               library_evidence=evidence))
    assert result.ok, result.detail


def test_library_edit_hook_preserves_local_edits_and_reads(tmp_path):
    evidence = prepare(tmp_path, tmp_path)
    guard = RepairProgress(RepairUsage(), libraries=evidence.libraries)

    def before(tool, path):
        event = {"tool_name": tool, "tool_input": {"file_path": str(tmp_path / path)}}
        return asyncio.run(guard.before(event, None, None))

    assert before("Edit", ASSET)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert before("Write", NPM + "/index.js")["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert before("Read", ASSET) == before("Edit", "src/widget.css") == {}
    other = LibraryEvidence(tmp_path, tmp_path, (Path("other-app"),))
    assert "error" in other.read(ASSET)
    assert "error" in other.read(NPM + "/dist/ui.css")


def test_umd_accepts_window_registration_but_not_a_similarly_named_library(tmp_path):
    evidence = prepare(tmp_path, tmp_path)
    read = evidence.read(ASSET)
    blocker = {"libraryRef": read["libraryRef"], "libraryQuote": RULE, "detail": "高度异常"}
    file = Path("src/main.js")
    assert evidence.validate(blocker, [(file, "Vue.use(window.WidgetUI_Extended)")])
    assert not evidence.validate(blocker, [(file, "Vue.use(window.WidgetUI.Select)")])


@pytest.mark.parametrize("config", ["{}", '{"libraries":[{"name":"","packages":[],"umdFiles":[]}]}'])
def test_empty_or_invalid_config_offers_no_access(tmp_path, config, platform_config):
    platform_config.write_text(config)
    evidence = LibraryEvidence(tmp_path, tmp_path)
    assert not evidence.libraries
    assert "error" in evidence.read(ASSET)


@pytest.mark.parametrize("path", [ASSET, NPM + "/dist/ui.css"])
@pytest.mark.parametrize("linked", [True, False])
def test_library_issue_requires_linked_business_evidence(tmp_path, path, linked):
    prepare(tmp_path, tmp_path)
    caller = ("import '../static/widget.css';" if path == ASSET else "import Widget from '@org/widgets';")
    if not linked:
        caller = "import Widget from '@org/widgets-other';"
    caller += "\nrender(Widget, { text: title });"
    (tmp_path / "app/page.ts").write_text(caller)

    def analyze(req):
        read = req.library_evidence.read(path)
        entry = disposition(snippet=caller)
        entry["localization"]["candidates"][0]["path"] = "app/page.ts"
        entry["rootCause"].update(summary="组件内部固定高度裁切文字", ruledOut=["页面未覆盖高度"])
        entry["rootCause"]["claims"][0]["statement"] = "Widget 组件内部固定高度裁切文字"
        entry["blockers"].update(kind="component_library", libraryRef=read["libraryRef"], libraryQuote=RULE,
                                 detail="标题被 Widget 内部样式裁切，转交组件库维护方")
        return AnalyzeResult(ok=True, source="sdk", payload=entry)

    ticket = run_analyst(
        work_dir=tmp_path, defect_batch=_batch(), code_knowledge=_knowledge(tmp_path), analyze_fn=analyze,
        fix_fn=lambda req: pytest.fail("should not edit"), apply_fix=True, artifact_dir=tmp_path / "out",
    ).tickets[0]
    assert not ticket.actionability["allowed"]
    if not linked:
        assert ticket.outcome == "unlocalized" and "关联" in ticket.blockers.detail
        return
    assert ticket.outcome == "outside_workspace"
    data = ticket.model_dump()
    assert "待转交" in _result_text(data, "")
    assert path in _analysis_text(data, "")
    assert "组件库维护团队" in render_report({"tickets": [data]})


def test_fabricated_reference_cannot_authorize_transfer_or_edit(tmp_path):
    entry = disposition()
    entry["outcome"] = "plan_only"
    entry["blockers"].update(kind="component_library", libraryRef="library-1", libraryQuote=RULE)
    assert _merge_with_routed({}, entry)["outcome"] == "outside_workspace"
    ticket, calls = investigate(tmp_path, [entry], apply_fix=True)
    assert len(calls) == 2 and ticket.outcome == "unlocalized"
    assert not ticket.actionability["allowed"]


def test_edit_cannot_smuggle_umd_into_business_patch(tmp_path, monkeypatch):
    def edit_extra(req, _):
        asset = Path(req.worktree_path) / ASSET
        asset.parent.mkdir(exist_ok=True)
        asset.write_text(RULE)
        return {}

    ticket, _ = _deliver(tmp_path, monkeypatch, patched=FIXED, behavior={}, review=edit_extra)
    assert not ticket.repairShas and ticket.outcome != "patch_ready"


def test_configured_libraries_do_not_block_a_local_fix(tmp_path, monkeypatch):
    requests = []
    ticket, _ = _deliver(tmp_path, monkeypatch, patched=FIXED, behavior={}, requests=requests)
    assert requests[0].read_only_libraries[0]["name"] == "Widgets"
    assert "readOnlyLibraries" not in requests[0].analysis
    assert ticket.repairShas
