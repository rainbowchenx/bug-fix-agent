import asyncio
import json
from pathlib import Path

import pytest

from bugfix_contracts.analysis_report import RepairUsage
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


def configure(root):
    config = root / ".bugfix/component-libraries.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"libraries": [{
        "name": "Widgets", "packages": ["@org/widgets"], "umdFiles": [ASSET],
    }]}), encoding="utf-8")
    return config


def prepare(source, checkout):
    configure(source)
    for path, text in (
        (source / NPM / "package.json", '{"name":"@org/widgets","version":"1.2.0","style":"dist/ui.css"}'),
        (source / NPM / "dist/ui.css", RULE),
        (checkout / ASSET, RULE),
        (checkout / "app/package-lock.json", '{"packages":{"node_modules/@org/widgets":{"version":"1.2.0"}}}'),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return LibraryEvidence(source, checkout)


def test_read_is_limited_to_matching_installed_version_and_umd(tmp_path):
    source, checkout = tmp_path / "source", tmp_path / "worktree"
    evidence = prepare(source, checkout)
    assert "libraryRef" not in evidence.read(NPM + "/package.json")
    assert evidence.read(NPM + "/dist/ui.css", "height")["version"] == "1.2.0"
    assert evidence.read(ASSET)["format"] == "umd"
    assert evidence.protected(Path("repo") / ASSET)
    assert not evidence.protected(Path("src/widget.css"))
    for path in ("../" + ASSET, str(checkout / ASSET), NPM + "/../../private.js",
                 "node_modules/unknown/ui.css", NPM + "/.env", "file.js"):
        assert "error" in evidence.read(path)
    (checkout / "app/package-lock.json").write_text('{"packages":{}}')
    assert "error" in evidence.read(NPM + "/dist/ui.css")
    assert evidence.validate({"libraryRef": "library-1", "libraryQuote": RULE})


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


@pytest.mark.parametrize("config", ["{}", '{"libraries":[{"name":"","packages":[],"umdFiles":[]}]}'])
def test_empty_or_invalid_config_offers_no_access(tmp_path, config):
    configure(tmp_path).write_text(config)
    evidence = LibraryEvidence(tmp_path, tmp_path)
    assert not evidence.libraries
    assert "error" in evidence.read(ASSET)


@pytest.mark.parametrize("path", [ASSET, NPM + "/dist/ui.css"])
def test_verified_library_issue_handed_off_without_edit(tmp_path, path):
    prepare(tmp_path, tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.ts").write_text("return remote.preview();")

    def analyze(req):
        read = req.library_evidence.read(path)
        entry = disposition()
        entry["blockers"].update(kind="component_library", libraryRef=read["libraryRef"], libraryQuote=RULE)
        return AnalyzeResult(ok=True, source="sdk", payload=entry)

    ticket = run_analyst(
        work_dir=tmp_path, defect_batch=_batch(), code_knowledge=_knowledge(tmp_path), analyze_fn=analyze,
        fix_fn=lambda req: pytest.fail("should not edit"), apply_fix=True, artifact_dir=tmp_path / "out",
    ).tickets[0]
    assert ticket.outcome == "outside_workspace" and not ticket.actionability["allowed"]
    data = ticket.model_dump()
    assert "待转交" in _result_text(data, "")
    assert path in _analysis_text(data, "")
    assert "组件库维护团队" in render_report({"tickets": [data]})


def test_fabricated_reference_cannot_authorize_transfer_or_edit(tmp_path):
    configure(tmp_path)
    entry = disposition()
    entry["outcome"] = "plan_only"
    entry["blockers"].update(kind="component_library", libraryRef="library-1", libraryQuote=RULE)
    assert _merge_with_routed({}, entry)["outcome"] == "outside_workspace"
    ticket, calls = investigate(tmp_path, [entry], apply_fix=True)
    assert len(calls) == 2 and ticket.outcome == "unlocalized"
    assert not ticket.actionability["allowed"]


def test_edit_cannot_smuggle_umd_into_business_patch(tmp_path, monkeypatch):
    from bugfix_platform import component_libraries
    monkeypatch.setattr(component_libraries, "DEFAULT_CONFIG", configure(tmp_path))

    def edit_extra(req, _):
        asset = Path(req.worktree_path) / ASSET
        asset.parent.mkdir(exist_ok=True)
        asset.write_text(RULE)
        return {}

    ticket, _ = _deliver(tmp_path, monkeypatch, patched=FIXED, behavior={}, review=edit_extra)
    assert not ticket.repairShas and ticket.outcome != "patch_ready"


def test_configured_libraries_do_not_block_a_local_fix(tmp_path, monkeypatch):
    from bugfix_platform import component_libraries
    monkeypatch.setattr(component_libraries, "DEFAULT_CONFIG", configure(tmp_path))
    requests = []
    ticket, _ = _deliver(tmp_path, monkeypatch, patched=FIXED, behavior={}, requests=requests)
    assert requests[0].analysis["readOnlyLibraries"][0]["name"] == "Widgets"
    assert ticket.repairShas
