"""项目指引发现：CLAUDE.md / AGENTS.md、所属仓和生效目录。"""

from __future__ import annotations

from pathlib import Path

from bugfix_contracts.code_knowledge import RepoRoot
from bugfix_platform.agents.cartographer.detect import discover_repo_roots, read_conventions
from bugfix_platform.project_guidance import (
    find_claude_documents,
    guidance_usage,
    render_claude_guidance,
)
from tests.helpers import ensure_git_repo


def _repo(path: Path, files: dict[str, str]) -> Path:
    ensure_git_repo(path)
    for relative, text in files.items():
        target = path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return path


def test_agents_md_is_discovered_with_claude_md(tmp_path: Path):
    repo = _repo(tmp_path / "app", {
        "CLAUDE.md": "CLAUDE_ROOT\n",
        "AGENTS.md": "AGENTS_ROOT\n",
        "src/AGENTS.md": "AGENTS_NESTED\n",
        "node_modules/pkg/AGENTS.md": "IGNORED_AGENTS\n",
    })
    docs = find_claude_documents(repo, [RepoRoot(path=".")])
    names = [path for path, _text in docs]
    assert names == ["AGENTS.md", "CLAUDE.md", "src/AGENTS.md"]
    rendered = render_claude_guidance(docs, [RepoRoot(path=".")])
    assert "AGENTS_ROOT" in rendered and "AGENTS_NESTED" in rendered
    assert "IGNORED_AGENTS" not in rendered
    assert "scope: repo" in rendered
    assert "scope: directory" in rendered


def test_guidance_labels_workspace_repo_and_directory_scopes(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "CLAUDE.md").write_text("WORKSPACE_GUIDE\n", encoding="utf-8")
    _repo(workspace / "desktop_main", {
        "CLAUDE.md": "APP_ROOT\n",
        "src/AGENTS.md": "APP_DIR\n",
    })
    _repo(workspace / "desktop_web", {"AGENTS.md": "WEB_ROOT\n"})
    docs = find_claude_documents(
        workspace, [RepoRoot(path="desktop_main"), RepoRoot(path="desktop_web")],
    )
    rendered = render_claude_guidance(
        docs, [RepoRoot(path="desktop_main"), RepoRoot(path="desktop_web")],
    )
    assert "WORKSPACE_GUIDE" in rendered
    assert "scope: workspace" in rendered
    assert "repo root: desktop_main" in rendered and "repo root: desktop_web" in rendered
    assert "scope: repo" in rendered and "scope: directory" in rendered
    assert "APP_DIR" in rendered and "WEB_ROOT" in rendered


def test_cross_repo_guidance_keeps_owner_labels(tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _repo(workspace / "main", {"AGENTS.md": "MAIN_REQUIRES_UNIT_TEST\n"})
    _repo(workspace / "web", {"AGENTS.md": "WEB_NO_NEW_TEST_FRAMEWORK\n"})
    rendered = render_claude_guidance(
        find_claude_documents(workspace, [RepoRoot(path="main"), RepoRoot(path="web")]),
        [RepoRoot(path="main"), RepoRoot(path="web")],
    )
    main_at = rendered.index("MAIN_REQUIRES_UNIT_TEST")
    web_at = rendered.index("WEB_NO_NEW_TEST_FRAMEWORK")
    assert "repo root: main" in rendered[max(0, main_at - 80):main_at]
    assert "repo root: web" in rendered[max(0, web_at - 80):web_at]


def test_agents_md_is_indexed_as_guide_without_copying_body(tmp_path: Path):
    repo = _repo(tmp_path / "app", {"AGENTS.md": "规范正文不该出现在产物里\n"})
    conv = read_conventions(tmp_path, discover_repo_roots(tmp_path))
    guides = [e.path.replace("\\", "/") for e in conv["entries"] if e.kind == "guide"]
    assert any(path.endswith("AGENTS.md") for path in guides), guides
    assert conv["fromClaudeMd"] == []
    assert "规范正文" not in " ".join(e.path for e in conv["entries"])


def test_guidance_usage_separates_provided_read_and_used():
    documents = [("app/CLAUDE.md", "see docs/playback.md"), ("app/AGENTS.md", "run tests")]
    usage = guidance_usage(
        documents,
        reads=["app/CLAUDE.md", "app/src/playback.js"],
        used_text="按 app/CLAUDE.md 的回放索引定位到 playback.js",
    )
    assert usage["provided"] == ["app/CLAUDE.md", "app/AGENTS.md"]
    assert usage["read"] == ["app/CLAUDE.md"]
    assert usage["used"] == ["app/CLAUDE.md"]
    assert "app/AGENTS.md" not in usage["read"]


def test_analyst_records_provided_and_read_guidance(tmp_path: Path, monkeypatch):
    from bugfix_contracts.repair import AnalysisReadRange, AnalysisToolHistory
    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import init_repo
    from tests.platform.test_repair_entry import _batch, _knowledge

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "source"
    init_repo(source, "src/a.ts", "export {}\n")
    (source / "CLAUDE.md").write_text("回放索引见 docs/playback.md\n", encoding="utf-8")
    from tests.platform.test_batch_worktree import git
    git(source, "add", "CLAUDE.md")
    git(source, "commit", "-m", "guide")

    def analyze(req):
        history = AnalysisToolHistory(
            sessionId="s1",
            workDir=str(source),
            reads=[AnalysisReadRange(path="CLAUDE.md", digest="abc", offset=1, limit=2)],
        )
        return AnalyzeResult(
            ok=True, source="sdk", session_id="s1", tool_history=history,
            payload={
                **req.routed,
                "outcome": "plan_only",
                "rootCause": {"summary": "按 CLAUDE.md 索引定位"},
                "proposedFix": {"summary": "inspect playback", "targetFiles": ["src/a.ts"]},
                "localization": {"candidates": [{"path": "src/a.ts", "snippet": "export {}"}],
                                 "notes": "已读 CLAUDE.md"},
                "suggestedVerify": {"steps": ["复查"]},
            },
        )

    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=_knowledge(source),
        analyze_fn=analyze, apply_fix=False, artifact_dir=tmp_path / "art",
    )
    usage = report.tickets[0].suggestedVerify.guidance
    assert usage["provided"] == ["CLAUDE.md"]
    assert usage["read"] == ["CLAUDE.md"]
    assert usage["used"] == ["CLAUDE.md"]
    text = (tmp_path / "art" / "analysis-report.md").read_text(encoding="utf-8")
    assert "项目文档" in text and "CLAUDE.md" in text


def test_missing_guidance_documents_stay_empty(tmp_path: Path):
    repo = _repo(tmp_path / "app", {"src/app.js": "export {}\n"})
    assert find_claude_documents(repo, [RepoRoot(path=".")]) == []
    assert render_claude_guidance([]) == ""


def test_duplicate_guide_names_and_custom_index_reads_are_scoped():
    docs = [(name, "") for name in ("AGENTS.md", "a/AGENTS.md", "b/AGENTS.md")]
    usage = guidance_usage(docs, ["b/AGENTS.md", "b/docs/modules.md", "b/src/app.js"],
                           "按 b/AGENTS.md 和 b/docs/modules.md 定位")
    assert usage["read"] == usage["used"] == ["b/AGENTS.md", "b/docs/modules.md"]


def test_trellis_flat_index_in_nested_repo_skips_sibling():
    from bugfix_platform.sdk.analyze import select_ticket_spec_dirs

    atlas = {"entries": [{"kind": "doc_ref", "path": f"src/{repo}/.trellis/spec/frontend"}
                         for repo in ("A", "B")]}
    routed = {"localization": {"candidates": [{"repoPath": "src/B", "path": "Playback.vue"}]}}
    assert select_ticket_spec_dirs(atlas, {}, routed) == ["src/B/.trellis/spec/frontend"]
