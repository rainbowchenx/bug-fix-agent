"""项目指引发现：CLAUDE.md / AGENTS.md、所属仓和生效目录。"""

from __future__ import annotations

from pathlib import Path

from bugfix_contracts.code_knowledge import RepoRoot, SpecEntry
from bugfix_platform.agents.cartographer.detect import discover_repo_roots, read_conventions
from bugfix_platform.project_guidance import guidance_usage, root_guides
from tests.helpers import ensure_git_repo


def _repo(path: Path, files: dict[str, str]) -> Path:
    ensure_git_repo(path)
    for relative, text in files.items():
        target = path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return path


def test_root_guides_ignore_nested_sources_worktrees_and_custom_outputs(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "app", {
        "CLAUDE.md": "root",
        ".claude/CLAUDE.md": "project",
        "src/AGENTS.md": "nested",
        ".claude/worktrees/topic/CLAUDE.md": "other checkout",
        ".worktrees/main/AGENTS.md": "duplicate",
        "release/win-unpacked/CLAUDE.md": "packaged",
        "custom-output/CLAUDE.md": "artifact",
    })
    original = Path.read_text
    reads = []

    def record(path, **kwargs):
        reads.append(path.relative_to(repo.resolve()).as_posix())
        return original(path, **kwargs)

    monkeypatch.setattr(Path, "read_text", record)
    docs = root_guides(repo, [RepoRoot(path=".")])
    assert sorted(reads) == [".claude/CLAUDE.md", "CLAUDE.md"]
    assert dict(docs) == {".claude/CLAUDE.md": "project", "CLAUDE.md": "root"}


def test_root_guides_keep_workspace_and_selected_repos(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "CLAUDE.md").write_text("workspace", encoding="utf-8")
    for name in ("main", "web", "other"):
        _repo(workspace / name, {"AGENTS.md": name})
    docs = root_guides(workspace, [RepoRoot(path="main"), RepoRoot(path="web")])
    assert dict(docs) == {"CLAUDE.md": "workspace", "main/AGENTS.md": "main", "web/AGENTS.md": "web"}


def test_agents_md_is_indexed_as_guide_without_copying_body(tmp_path: Path):
    repo = _repo(tmp_path / "app", {"AGENTS.md": "规范正文不该出现在产物里\n"})
    conv = read_conventions(tmp_path, discover_repo_roots(tmp_path))
    guides = [e.path.replace("\\", "/") for e in conv["entries"] if e.kind == "guide"]
    assert any(path.endswith("AGENTS.md") for path in guides), guides
    assert conv["fromClaudeMd"] == []
    assert "规范正文" not in " ".join(e.path for e in conv["entries"])


def test_guidance_usage_separates_provided_read_and_used():
    documents = [SpecEntry(path=f"app/{name}.md", kind="guide") for name in ("CLAUDE", "AGENTS")]
    usage = guidance_usage(
        documents,
        reads=["app/CLAUDE.md", "app/src/playback.js"],
        used_text="按 app/CLAUDE.md 的回放索引定位到 playback.js",
    )
    assert usage["provided"] == []
    assert usage["read"] == ["app/CLAUDE.md"]
    assert usage["used"] == ["app/CLAUDE.md"]
    assert "app/AGENTS.md" not in usage["read"]


def test_analyst_records_only_observed_reads_and_citations(tmp_path: Path, monkeypatch):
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
    assert usage["provided"] == []
    assert usage["read"] == ["CLAUDE.md"]
    assert usage["used"] == ["CLAUDE.md"]
    text = (tmp_path / "art" / "analysis-report.md").read_text(encoding="utf-8")
    assert "项目文档" in text and "CLAUDE.md" in text


def test_missing_guidance_documents_stay_empty(tmp_path: Path):
    repo = _repo(tmp_path / "app", {"src/app.js": "export {}\n"})
    assert root_guides(repo, [RepoRoot(path=".")]) == []


def test_duplicate_guide_names_and_custom_index_reads_are_scoped():
    docs = [SpecEntry(path=name, kind="guide") for name in ("AGENTS.md", "a/AGENTS.md", "b/AGENTS.md")]
    usage = guidance_usage(docs, ["b/AGENTS.md", "b/docs/modules.md", "b/src/app.js"],
                           "按 b/AGENTS.md 和 b/docs/modules.md 定位")
    assert usage["read"] == usage["used"] == ["b/AGENTS.md", "b/docs/modules.md"]


def test_trellis_flat_index_in_nested_repo_skips_sibling():
    from bugfix_platform.sdk.analyze import select_ticket_spec_dirs

    atlas = {"entries": [{"kind": "doc_ref", "path": f"src/{repo}/.trellis/spec/frontend"}
                         for repo in ("A", "B")]}
    routed = {"localization": {"candidates": [{"repoPath": "src/B", "path": "Playback.vue"}]}}
    assert select_ticket_spec_dirs(atlas, {}, routed) == ["src/B/.trellis/spec/frontend"]
