"""阶段一夹具：自定义索引、映射、无文档、失效索引、跨仓规范。"""

from __future__ import annotations

import json
from pathlib import Path

from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_platform.agents.cartographer import run_cartographer
from bugfix_platform.module_hints import load_module_bindings
from bugfix_platform.project_guidance import find_claude_documents, render_claude_guidance
from tests.helpers import ensure_git_repo
from tests.platform.test_cartography_architecture import _batch_with_module


def test_custom_bilingual_index_is_injected_and_cartography_still_runs(tmp_path: Path):
    work = ensure_git_repo(tmp_path / "app")
    (work / "src" / "Playback").mkdir(parents=True)
    (work / "src" / "Playback" / "useTimeline.js").write_text(
        "export function useTimeline() { return 1 }\n", encoding="utf-8",
    )
    (work / "docs").mkdir()
    (work / "docs" / "modules.md").write_text(
        "视频回放 / Playback → docs/playback.md\n", encoding="utf-8",
    )
    (work / "docs" / "playback.md").write_text(
        "Playback 模块文档 → src/Playback/useTimeline.js\n", encoding="utf-8",
    )
    (work / "CLAUDE.md").write_text(
        "自定义索引：视频回放见 docs/modules.md，再打开 Playback 模块文档。\n",
        encoding="utf-8",
    )
    knowledge = run_cartographer(
        work_dir=work,
        defect_batch=_batch_with_module(),
        cartography_mode="heuristic",
        cartography_profile="device_web",
        artifact_dir=tmp_path / "out",
    )
    guides = {e.path.replace("\\", "/") for e in knowledge.specAtlas.entries if e.kind == "guide"}
    assert "CLAUDE.md" in guides
    assert knowledge.defectCodeMatches
    rendered = render_claude_guidance(
        find_claude_documents(work, [RepoRoot(path=".")]), [RepoRoot(path=".")],
    )
    assert "docs/modules.md" in rendered
    assert "src/Playback/useTimeline.js" not in json.dumps(
        knowledge.specAtlas.model_dump(), ensure_ascii=False,
    )


def test_mapping_only_repo_still_investigates(tmp_path: Path):
    work = ensure_git_repo(tmp_path / "app")
    (work / "src" / "Person").mkdir(parents=True)
    (work / "src" / "Person" / "view.js").write_text("export {}\n", encoding="utf-8")
    bugfix = work / ".bugfix"
    bugfix.mkdir()
    (bugfix / "modules.json").write_text(json.dumps({
        "modules": [{"testModule": "回放", "aliases": ["人员"], "paths": ["src/Person"]}],
    }), encoding="utf-8")
    bindings = load_module_bindings(work, "micro_frontend")
    assert bindings
    knowledge = run_cartographer(
        work_dir=work,
        defect_batch=_batch_with_module(),
        cartography_mode="heuristic",
        cartography_profile="micro_frontend",
        artifact_dir=tmp_path / "out",
    )
    assert knowledge.defectCodeMatches
    assert any(b.get("kind") == "test_module" for b in knowledge.specAtlas.bindings)


def test_stale_index_does_not_block_heuristic_investigation(tmp_path: Path):
    work = ensure_git_repo(tmp_path / "app")
    (work / "src").mkdir()
    (work / "src" / "live.js").write_text("export const live = 1\n", encoding="utf-8")
    (work / "CLAUDE.md").write_text(
        "入口见 docs/missing-index.md，再到 src/deleted.js。\n", encoding="utf-8",
    )
    knowledge = run_cartographer(
        work_dir=work,
        defect_batch=_batch_with_module(),
        cartography_mode="heuristic",
        cartography_profile="unknown",
        artifact_dir=tmp_path / "out",
    )
    assert knowledge.defectCodeMatches
    assert any(e.path.replace("\\", "/").endswith("CLAUDE.md") for e in knowledge.specAtlas.entries)


def test_repo_without_guidance_still_maps(tmp_path: Path):
    work = ensure_git_repo(tmp_path / "app")
    (work / "src").mkdir()
    (work / "src" / "app.js").write_text("export {}\n", encoding="utf-8")
    knowledge = run_cartographer(
        work_dir=work,
        defect_batch=_batch_with_module(),
        cartography_mode="heuristic",
        cartography_profile="unknown",
        artifact_dir=tmp_path / "out",
    )
    assert knowledge.repoRoots
    assert knowledge.defectCodeMatches
    assert all(e.kind != "guide" for e in knowledge.specAtlas.entries)


def test_cross_repo_conflicting_guides_stay_labeled(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    main = ensure_git_repo(workspace / "desktop_main")
    web = ensure_git_repo(workspace / "desktop_web")
    (main / "AGENTS.md").write_text("MAIN: bugfix must add a unit test\n", encoding="utf-8")
    (web / "AGENTS.md").write_text("WEB: do not introduce a test framework\n", encoding="utf-8")
    knowledge = run_cartographer(
        work_dir=workspace,
        repo_paths=["desktop_main", "desktop_web"],
        defect_batch=_batch_with_module(),
        cartography_mode="heuristic",
        cartography_profile="electron_node",
        artifact_dir=tmp_path / "out",
    )
    guides = {e.path.replace("\\", "/") for e in knowledge.specAtlas.entries if e.kind == "guide"}
    assert {"desktop_main/AGENTS.md", "desktop_web/AGENTS.md"} <= guides
    rendered = render_claude_guidance(
        find_claude_documents(workspace, knowledge.repoRoots), knowledge.repoRoots,
    )
    assert "repo root: desktop_main" in rendered and "repo root: desktop_web" in rendered


def test_sdk_records_only_successful_index_reads_and_per_ticket_citations(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from claude_agent_sdk.types import ResultMessage
    from bugfix_contracts.code_knowledge import SpecEntry
    from bugfix_platform.agents.cartographer.handoff import run_claude_cartography
    from tests.platform.test_investigation_batches import request
    from tests.platform.test_investigation_store import _install_query

    work = tmp_path / "app"
    work.mkdir()
    req = request(work, 1)
    req.artifact_dir = tmp_path / "logs"
    req.project_guidance = "CLAUDE.md 引导至 docs/modules.md"
    req.baseline.specAtlas.entries = [SpecEntry(path="CLAUDE.md", kind="guide")]
    messages = []
    for name, body in (("docs/modules.md", "回放 Playback → docs/playback.md"),
                       ("docs/playback.md", "入口见 live.js"), ("docs/missing.md", ""),
                       ("live.js", "export const live = tick(1000)")):
        path = work / name
        path.parent.mkdir(exist_ok=True)
        if body:
            path.write_text(body, encoding="utf-8")
        messages.append(SimpleNamespace(content=[
            {"name": "Read", "id": name, "input": {"file_path": str(path)}},
            {"tool_use_id": name, "content": body or "missing", "is_error": not body},
        ]))
    messages.append(ResultMessage(
        subtype="success", duration_ms=3, duration_api_ms=3, is_error=False,
        num_turns=2, session_id="offline", structured_output={"defectCodeMatches": [{
            "defectId": "0", "nextChecks": ["根据 docs/modules.md 和 docs/playback.md 复核 live.js"],
            "facts": [{"claim": "live.js calls tick", "reference": {
                "repoId": ".", "path": "live.js", "snippet": "export const live = tick(1000)",
            }}],
        }]},
    ))
    _install_query(monkeypatch, messages)
    result = run_claude_cartography(req)
    record, = req.artifact_dir.rglob("parse-result.json")
    guidance = json.loads(record.read_text(encoding="utf-8"))["guidance"]
    assert guidance["provided"] == ["CLAUDE.md"]
    assert guidance["read"] == guidance["usedByTicket"]["0"] == ["docs/modules.md", "docs/playback.md"]
    match, = result.knowledge.defectCodeMatches
    assert match.facts[0].reference.path == "live.js"
    assert "docs/playback.md" in match.nextChecks[0]
