"""electron_node multi-repo work_dir input and full CLAUDE.md loading."""

from __future__ import annotations

import json
import runpy
import subprocess
import sys
import types
from pathlib import Path

import pytest

from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_platform.agents.cartographer.detect import discover_repo_roots
from bugfix_platform.agents.cartographer.run import run_cartographer
from bugfix_platform.agents.analyst import run_analyst
from bugfix_platform.project_guidance import find_claude_documents, render_claude_guidance
from bugfix_platform.sdk.analyze import AnalyzeRequest, AnalyzeResult, run_claude_analyze
from bugfix_platform.sdk.cartography import query_cartography
from bugfix_platform.sdk.fix import FixRequest, run_claude_fix
from bugfix_platform.workspace import normalize_work_dir
from tests.platform.test_agent3_sdk_report import _batch as sdk_batch
from tests.platform.test_cartography_sdk import _batch as cartography_batch

GRAPH = Path(__file__).resolve().parents[2] / "packaging" / "platform" / "graph.py"


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return proc.stdout.decode("utf-8").strip()


def _repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    _git(path, "init")
    _git(path, "config", "user.name", "Fixture")
    _git(path, "config", "user.email", "fixture@example.test")
    _git(path, "add", "--all")
    _git(path, "commit", "-m", "baseline")
    return path


def _workspace(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    workspace = tmp_path / "audio"
    app = _repo(workspace / "desktop_main", {
        "CLAUDE.md": "APP_ROOT_GUIDE\n",
        "src/CLAUDE.md": "APP_NESTED_GUIDE\n",
        "node_modules/pkg/CLAUDE.md": "IGNORED_NODE_MODULES_GUIDE\n",
    })
    web = _repo(workspace / "desktop_web", {
        "CLAUDE.md": "WEB_ROOT_GUIDE\n",
        "src/CLAUDE.md": "WEB_NESTED_GUIDE\n",
    })
    extra = _repo(workspace / "unselected", {"CLAUDE.md": "EXTRA_REPO_GUIDE\n"})
    return workspace, app, web, extra


def test_normalize_work_dir_list_for_electron_node(tmp_path):
    workspace, app, web, _extra = _workspace(tmp_path)
    resolved = normalize_work_dir([str(web), str(app), str(web)], "electron_node")
    assert resolved.root == workspace
    assert resolved.repo_paths == ("desktop_web", "desktop_main")

    with pytest.raises(ValueError, match="electron_node"):
        normalize_work_dir([str(app), str(web)], "device_web")
    with pytest.raises(ValueError, match="数组不能为空"):
        normalize_work_dir([], "electron_node")
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError, match="Git 仓库"):
        normalize_work_dir([str(app), str(plain)], "electron_node")
    nested = _repo(app / "nested-repo", {"CLAUDE.md": "NESTED\n"})
    with pytest.raises(ValueError, match="互相包含"):
        normalize_work_dir([str(app), str(nested)], "electron_node")


def test_discover_repo_roots_uses_only_selected_repositories(tmp_path):
    _workspace_root, app, web, _extra = _workspace(tmp_path)
    roots = discover_repo_roots(tmp_path / "audio", selected=["desktop_web", "desktop_main"])
    assert [r.path for r in roots] == ["desktop_web", "desktop_main"]
    assert all(isinstance(r, RepoRoot) for r in roots)


def test_cartographer_uses_selected_repos_and_indexes_all_claude_md(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    workspace = tmp_path / "audio"
    app = _repo(workspace / "desktop_main", {
        "CLAUDE.md": "APP_ROOT_GUIDE\n",
        "src/CLAUDE.md": "APP_NESTED_GUIDE\n",
        "node_modules/pkg/CLAUDE.md": "IGNORED_NODE_MODULES_GUIDE\n",
    })
    web = _repo(workspace / "desktop_web", {
        "CLAUDE.md": "WEB_ROOT_GUIDE\n",
        "src/CLAUDE.md": "WEB_NESTED_GUIDE\n",
    })
    _extra = _repo(workspace / "unselected", {"CLAUDE.md": "EXTRA_REPO_GUIDE\n"})

    knowledge = run_cartographer(
        work_dir=workspace,
        repo_paths=["desktop_main", "desktop_web"],
        defect_batch=cartography_batch(),
        cartography_mode="heuristic",
        cartography_profile="electron_node",
        artifact_dir=tmp_path / "out",
    )
    assert [r.path for r in knowledge.repoRoots] == ["desktop_main", "desktop_web"]
    guides = {e.path for e in knowledge.specAtlas.entries if e.kind == "guide"}
    assert {
        "desktop_main/CLAUDE.md", "desktop_main/src/CLAUDE.md",
        "desktop_web/CLAUDE.md", "desktop_web/src/CLAUDE.md",
    } <= guides
    assert not any("unselected" in p or "node_modules" in p for p in guides)


def test_claude_documents_and_guidance_include_nested_files_only_from_selected(tmp_path):
    workspace, _app, _web, _extra = _workspace(tmp_path)
    docs = find_claude_documents(workspace, [RepoRoot(path="desktop_main"), RepoRoot(path="desktop_web")])
    names = [path for path, _text in docs]
    assert names == sorted(names, key=str.casefold)
    assert names == [
        "desktop_main/CLAUDE.md", "desktop_main/src/CLAUDE.md",
        "desktop_web/CLAUDE.md", "desktop_web/src/CLAUDE.md",
    ]
    rendered = render_claude_guidance(docs, [RepoRoot(path="desktop_main"), RepoRoot(path="desktop_web")])
    assert "repo root: desktop_main" in rendered and "repo root: desktop_web" in rendered
    for marker in ("APP_ROOT_GUIDE", "APP_NESTED_GUIDE", "WEB_ROOT_GUIDE", "WEB_NESTED_GUIDE"):
        assert marker in rendered
    assert "EXTRA_REPO_GUIDE" not in rendered
    assert "IGNORED_NODE_MODULES_GUIDE" not in rendered


def test_analyst_receives_all_claude_md_guidance(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    workspace, app, web, _extra = _workspace(tmp_path)
    knowledge = run_cartographer(
        work_dir=workspace,
        repo_paths=["desktop_main", "desktop_web"],
        defect_batch=cartography_batch(),
        cartography_mode="heuristic",
        cartography_profile="electron_node",
        artifact_dir=tmp_path / "map-out",
    )
    seen: list[str] = []

    def fake_analyze(request: AnalyzeRequest) -> AnalyzeResult:
        seen.append(request.project_guidance)
        return AnalyzeResult(
            ok=True,
            source="sdk",
            payload={
                **request.routed,
                "outcome": "plan_only",
                "rootCause": {"summary": "pending", "ruledOut": [], "openQuestions": []},
                "proposedFix": {"summary": "inspect", "steps": [], "targetFiles": []},
                "localization": {"candidates": [], "notes": ""},
                "blockers": None,
                "confidence": "low",
                "verifyStatus": "skipped",
                "suggestedVerify": {"steps": [], "executed": False},
                "patch": None,
            },
        )

    report = run_analyst(
        work_dir=workspace,
        defect_batch=cartography_batch(),
        code_knowledge=knowledge,
        analyze_fn=fake_analyze,
        apply_fix=False,
        artifact_dir=tmp_path / "analyze-out",
    )
    assert len(report.tickets) == 1 and len(seen) == 1
    for marker in ("APP_ROOT_GUIDE", "APP_NESTED_GUIDE", "WEB_ROOT_GUIDE", "WEB_NESTED_GUIDE"):
        assert marker in seen[0]
    assert "EXTRA_REPO_GUIDE" not in seen[0]


def test_cartography_analyze_and_fix_prompts_include_project_guidance(tmp_path, monkeypatch):
    guidance = "[Project CLAUDE.md instructions]\n--- CLAUDE.md: desktop_main/CLAUDE.md ---\nALL_CLAUDE_MARKER\n"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty-config"))

    # Cartography prompt
    from tests.platform.test_investigation_batches import request
    from tests.platform.sdk_prompt import prompt_text
    work = tmp_path / "repo"
    work.mkdir()
    req = request(work, 1)
    req.project_guidance = guidance
    captured: list[str] = []

    async def query(*, prompt, options):
        captured.append(prompt_text(options.system_prompt))
        from claude_agent_sdk import ResultMessage
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=1, session_id="s", structured_output={"defectCodeMatches": [{"defectId": "0"}]},
        )

    monkeypatch.setattr("claude_agent_sdk.query", query)
    query_cartography(req)
    assert "ALL_CLAUDE_MARKER" in captured[0]

    # Analyze + fix prompts
    from tests.platform.test_analyze_sdk import _install_fake_sdk, _sdk_routed, _sdk_ticket
    from claude_agent_sdk import ResultMessage

    systems: list[str] = []

    async def fake_query(*, prompt, options):
        system = prompt_text(options["system_prompt"])
        systems.append(system)
        payload = _sdk_routed() if "Agent-3 fix editor" not in system else {
            "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
            "semanticReview": "The change fixes the defect.",
            "commitMessage": "fix: test (D1)",
        }
        yield ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=1, session_id="s", structured_output=payload,
            result=json.dumps(payload),
        )

    _install_fake_sdk(monkeypatch, dict, fake_query, ResultMessage)
    run_claude_analyze(AnalyzeRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(), project_guidance=guidance,
    ))
    run_claude_fix(FixRequest(
        str(tmp_path), _sdk_ticket(), _sdk_routed(), str(tmp_path),
        project_guidance=guidance,
    ))
    assert len(systems) == 2
    assert all("ALL_CLAUDE_MARKER" in text for text in systems)


def test_nexas_graph_inputs_accept_multi_repo_work_dir(tmp_path, monkeypatch):
    workspace, app, web, extra = _workspace(tmp_path)
    batch = tmp_path / "batch.json"
    batch.write_text("{}", encoding="utf-8")
    nx = runpy.run_path(str(GRAPH))

    params = {
        "work_dir": [str(app), str(web)],
        "defect_batch": str(batch),
        "cartography_profile": "electron_node",
    }
    nx["_validate"](dict(params))
    with pytest.raises(ValueError, match="electron_node"):
        nx["_validate"]({**params, "cartography_profile": "device_web"})
    with pytest.raises(ValueError, match="数组不能为空"):
        nx["_validate"]({**params, "work_dir": []})
    with pytest.raises(ValueError, match="不是目录"):
        nx["_validate"]({**params, "work_dir": [str(app), str(tmp_path / "missing")]})

    resolved = nx["_resolve_paths"]({"work_dir": ["desktop_main", "desktop_web"]}, workspace)
    assert resolved["work_dir"] == [str(app), str(web)]
    assert nx["_resolve_artifact_dir"](dict(params), for_resume=False).parent == workspace / ".bugfix-runs"

    # Preflight checks only explicitly listed repositories.
    _git(extra, "add", "CLAUDE.md")
    (extra / "CLAUDE.md").write_text("dirty\n", encoding="utf-8")
    assert nx["_preflight_workspace"]({**params, "apply_fix": True}) == []
    assert nx["_preflight_workspace"]({
        **params, "work_dir": [str(app), str(web), str(extra)], "apply_fix": True,
    })
    (extra / "CLAUDE.md").write_text("EXTRA_REPO_GUIDE\n", encoding="utf-8")

    captured = {}
    out = tmp_path / "artifact"
    out.mkdir()

    def fake_workflow(**kwargs):
        captured.update(kwargs)
        return types.SimpleNamespace(ok=True, artifact_dir=str(out), stage="done", error=None, artifacts=None)

    import bugfix_platform.workflow as workflow
    monkeypatch.setattr(workflow, "run_three_agent_workflow", fake_workflow)
    result = nx["_execute"]({**params, "artifact_dir": str(out)})
    assert result.ok
    assert captured["work_dir"] == [str(app), str(web)]
    assert nx["_read_latest_pointer"](workspace) == out
