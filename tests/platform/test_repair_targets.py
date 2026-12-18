"""Workspace-relative repair targets and repository-relative evidence."""

from pathlib import Path
from textwrap import dedent

import pytest

from bugfix_contracts import CodeKnowledge
from bugfix_platform.agents.analyst import run_analyst
from bugfix_platform.agents.analyst.attempt import _repair_targets
from bugfix_platform.sdk.analyze import AnalyzeResult, _merge_with_routed
from bugfix_platform.sdk.fix import FixResult
from tests.platform.test_batch_worktree import _pass_platform_checks, init_repo
from tests.platform.test_repair_entry import _batch, _knowledge

REPOS = (Path("desktop"), Path("web"))
FILE = "app/audio/index.js"


def _entry(*owners, target=FILE):
    return {
        "outcome": "plan_only",
        "proposedFix": {"summary": "restore subscription", "targetFiles": [target]},
        "localization": {"candidates": [{"repoPath": repo, "path": FILE} for repo in owners]},
    }


def test_reindented_quote_keeps_owner_and_reaches_isolated_commit(tmp_path, monkeypatch):
    """09709: both repos have the file, but only one owns the upstream reference."""
    _pass_platform_checks(monkeypatch)
    monkeypatch.setenv("BUGFIX_WORKTREE_ROOT", str(tmp_path / "bt"))
    source = tmp_path / "source"
    body = "    function subscribeRealtimeVolume() {\n      return false;\n    }"
    for repo in REPOS:
        init_repo(source / repo, FILE, body + "\n")
    knowledge = _knowledge(source).model_dump()
    knowledge.update(repoRoots=[{"path": p.as_posix()} for p in REPOS], defectCodeMatches=[])
    reference = {"evidenceId": "a2:audio", "repoPath": "web", "path": FILE,
                 "snippet": body, "claim": "subscription always fails"}
    seen = []

    def analyze(req):
        raw = _entry()
        raw["rootCause"] = {"summary": "subscribeRealtimeVolume always returns false"}
        raw["localization"]["candidates"] = [{
            "evidenceId": "a2:audio", "path": FILE, "snippet": dedent(body),
        }]
        payload = _merge_with_routed(req.routed, raw, work_dir=req.work_dir, apply_fix=True,
                                     upstream={"a2:audio": reference}, repo_paths=req.repo_paths)
        seen.append(payload["localization"]["candidates"][0].copy())
        return AnalyzeResult(ok=True, source="sdk", payload=payload)

    def fix(req):
        seen.append(req.analysis["proposedFix"]["targetFiles"])
        (Path(req.worktree_path) / "web" / FILE).write_text(body.replace("false", "true") + "\n", encoding="utf-8")
        return FixResult(ok=True, source="sdk", payload={
            "commitMessage": "fix: subscribe", "semanticReviewStatus": "passed",
            "semanticReview": "subscription returns true", "changedLine": "return true;",
            "targetQuote": req.ticket.expected or req.ticket.observed or req.ticket.title,
        })

    report = run_analyst(work_dir=source, defect_batch=_batch(), code_knowledge=CodeKnowledge.model_validate(knowledge),
                         analyze_fn=analyze, fix_fn=fix, apply_fix=True, artifact_dir=tmp_path / "art")
    assert seen[0]["repoPath"] == "web" and "evidenceId" not in seen[0]
    assert seen[0].get("snippetSource") != "verified_agent2"
    assert seen[1:] == [["web/" + FILE]]
    assert set(report.tickets[0].repairShas or {}) == {"web"}
    assert all((source / repo / FILE).read_text(encoding="utf-8").strip() == body.strip() for repo in REPOS)


def test_missing_owner_only_recovers_a_unique_selected_file(tmp_path):
    for repo in ("web", "ignored"):
        file = tmp_path / repo / FILE
        file.parent.mkdir(parents=True)
        file.touch()
    (tmp_path / "desktop").mkdir()
    raw = _entry(".")
    raw["localization"]["candidates"][0].pop("repoPath")
    merged = _merge_with_routed({}, raw, work_dir=str(tmp_path), repo_paths=REPOS)
    assert merged["localization"]["candidates"][0]["repoPath"] == "web"
    assert _repair_targets(_entry(), tmp_path, tmp_path, REPOS) == (Path("web") / FILE,)
    duplicate = tmp_path / "desktop" / FILE
    duplicate.parent.mkdir(parents=True)
    duplicate.touch()
    assert _merge_with_routed({}, raw, work_dir=str(tmp_path), repo_paths=REPOS)["outcome"] == "unlocalized"
    for owners in [(), ("desktop", "web"), ("web", "desktop")]:
        with pytest.raises(ValueError, match="Ambiguous"):
            _repair_targets(_entry(*owners), tmp_path, tmp_path, REPOS)
    web = Path("web") / FILE
    assert _repair_targets(_entry("desktop", "web"), tmp_path, tmp_path, REPOS, (web,)) == (web,)
    explicit = _entry("desktop", "web", target="web/" + FILE)
    assert _repair_targets(explicit, tmp_path, tmp_path, REPOS) == (Path("web") / FILE,)


@pytest.mark.parametrize("name", ["../web/a.js", "web/../desktop/a.js", "/outside", "C:\\outside",
                                  "ignored/new.js", "new.js"])
def test_invalid_or_unowned_target_blocks_the_whole_ticket(tmp_path, name):
    entry = _entry(target="web/new.js")
    assert _repair_targets(entry, tmp_path, tmp_path, REPOS) == (Path("web/new.js"),)
    entry["proposedFix"]["targetFiles"].append(name)
    with pytest.raises(ValueError):
        _repair_targets(entry, tmp_path, tmp_path, REPOS)


def test_nested_module_owner_and_single_repo_new_file(tmp_path):
    assert _repair_targets(_entry("src/video"), tmp_path, tmp_path, (Path("."),)) == (Path("src/video") / FILE,)
    assert _repair_targets(_entry(target="new.js"), tmp_path, tmp_path, (Path("."),)) == (Path("new.js"),)


def test_partial_checkout_cannot_hide_second_owner(tmp_path):
    source, checkout = tmp_path / "source", tmp_path / "checkout"
    for base, repo in [(source, "web"), (source, "desktop"), (checkout, "web")]:
        path = base / repo / FILE
        path.parent.mkdir(parents=True)
        path.touch()
    with pytest.raises(ValueError, match="Ambiguous"):
        _repair_targets(_entry(), checkout, source, REPOS)
    payload = _merge_with_routed({}, _entry("."), work_dir=str(checkout), repo_paths=REPOS)
    assert payload["outcome"] == "unlocalized"
