"""Git batch delivery runs against the previous ticket's committed workspace."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from bugfix_contracts import CodeKnowledge, DefectBatch
from bugfix_contracts.repair import VerificationRun
from bugfix_platform.agents.analyst import run_analyst
from bugfix_platform.agents.analyst.sessions import load_latest_attempt
from bugfix_platform.sdk.analyze import AnalyzeResult
from bugfix_platform.sdk.fix import FixResult
from tests.platform.test_repair_entry import _batch, _declare_commands, _emit_bash, _knowledge, _native_bash


def _pass_platform_checks(monkeypatch) -> None:
    """这些用例测的是 worktree/交付链路，不是语法解析器；强制平台检查通过。"""

    def fake(*_args, **_kwargs):
        return [VerificationRun(command=["syntax"], result="passed", coverage="syntax", exitCode=0)]

    monkeypatch.setattr("bugfix_platform.agents.analyst.attempt.platform_checks", fake)


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    return proc.stdout.decode("utf-8").strip()


def init_repo(repo: Path, path: str, content: str) -> None:
    file = repo / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")
    git(repo, "init")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.test")
    git(repo, "add", "--all")
    git(repo, "commit", "-m", "baseline")


def test_fix_branch_pins_both_agents_and_resume(tmp_path):
    from bugfix_platform.workflow import run_three_agent_workflow
    from tests.helpers import defect_batch_from_hc1

    source, out = tmp_path / "repo", tmp_path / "out"
    init_repo(source, "src/player.ts", "export const version = 'B'")
    base = git(source, "rev-parse", "HEAD")
    git(source, "branch", "release/B")
    (source / "src/player.ts").write_text("export const version = 'A'")
    git(source, "commit", "-am", "A")
    original = git(source, "rev-parse", "HEAD")
    batch = defect_batch_from_hc1()
    from bugfix_platform.agents.cartographer import run_cartographer

    (source / "screen.png").write_bytes(b"fixture")
    skill = source / ".bugfix/skills/local/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Local project rules", encoding="utf-8")
    batch.tickets[0].attachmentRefs = ["screen.png"]

    def investigate(**kwargs):
        assert kwargs["defect_batch"].tickets[0].attachmentRefs == [str(source / "screen.png")]
        return run_cartographer(**kwargs)

    result = run_three_agent_workflow(
        work_dir=source, artifact_dir=out, defect_batch=batch, ticket_ids=[batch.tickets[0].defectId],
        agent2=investigate, project_integrations=True,
        fix_branch="release/B", cartography_mode="heuristic", analyze_mode="heuristic",
        apply_fix=False,
    )
    assert result.ok, result.error
    assert result.artifacts.defect_batch.tickets[0].attachmentRefs == ["screen.png"]
    knowledge = result.artifacts.code_knowledge
    report = result.artifacts.analysis_report
    assert knowledge.repoRoots[0].gitHead == base
    assert knowledge.fixBranch == "release/B"
    assert "local" in knowledge.boundSkills and "local" in report.boundSkills
    assert git(Path(report.batchWorktree), "rev-parse", "HEAD") == base
    assert report.batchBranch.startswith("bugfix/")
    assert git(source, "rev-parse", "HEAD") == original
    git(source, "branch", "-f", "release/B", original)
    resumed = run_analyst(
        work_dir=source, artifact_dir=out, defect_batch=result.artifacts.defect_batch,
        code_knowledge=knowledge, parent_attempt_ids={}, analyze_mode="heuristic", ticket_ids=[],
        project_integrations=True,
    )
    assert "local" in resumed.boundSkills
    assert resumed.batchWorktree == report.batchWorktree
    assert git(Path(resumed.batchWorktree), "rev-parse", "HEAD") == original
    assert "release/B" in resumed.batchWorktreeNote


@pytest.mark.parametrize("branch", ["", "HEAD~1", "missing", "--help", "release/B"])
def test_fix_branch_invalid_or_missing_in_one_repo_stops_before_analysis(tmp_path, branch):
    from bugfix_platform.workflow import run_three_agent_workflow
    from tests.helpers import defect_batch_from_hc1

    for repo in ("one", "two"):
        init_repo(tmp_path / repo, "file", "test")
    git(tmp_path / "one", "branch", "release/B")
    result = run_three_agent_workflow(
        work_dir=tmp_path, artifact_dir=tmp_path / "out", defect_batch=defect_batch_from_hc1(),
        fix_branch=branch, agent2=lambda **kwargs: pytest.fail("unexpected Agent2 call"),
    )
    assert not result.ok and "fix_branch" in result.error
    assert not git(tmp_path / "one", "branch", "--list", "bugfix/*")


@pytest.mark.parametrize("profile,layout", [
    ("device_web", "siblings"),
    ("micro_frontend", "submodule"),
    ("electron_node", "monorepo"),
])
def test_batch_advances_same_file_and_rolls_back_failed_ticket(tmp_path, monkeypatch, profile, layout):
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    def platform_checks(_knowledge, root, *_args, **_kwargs):
        failed = "FAILED" in (root / target).read_text(encoding="utf-8")
        return [VerificationRun(command=["lint"], result="failed" if failed else "passed",
                                coverage="lint", exitCode=int(failed))]

    monkeypatch.setattr("bugfix_platform.agents.analyst.attempt.platform_checks", platform_checks)
    body = "function preview() { return 'BASE'; }\n"
    source = tmp_path / "source"
    if layout == "siblings":
        init_repo(source / "player", "src/a.ts", body)
        init_repo(source / "shared", "config.js", "export const config = 0;\n")
        ticket_repo, roots = "player", ["player", "shared"]
        companion = "shared/config.js"
    elif layout == "submodule":
        init_repo(tmp_path / "remote", "src/a.ts", body)
        init_repo(source, "config.js", "export const config = 0;\n")
        git(source, "-c", "protocol.file.allow=always", "submodule", "add", str(tmp_path / "remote"), "player")
        git(source, "commit", "-am", "Add player submodule")
        ticket_repo, roots = "player", ["."]
        companion = "config.js"
    else:
        init_repo(source, "packages/player/src/a.ts", body)
        (source / "config.js").write_text("export const config = 0;\n", encoding="utf-8")
        (source / ".gitignore").write_text(".bugfix-runs/\n", encoding="utf-8")
        git(source, "add", "config.js", ".gitignore")
        git(source, "commit", "-m", "Add shared config")
        ticket_repo, roots = ".", ["."]
        companion = "config.js"

    relative = "packages/player/src/a.ts" if layout == "monorepo" else "src/a.ts"
    target = (Path(ticket_repo) / relative).as_posix()
    baseline = git(source / ticket_repo, "rev-parse", "HEAD")
    (source / ticket_repo / "local-only.txt").write_text("scratch", encoding="utf-8")
    original_status = {repo: git(source / repo, "status", "--porcelain") for repo in {*roots, ticket_repo}}
    batch_input = _batch().model_dump()
    batch_input["tickets"] = [
        {**batch_input["tickets"][0], "defectId": f"D{i}"} for i in range(1, 4)
    ]
    batch_input["funnel"].update(total=3, strict=3)
    knowledge = _knowledge(source).model_dump()
    knowledge.update(cartographyProfile=profile, repoRoots=[{"path": repo} for repo in roots], defectCodeMatches=[])
    art = source / ".bugfix-runs" / "test" if layout == "monorepo" else tmp_path / "art"
    command = (sys.executable, "-c", "import sys; print('verification failure'); sys.exit(1)")
    skill = _declare_commands(tmp_path, command)
    analyzed = []
    edited = []

    def analyze(req):
        worktree = Path(req.work_dir)
        current = (worktree / target).read_text(encoding="utf-8").strip()
        analyzed.append((req.ticket.defectId, worktree, current))
        return AnalyzeResult(ok=True, source="sdk", session_id=f"analysis-{req.ticket.defectId}", payload={
            **req.routed,
            "outcome": "plan_only",
            "rootCause": {"summary": "preview returns the wrong state", "ruledOut": [], "openQuestions": []},
            "proposedFix": {"summary": "restore preview state", "steps": [], "targetFiles": [target, companion]},
            "localization": {"candidates": [
                {"repoPath": ticket_repo, "path": relative, "why": "preview state", "snippet": current, "source": "grep"},
            ]},
        })

    def fix(req):
        worktree = Path(req.worktree_path)
        assert req.analysis_session_id == (
            None if req.ticket.defectId == "D1" or req.analysis.get("retryFeedback") else f"analysis-{req.ticket.defectId}"
        )
        edited.append(worktree)
        path = worktree / target
        current = path.read_text(encoding="utf-8")
        # Consecutive tickets may change the same function. The edit must see the latest baseline.
        if req.analysis.get("retryFeedback"):
            assert req.ticket.defectId == "D2" and "FAILED" in current
            assert "lint" in req.analysis["retryFeedback"][-1]
            assert "verification failure" not in req.analysis["retryFeedback"][-1]
        else:
            assert req.analysis["localization"]["candidates"][0]["snippet"] == current.strip()
        verification_ids = []
        if req.ticket.defectId == "D1":
            assert "BASE" in current
            path.write_text(current.replace("BASE", "FIRST"), encoding="utf-8")
            (worktree / companion).write_text("export const config = 1;\n", encoding="utf-8")
        elif req.ticket.defectId == "D2":
            assert "FIRST" in current or "FAILED" in current
            path.write_text(current.replace("FIRST", "FAILED"), encoding="utf-8")
            (worktree / companion).write_text("export const config = 99;\n", encoding="utf-8")
            (worktree / ticket_repo / "build").mkdir(exist_ok=True)
            if layout == "siblings":
                (worktree / "scratch.txt").write_text("failed ticket", encoding="utf-8")
            verification_ids.append(_native_bash(req, command))
        else:
            assert "FIRST" in current
            assert " = 1;" in (worktree / companion).read_text(encoding="utf-8")
            assert not (worktree / ticket_repo / "build").exists()
            assert not (worktree / "scratch.txt").exists()
            path.write_text(current.replace("FIRST", "FINAL"), encoding="utf-8")
        return FixResult(ok=True, source="sdk", payload={
            "commitMessage": f"fix: restore preview ({req.ticket.defectId})",
            "verificationToolIds": verification_ids,
            "targetQuote": req.ticket.expected or req.ticket.observed or req.ticket.title,
            "changedLine": path.read_text(encoding="utf-8").strip(),
            "semanticReviewStatus": "passed", "semanticReviewExecuted": True,
            "semanticReview": "preview now returns the intended state",
        })

    options = dict(
        work_dir=source, defect_batch=DefectBatch.model_validate(batch_input),
        code_knowledge=CodeKnowledge.model_validate(knowledge), analyze_fn=analyze, fix_fn=fix,
        apply_fix=True, repair_skill_path=skill, artifact_dir=art,
    )
    report = run_analyst(**options)
    first, failed, last = report.tickets
    profile = report.runtimeProfile
    assert 0 <= profile["agent3SetupSeconds"] <= profile["agent3Seconds"]
    accounted = sum(sum(ticket.phaseSeconds.values()) for ticket in report.tickets)
    for key in ("agent3SetupSeconds", "agent3PersistenceSeconds", "agent3UnattributedSeconds"):
        assert profile[key] >= 0
        accounted += profile[key]
    assert accounted == pytest.approx(profile["agent3Seconds"], abs=0.01)
    for ticket in report.tickets:
        assert {"preparation", "edit setup", "delivery"} <= set(ticket.phaseSeconds)
        assert all(value >= 0 for value in ticket.phaseSeconds.values())
    worktree = Path(report.batchWorktree)
    assert not worktree.is_relative_to(source)
    assert edited == [worktree] * 5
    assert [where for _, where, _ in analyzed] == [source, worktree, worktree]
    assert all("FIRST" in current for _, _, current in analyzed[1:])
    assert first.baselineShas[ticket_repo] == baseline
    assert first.repairShas[ticket_repo] == failed.baselineShas[ticket_repo] == last.baselineShas[ticket_repo]
    assert failed.repairShas is None and failed.verifyStatus == "failed"
    assert failed.outcome == "plan_only"
    assert "FAILED" in Path(failed.diagnosticPatch.path).read_text(encoding="utf-8")
    assert "verification failure" in Path(failed.suggestedVerify.commands[0]["logRef"]).read_text(encoding="utf-8")
    assert load_latest_attempt(art, "D2").patchDelivery == "diagnostic"
    assert set(first.repairShas) == ({".", "player"} if layout == "submodule" else set(roots))
    assert git(worktree / ticket_repo, "rev-parse", "HEAD") == last.repairShas[ticket_repo]
    assert git(worktree / ticket_repo, "rev-parse", "HEAD^") == first.repairShas[ticket_repo]
    assert str(worktree / ticket_repo) != str(source / ticket_repo)
    assert (worktree / ticket_repo / ".git").is_file()
    assert str(report.batchBranch) in git(source / ticket_repo, "worktree", "list", "--porcelain")
    assert git(source / ticket_repo, "rev-parse", "HEAD") == baseline
    assert (source / target).read_text(encoding="utf-8") == body
    assert original_status == {repo: git(source / repo, "status", "--porcelain") for repo in original_status}
    markdown = (art / "analysis-report.md").read_text(encoding="utf-8")
    assert last.repairShas[ticket_repo][:8] in markdown
    assert "已提交修复候选" in markdown and "隔离分支提交" in markdown

    # Resume opens the batch at the most recent commits, including commits from later tickets.
    resume = run_analyst(**{**options, "apply_fix": False, "repair_skill_path": None}, ticket_ids=["D1"], parent_attempt_ids={"D1": first.attemptId})
    assert resume.batchWorktree == report.batchWorktree
    assert resume.tickets[0].baselineShas[ticket_repo] == last.repairShas[ticket_repo]
    assert "FINAL" in analyzed[-1][-1]


def test_tracked_dirty_source_is_preserved_and_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "source"
    init_repo(source, "src/a.ts", "export const state = 0;\n")
    before = git(source, "rev-parse", "HEAD")
    path = source / "src/a.ts"
    path.write_text("export const state = 1;\n", encoding="utf-8")
    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed,
            "outcome": "plan_only",
            "rootCause": {"summary": "state starts at the wrong value"},
            "proposedFix": {"summary": "restore default state", "targetFiles": ["src/a.ts"]},
            "localization": {"candidates": [{"path": "src/a.ts", "snippet": path.read_text().strip()}]},
        })

    def fix(req):
        pytest.fail("Dirty target must be rejected before repair")

    report = run_analyst(work_dir=source, defect_batch=_batch(), code_knowledge=_knowledge(source),
                         analyze_fn=analyze, fix_fn=fix, apply_fix=True, artifact_dir=tmp_path / "art")
    assert "tracked changes" in report.tickets[0].deliveryError
    assert report.batchWorktree is None
    assert git(source, "rev-parse", "HEAD") == before
    assert git(source, "status", "--porcelain") == "M src/a.ts"
    assert "state = 1" in path.read_text(encoding="utf-8")


def test_lazy_worktree_joins_sibling_before_analyzing_shared_target(tmp_path, monkeypatch):
    _pass_platform_checks(monkeypatch)
    from bugfix_platform.agents.analyst.analysis_store import load_analysis_snapshot

    source = tmp_path / "src"
    for repo in ("first", "second", "dirty"):
        init_repo(source / repo, "route.ts", "export const route = 404;\n")
    (source / "dirty" / "route.ts").write_text("export const route = 499;\n", encoding="utf-8")
    data = _batch().model_dump()
    data["tickets"] = [{**data["tickets"][0], "defectId": f"D{i}"} for i in range(1, 4)]
    data["funnel"].update(total=3, strict=3)
    knowledge = _knowledge(source).model_dump()
    knowledge["repoRoots"] = [{"path": repo} for repo in ("first", "second", "dirty")]
    knowledge["defectCodeMatches"] = [
        {"defectId": ticket, "candidates": [{"repoPath": repo, "path": "route.ts"}]}
        for ticket, repo in (("D1", "first"), ("D2", "first"), ("D3", "second"))
    ]
    artifact = tmp_path / "art"
    manifest = artifact / ".bugfix" / "batch-worktree.json"

    analyzed = []

    def analyze(req):
        if req.ticket.defectId == "D1":
            assert not manifest.exists()
            return AnalyzeResult(ok=True, source="sdk", payload={**req.routed, "outcome": "needs_test_env"})
        target = "first" if req.ticket.defectId == "D2" else "second"
        analyzed.append((req.ticket.defectId, Path(req.work_dir)))
        targets = [f"{target}/route.ts"]
        if target == "second":
            targets.append("first/route.ts")
            # 分析把所设预算用尽，改码仍须照常尝试：预算只约束分析链。
            req.turn_budget.charge(18, 19)
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "Status.PENDING selects the wrong route"},
            "proposedFix": {"summary": "return the configured route", "targetFiles": targets},
            "localization": {"candidates": [
                {"repoPath": target, "path": "route.ts", "snippet": "export const route = 404;"},
                {"repoPath": "dirty", "path": "route.ts", "why": "unrelated navigation lead"},
            ]},
        })

    def fix(req):
        tree = Path(req.worktree_path)
        target = "first" if req.ticket.defectId == "D2" else "second"
        assert not (tree / "dirty").exists()
        if target == "second":
            assert "200" in (tree / "first/route.ts").read_text()
        generated = tree / target / "coverage" / "lcov.info"
        generated.parent.mkdir()
        generated.write_text("coverage data", encoding="utf-8")
        (tree / target / "route.ts").write_text("export const route = 200;\n", encoding="utf-8")
        return FixResult(ok=True, source="sdk", payload={
            "targetQuote": req.ticket.expected or req.ticket.observed or req.ticket.title,
            "changedLine": "export const route = 200;",
            "semanticReviewStatus": "passed", "semanticReview": "route now resolves to the intended status",
        })

    report = run_analyst(
        work_dir=source, defect_batch=DefectBatch.model_validate(data),
        code_knowledge=CodeKnowledge.model_validate(knowledge), analyze_fn=analyze, fix_fn=fix,
        apply_fix=True, artifact_dir=artifact, agent3_max_turns=20,
    )
    unfinished, first, second = report.tickets
    assert unfinished.repairShas is None
    assert set(first.baselineShas) == {"first"}
    assert second.repairShas and second.outcome == "patch_ready"
    assert second.rootCause.summary == "Status.PENDING selects the wrong route"
    # Delivered reports list only files changed by this ticket.
    assert second.proposedFix.targetFiles == ["second/route.ts"]
    assert second.actionability["allowed"] is True
    saved = load_latest_attempt(artifact, "D3")
    assert saved is not None and saved.analysisRef is not None
    snapshot = load_analysis_snapshot(artifact, "D3", saved.attemptId)
    assert snapshot.workspaceSnapshot.repoId == report.batchWorktree
    assert snapshot.workspaceSnapshot.contentDigest
    assert first.repairShas["first"] == second.baselineShas["first"]
    assert json.loads(manifest.read_text())["repos"] == ["first", "second"]
    assert "Review the cited behavior" in first.localization.notes
    assert analyzed == [("D2", source), ("D3", Path(report.batchWorktree))]
    assert not (Path(report.batchWorktree) / "second" / "coverage").exists()


@pytest.mark.parametrize("fix_branch", [None, "origin/release/B"])
def test_line_endings_alone_do_not_block_repair(tmp_path, monkeypatch, fix_branch):
    from bugfix_platform.agents.analyst.batch_worktree import BatchWorktree

    _pass_platform_checks(monkeypatch)
    source = tmp_path / "src"
    repo = source / "app"
    repo.mkdir(parents=True)
    # Git for Windows 默认 autocrlf=true：worktree 检出成 CRLF，源仓工作副本仍是 LF，git status 是干净的。
    (repo / "route.ts").write_bytes(b"export const route = 404;\nexport const other = 1;\n")
    git(repo, "init")
    git(repo, "config", "core.autocrlf", "true")
    git(repo, "config", "user.name", "Fixture")
    git(repo, "config", "user.email", "fixture@example.test")
    git(repo, "add", "--all")
    git(repo, "commit", "-m", "baseline")
    assert git(repo, "status", "--porcelain") == ""
    knowledge = _knowledge(source).model_dump()
    knowledge["repoRoots"] = [{"path": "app"}]
    knowledge["defectCodeMatches"] = [{"defectId": "D1", "candidates": [{"repoPath": "app", "path": "route.ts"}]}]
    baseline = git(repo, "rev-parse", "HEAD")
    if fix_branch:
        git(repo, "update-ref", "refs/remotes/origin/release/B", baseline)
        (repo / "route.ts").write_text("export const route = 403;\n")
        git(repo, "commit", "-am", "local A")
        git(repo, "branch", "release/B")
        knowledge["fixBranch"] = fix_branch
        BatchWorktree.open(
            source, tmp_path / "art", CodeKnowledge.model_validate(knowledge).repoRoots,
            create=True, resume=False, fix_branch=fix_branch,
        )

    ready_checks = []
    check_ready = BatchWorktree.check_ready

    def counted_ready(batch):
        ready_checks.append(batch.root)
        return check_ready(batch)

    monkeypatch.setattr(BatchWorktree, "check_ready", counted_ready)

    def analyze(req):
        ready_checks.clear()  # Count checks between analysis and the first edit only.
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "route is hard-coded to 404"},
            "proposedFix": {"summary": "return 200", "targetFiles": ["app/route.ts"]},
            "localization": {"candidates": [
                {"repoPath": "app", "path": "route.ts", "snippet": "export const route = 404;"},
            ]},
        })

    def fix(req):
        assert ready_checks == [Path(req.worktree_path)]
        target = Path(req.worktree_path) / "app" / "route.ts"
        assert b"\r\n" in target.read_bytes()
        target.write_bytes(target.read_bytes().replace(b"404", b"200"))
        return FixResult(ok=True, source="sdk", payload={
            "targetQuote": req.ticket.expected or req.ticket.observed or req.ticket.title,
            "changedLine": "export const route = 200;",
            "semanticReviewStatus": "passed", "semanticReview": "route now returns 200",
        })

    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=CodeKnowledge.model_validate(knowledge),
        analyze_fn=analyze, fix_fn=fix, apply_fix=True, artifact_dir=tmp_path / "art",
    )
    ticket = report.tickets[0]
    assert ticket.deliveryError is None
    assert ticket.outcome == "patch_ready"
    assert ticket.repairShas and set(ticket.repairShas) == {"app"}
    assert git(Path(report.batchWorktree) / "app", "rev-parse", "HEAD^") == baseline
    if fix_branch:
        assert "403" in (repo / "route.ts").read_text()


def test_content_change_still_counts_as_a_changed_baseline(tmp_path):
    from bugfix_platform.agents.analyst.attempt import _changed_checkout_input

    analyzed, checkout = tmp_path / "a", tmp_path / "b"
    for root, body in ((analyzed, b"one\ntwo\n"), (checkout, b"one\r\ntwo\r\n")):
        (root / "x").mkdir(parents=True)
        (root / "x" / "f.js").write_bytes(body)
    (analyzed / "x" / "g.js").write_bytes(b"same\n")
    (checkout / "x" / "g.js").write_bytes(b"changed\n")
    (analyzed / "x" / "only.js").write_bytes(b"new\n")

    assert _changed_checkout_input(analyzed, checkout, (Path("x/f.js"),)) is None
    assert _changed_checkout_input(analyzed, checkout, (Path("x/f.js"), Path("x/g.js"))) == Path("x/g.js")
    assert _changed_checkout_input(analyzed, checkout, (Path("x/only.js"),)) == Path("x/only.js")


def test_uninitialized_unselected_submodule_is_not_mounted(tmp_path):
    from bugfix_contracts.code_knowledge import RepoRoot
    from bugfix_platform.agents.analyst.batch_worktree import BatchWorktree

    source, remote = tmp_path / "source", tmp_path / "remote"
    init_repo(source, "route.ts", "export const route = 404;\n")
    init_repo(remote, "index.ts", "export const component = 0;\n")
    git(source, "-c", "protocol.file.allow=always", "submodule", "add", str(remote), "unused")
    git(source, "commit", "-am", "Add unrelated submodule")
    git(source, "submodule", "deinit", "--force", "unused")
    batch = BatchWorktree.open(
        source, tmp_path / "art", [RepoRoot(path=".")], create=True, resume=False,
        targets=(Path("route.ts"),),
    )
    assert batch.repos == (Path("."),)
    assert not (batch.root / "unused" / ".git").exists()
    assert batch.check_ready()["."] == git(source, "rev-parse", "HEAD")


@pytest.mark.parametrize("choose_to_run", [True, False])
def test_plan_only_can_run_declared_skill_command_in_source(tmp_path, monkeypatch, choose_to_run):
    import claude_agent_sdk as sdk

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "source"
    body = "function preview() { return; }\n"
    init_repo(source, "src/a.ts", body)
    head = git(source, "rev-parse", "HEAD")
    worktrees = git(source, "worktree", "list", "--porcelain")
    command = (sys.executable, "-c", "from pathlib import Path; Path('probe.txt').write_text('observed'); print('probe ran')")
    skill = _declare_commands(tmp_path, command)
    artifact = tmp_path / "artifacts"
    async def query(*, prompt, options):
        assert Path(options.cwd) == source
        assert {"Bash", "Skill"} <= set(options.allowed_tools)
        assert {"Edit", "Write"} <= set(options.disallowed_tools)
        assert "Bash" not in options.disallowed_tools
        if choose_to_run:
            from bugfix_platform.sdk.skill_session import SkillShellChecks

            checks = next(
                hook.__self__ for matcher in options.hooks["PreToolUse"]
                for hook in matcher.hooks if isinstance(getattr(hook, "__self__", None), SkillShellChecks)
            )
            identifier = await _emit_bash(checks, command)
            assert checks.receipts[identifier].result == "passed"
        payload = {
            "outcome": "plan_only",
            "rootCause": {"summary": "preview returns too soon", "claims": [], "questions": []},
            "proposedFix": {"summary": "restore preview state", "targetFiles": ["src/a.ts"]},
            "localization": {"candidates": [{
                "repoPath": ".", "path": "src/a.ts", "snippet": body.strip(),
                "why": "preview returns too soon", "source": "grep",
            }]},
        }
        yield sdk.ResultMessage(
            subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
            num_turns=1, session_id="analysis", result=json.dumps(payload), structured_output=payload,
        )

    monkeypatch.setattr(sdk, "query", query)
    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=_knowledge(source),
        apply_fix=False, repair_skill_path=skill, artifact_dir=artifact,
    )
    ticket = report.tickets[0]
    assert ticket.outcome == "plan_only" and ticket.patch is None and ticket.verifyStatus == "skipped"
    assert report.batchWorktree is None
    assert git(source, "worktree", "list", "--porcelain") == worktrees
    assert git(source, "rev-parse", "HEAD") == head
    assert (source / "probe.txt").is_file() == choose_to_run
    if choose_to_run:
        recorded = ticket.suggestedVerify.commands[0]
        assert Path(recorded["cwd"]) == source
        assert recorded["exitCode"] == 0 and recorded["candidateDigest"] is None
        assert "probe ran" in Path(recorded["logRef"]).read_text(encoding="utf-8")
        assert load_latest_attempt(artifact, "D1").checks[0].logRef == recorded["logRef"]
    else:
        assert not ticket.suggestedVerify.commands


def test_branch_name_is_readable_and_unique():
    """单票场景的分支名要能看出是哪张票、哪类问题。"""
    from bugfix_platform.agents.analyst.batch_worktree import branch_slug, describe_branch

    assert describe_branch("BGCM2026102909060", "i18n") == "bugfix/BGCM2026102909060-i18n"
    assert describe_branch("BGCM2026102909060") == "bugfix/BGCM2026102909060"
    assert describe_branch("BGCM2026102909060", "ui_layout") == "bugfix/BGCM2026102909060-ui-layout"
    assert describe_branch("BGCM2026102909060", "i18n", "") == "bugfix/BGCM2026102909060-i18n"
    # 票号保留大小写，描述转小写
    assert "BGCM" in describe_branch("BGCM2026102909060", "I18N")
    assert branch_slug("HVT FollowCloselDet") == "hvt-followcloseldet"


def test_batch_branch_names_the_batch_not_the_first_ticket():
    """批次只建一个分支，名字必须反映「这一批」而不是恰好排第一的那张票。

    实测踩过：10 票批次用首票 ``BGCM2026102908209`` 命名，而那张恰好是
    plan_only 未产出，分支里看不出实际修了哪几张票。
    """
    from datetime import datetime, timezone

    from bugfix_platform.agents.analyst.batch_worktree import batch_branch

    when = datetime(2026, 12, 2, tzinfo=timezone.utc)
    name = batch_branch("PJ01PM20260711040", 10, now=when)
    assert name == "bugfix/batch-pj01pm20260711040-10tickets-20261202"
    assert "BGCM" not in name, "批次名不该固定成某张票的号"
    # 单票与空产品线都要可用
    assert batch_branch("", 1, now=when) == "bugfix/batch-1tickets-20261202"
    assert batch_branch("line", 0, now=when).endswith("-1tickets-20261202")


@pytest.mark.parametrize("optional", [False, True, "independent"])
def test_batch_continues_after_new_repo_join_failure(tmp_path, monkeypatch, optional):
    """新仓已有批次分支时当前票 plan_only，下一票只碰健康仓仍继续。"""
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    monkeypatch.setattr(
        "bugfix_platform.agents.analyst.attempt.validate_edit_decision",
        lambda _ctx, _decision: [],
    )
    source = tmp_path / "src"
    init_repo(source / "healthy", "route.ts", "export const route = 404;\n")
    init_repo(source / "blocked", "route.ts", "export const route = 500;\n")
    (source / "healthy" / "other.ts").write_text("export const route = 404;\n")
    git(source / "healthy", "add", "other.ts")
    git(source / "healthy", "commit", "-m", "independent target")
    data = _batch().model_dump()
    data["tickets"] = [{**data["tickets"][0], "defectId": f"D{i}"} for i in range(1, 4)]
    data["funnel"].update(total=3, strict=3)
    knowledge = _knowledge(source).model_dump()
    knowledge["repoRoots"] = [{"path": name} for name in ("healthy", "blocked")]
    knowledge["defectCodeMatches"] = [
        {"defectId": ticket, "candidates": [{"repoPath": repo, "path": "route.ts"}]}
        for ticket, repo in (("D1", "healthy"), ("D2", "blocked"), ("D3", "healthy"))
    ]
    artifact = tmp_path / "art"
    fixes = []

    def analyze(req):
        target = "healthy" if optional or req.ticket.defectId != "D2" else "blocked"
        file = "other.ts" if optional == "independent" and req.ticket.defectId == "D2" else "route.ts"
        return AnalyzeResult(ok=True, source="sdk", session_id=f"s-{req.ticket.defectId}", payload={
            **req.routed,
            "outcome": "plan_only",
            "rootCause": {"summary": "wrong route"},
            "proposedFix": {"summary": "fix route", "targetFiles": [f"{target}/{file}"]},
            "localization": {"candidates": [
                {"repoPath": target, "path": file,
                 "snippet": (Path(req.work_dir) / target / file).read_text(encoding="utf-8").strip(),
                 "why": "route state", "source": "grep"},
            ]},
        })

    def fix(req):
        fixes.append(req.ticket.defectId)
        tree = Path(req.worktree_path)
        if req.ticket.defectId == "D1":
            (tree / "healthy" / "route.ts").write_text("export const route = 200;\n", encoding="utf-8")
        elif req.ticket.defectId == "D2":
            (tree / "healthy/other.ts").write_text("export const route = 200;\n")
        elif req.ticket.defectId == "D3":
            (tree / "healthy" / "route.ts").write_text("export const route = 201;\n", encoding="utf-8")
        return FixResult(ok=True, source="sdk", payload={
            "commitMessage": f"fix: {req.ticket.defectId}",
            "targetQuote": req.ticket.expected or req.ticket.observed or req.ticket.title,
            "changedLine": "export const route = 201;" if req.ticket.defectId == "D3" else "export const route = 200;",
            "semanticReviewStatus": "passed", "semanticReview": "ok",
        })

    foreign_holder: dict[str, str] = {}

    def fix_with_foreign(req):
        if req.ticket.defectId == "D1":
            manifest = artifact / ".bugfix" / "batch-worktree.json"
            branch = json.loads(manifest.read_text(encoding="utf-8"))["branch"]
            git(source / "blocked", "branch", branch)
            git(source / "blocked", "checkout", branch)
            (source / "blocked" / "foreign.ts").write_text("x\n", encoding="utf-8")
            git(source / "blocked", "add", "--all")
            git(source / "blocked", "commit", "-m", "foreign")
            foreign_holder["sha"] = git(source / "blocked", "rev-parse", f"refs/heads/{branch}")
            git(source / "blocked", "checkout", "-")
        return fix(req)

    report = run_analyst(
        work_dir=source, defect_batch=DefectBatch.model_validate(data),
        code_knowledge=CodeKnowledge.model_validate(knowledge),
        analyze_fn=analyze, fix_fn=fix_with_foreign, apply_fix=True, artifact_dir=artifact,
    )
    _first, blocked, _third = report.tickets
    batch_branch = report.batchBranch
    assert git(source / "blocked", "rev-parse", f"refs/heads/{batch_branch}") == foreign_holder["sha"]
    if optional == "independent":
        assert blocked.outcome == "patch_ready" and blocked.repairShas
        assert fixes == ["D1", "D2", "D3"]
        return
    assert blocked.outcome == "plan_only" and blocked.repairShas is None
    join_reason = blocked.deliveryError or (blocked.actionability or {}).get("reason", "")
    # Even if the failed repository is optional, the first ticket changed this target.
    assert ("baseline differs" if optional else "already exists") in join_reason
    assert fixes == ["D1", "D3"]


def test_branch_collision_appends_sequence(tmp_path):
    from bugfix_platform.agents.analyst.batch_worktree import _unique_branch

    repo = tmp_path / "repo"
    init_repo(repo, "src/a.ts", "export const a = 1;\n")
    base = "bugfix/BGCM2026102909060-i18n"
    assert _unique_branch((repo,), base) == base
    git(repo, "branch", base)
    assert _unique_branch((repo,), base) == f"{base}-2"
    git(repo, "branch", f"{base}-2")
    assert _unique_branch((repo,), base) == f"{base}-3"


def test_submodule_checked_out_at_another_commit_is_refused(tmp_path):
    """父仓 gitlink 决定 worktree 检出哪个提交；源仓检出在别处时必须拒绝，而不是白跑一轮。"""
    from bugfix_contracts.code_knowledge import RepoRoot
    from bugfix_platform.agents.analyst.batch_worktree import BatchWorktree

    source, remote = tmp_path / "source", tmp_path / "remote"
    init_repo(source, "route.ts", "export const route = 404;\n")
    init_repo(remote, "index.ts", "export const component = 0;\n")
    git(source, "-c", "protocol.file.allow=always", "submodule", "add", str(remote), "player")
    git(source, "commit", "-am", "Add player submodule")
    (source / "player" / "index.ts").write_text("export const component = 1;\n", encoding="utf-8")
    git(source / "player", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
        "commit", "-am", "drift")

    with pytest.raises(ValueError, match="checked out at"):
        BatchWorktree.open(source, tmp_path / "art", [RepoRoot(path=".")], create=True,
                           resume=False, targets=(Path("player/index.ts"),))

    assert git(source, "worktree", "list", "--porcelain").count("worktree ") == 1


def test_cross_repo_change_is_flagged_for_manual_contract_review(tmp_path):
    """多仓联动的票：各仓检查独立执行，跨仓契约平台验证不了，报告里要写明。"""
    from bugfix_contracts.code_knowledge import RepoRoot
    from bugfix_contracts.repair import AttemptRecord, REPAIR_SCHEMA_VERSION
    from bugfix_platform.agents.analyst.attempt import _deliver_batch_ticket
    from bugfix_platform.agents.analyst.batch_worktree import BatchWorktree

    source = tmp_path / "source"
    init_repo(source / "client", "src/a.ts", "export const a = 1;\n")
    init_repo(source / "service", "src/b.ts", "export const b = 1;\n")
    batch = BatchWorktree.open(
        source, tmp_path / "art", [RepoRoot(path="client"), RepoRoot(path="service")],
        create=True, resume=False, targets=(Path("client/src/a.ts"), Path("service/src/b.ts")),
    )
    bases = batch.heads()
    (batch.root / "client" / "src" / "a.ts").write_text("export const a = 2;\n", encoding="utf-8")
    (batch.root / "service" / "src" / "b.ts").write_text("export const b = 2;\n", encoding="utf-8")
    attempt = AttemptRecord(schemaVersion=REPAIR_SCHEMA_VERSION, attemptId="a1", defectId="D1",
                            execution="completed", resolution="analysis_only")

    _, entry = _deliver_batch_ticket(
        batch, bases, None, attempt, {"suggestedVerify": {"steps": ["existing"]}},
    )

    steps = entry["suggestedVerify"]["steps"]
    assert steps[0] == "existing"
    assert any("跨 2 个仓" in step and "client" in step and "service" in step for step in steps)


@pytest.mark.parametrize("owner,dependency", [("src/Video", "src/Portal"), (".", "src/ANPR")])
def test_submodule_handoff_reads_previous_repair_and_new_dependency(tmp_path, monkeypatch, owner, dependency):
    """A new candidate repository must not switch the entire ticket back to source."""
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    _pass_platform_checks(monkeypatch)
    source = tmp_path / "src"
    baseline = "export const route = 404;"
    init_repo(source, "route.ts", baseline + "\n")
    for module in ("src/Video", dependency):
        remote = tmp_path / Path(module).name
        init_repo(remote, "route.ts", baseline + "\n")
        git(source, "-c", "protocol.file.allow=always", "submodule", "add", str(remote), module)
    git(source, "commit", "-am", "add submodules")
    target = (Path(owner) / "route.ts").as_posix()
    data = _batch().model_dump()
    data["tickets"] = [{**data["tickets"][0], "defectId": ticket} for ticket in ("D1", "D2")]
    data["funnel"].update(total=2, strict=2)
    knowledge = _knowledge(source).model_dump()
    shared = {"repoPath": owner, "path": "route.ts"}
    knowledge.update(cartographyProfile="micro_frontend", repoRoots=[{"path": "."}], defectCodeMatches=[
        {"defectId": "D1", "candidates": [shared]},
        {"defectId": "D2", "candidates": [shared, {"path": dependency + "/route.ts"}]},
    ])
    observed = []
    edits = []

    def analyze(req):
        root = Path(req.work_dir)
        current = (root / target).read_text().strip()
        observed.append((root, current, (root / dependency / "route.ts").is_file()))
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "preview returns the wrong route"},
            "proposedFix": {"summary": "restore route", "targetFiles": [target]},
            "localization": {"candidates": [{**shared, "snippet": current, "why": "route state", "source": "grep"}]},
        })

    def fix(req):
        tree = Path(req.worktree_path)
        edits.append((tree, (tree / dependency / "route.ts").is_file()))
        changed = baseline.replace("404", "200" if req.ticket.defectId == "D1" else "201")
        (tree / target).write_text(changed + "\n")
        return FixResult(ok=True, source="sdk", payload={
            "commitMessage": f"fix: {req.ticket.defectId}", "changedLine": changed,
            "targetQuote": req.ticket.expected or req.ticket.observed or req.ticket.title,
            "semanticReviewStatus": "passed", "semanticReview": "preview now returns the intended route",
        })

    report = run_analyst(
        work_dir=source, defect_batch=DefectBatch.model_validate(data),
        code_knowledge=CodeKnowledge.model_validate(knowledge), analyze_fn=analyze, fix_fn=fix,
        apply_fix=True, artifact_dir=tmp_path / "art",
    )
    root = Path(report.batchWorktree)
    assert observed == [(source, baseline, True), (root, baseline.replace("404", "200"), True)]
    assert edits == [(root, False), (root, True)]
    first, second = report.tickets
    assert first.repairShas[owner] == second.baselineShas[owner]
    assert set(second.baselineShas) == {".", owner, dependency}
    assert second.repairShas and second.outcome == "patch_ready"
    assert (source / target).read_text().strip() == baseline


def test_missing_inputs_include_verified_quotes_and_ignore_untrusted_paths(tmp_path):
    from bugfix_contracts.code_knowledge import DefectCodeMatch
    from bugfix_platform.agents.analyst.attempt import _missing_inputs

    source, root = tmp_path / "src", tmp_path / "tree"
    (source / "app").mkdir(parents=True)
    root.mkdir()
    (tmp_path / "outside.ts").touch()
    (root / "present.ts").touch()
    (source / "present.ts").touch()
    (source / "app/dep.ts").touch()
    (source / "other.ts").touch()
    match = DefectCodeMatch.model_validate({
        "defectId": "D1",
        "candidates": [{"path": path} for path in ("present.ts", "../outside.ts", "missing.ts")],
        "facts": [
            {"claim": "dependency", "validity": "reference_verified",
             "reference": {"repoId": "app", "path": "dep.ts", "snippet": "export default 1;"}},
            {"claim": "unconfirmed", "reference": {"repoId": ".", "path": "other.ts"}},
        ],
    })
    assert _missing_inputs(source, root, match) == (Path("app/dep.ts"),)
