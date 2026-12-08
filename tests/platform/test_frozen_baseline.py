"""冻结基线清单的记录与校验。

这些用例针对真实 git 仓（临时目录），因为要防的错误正是"哈希记错了、子模块漂了、
工作区脏了却报通过"——用替身证明不了。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals"))

import frozen_baseline as fb  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture()
def git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """一个带两次提交的临时仓：A 是"基线"，B 在基线之上只改工具文件。"""
    for name, value in {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    }.items():
        monkeypatch.setenv(name, value)

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "app.js").write_text("const a = 1;\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


@pytest.fixture()
def repo_with_tool_commit(git_repo: Path) -> tuple[Path, str]:
    """在基线之上追加一个只改 .codegraph/ 的提交，返回 (repo, baseSha)。"""
    base = _git(git_repo, "rev-parse", "HEAD")
    (git_repo / ".codegraph").mkdir()
    (git_repo / ".codegraph" / ".gitignore").write_text("index/\n", encoding="utf-8")
    _git(git_repo, "add", "-A")
    _git(git_repo, "commit", "-q", "-m", "chore(codegraph): 更新忽略模板")
    return git_repo, base


def _spec(base: str, path: str = "repo") -> dict:
    return {
        "profile": "micro_frontend",
        "path": path,
        "branch": "main",
        "baseCommit": base,
        "defectWindow": {"earliest": "2026-09-16T11:22:32+08:00",
                         "latest": "2026-09-18T11:53:53+08:00"},
        "tickets": 1,
        "allowedExtraCommits": ["chore(codegraph): 更新忽略模板"],
    }


def _manifest(entry: dict, root: Path) -> dict:
    return {"reposRoot": root.as_posix(), "business": {"hct": entry}, "platform": {}}


def test_tool_only_commit_above_base_is_accepted(repo_with_tool_commit, tmp_path):
    repo, base = repo_with_tool_commit
    entry = fb._business_entry(tmp_path, "hct", _spec(base))

    assert entry["baseCommit"] == base
    assert entry["businessDiffVsBase"] == [".codegraph/.gitignore"]
    assert entry["nonToolDiffVsBase"] == []
    assert entry["commitsAboveBase"] == ["chore(codegraph): 更新忽略模板"]
    assert fb.compare(_manifest(entry, tmp_path), tmp_path) == []


def test_business_change_above_base_is_rejected(repo_with_tool_commit, tmp_path):
    """基线之上出现业务代码改动就失败：这正是"忘了回退"的症状。"""
    repo, base = repo_with_tool_commit
    (repo / "app.js").write_text("const a = 2;\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fix: 改了业务代码")

    entry = fb._business_entry(tmp_path, "hct", _spec(base))
    assert entry["nonToolDiffVsBase"] == ["app.js"]

    problems = fb.compare(_manifest(entry, tmp_path), tmp_path)
    assert any("业务代码改动" in item for item in problems)


def test_head_drift_is_detected(repo_with_tool_commit, tmp_path):
    repo, base = repo_with_tool_commit
    entry = fb._business_entry(tmp_path, "hct", _spec(base))
    frozen_head = entry["head"]

    (repo / "other.js").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "later")

    problems = fb.compare(_manifest(entry, tmp_path), tmp_path)
    assert any("!= 冻结值" in item for item in problems)
    assert _git(repo, "rev-parse", "HEAD") != frozen_head


def test_dirty_worktree_is_reported_except_codegraph(git_repo, tmp_path):
    base = _git(git_repo, "rev-parse", "HEAD")
    (git_repo / ".codegraph").mkdir()
    (git_repo / "app.js").write_text("dirty\n", encoding="utf-8")

    entry = fb._business_entry(tmp_path, "hct", _spec(base))
    assert entry["worktreeDirty"] == [" M app.js"], entry["worktreeDirty"]

    # 录进去了不等于放行：未提交的业务改动无法用 commit 复现，必须报错。
    problems = fb.compare(_manifest(entry, tmp_path), tmp_path)
    assert any("工作区不干净" in item for item in problems)


def test_codegraph_directory_is_not_counted_as_dirty(git_repo):
    (git_repo / ".codegraph").mkdir()
    assert fb._dirty(git_repo) == []


def test_submodule_gitlink_mismatch_is_detected(tmp_path, monkeypatch):
    """子模块记录值与检出值不一致必须报错——20 个指针偏移就是这样漏掉的。"""
    fake = {"src/HCBVideo": "a" * 40}
    entry = {
        "name": "hct", "path": (tmp_path / "repo").as_posix(),
        "baseCommit": "b" * 40, "head": "c" * 40,
        "businessDiffVsBase": [], "nonToolDiffVsBase": [],
        "worktreeDirty": [],
        "submodules": [{"path": "src/HCBVideo", "gitlink": fake["src/HCBVideo"],
                        "checkedOut": "d" * 40, "codeDate": None}],
    }
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
    monkeypatch.setattr(fb, "_run", lambda cwd, *a: "c" * 40 if a[:2] == ("rev-parse", "HEAD") else "")
    monkeypatch.setattr(fb, "_checked_out", lambda cwd, path: "d" * 40)

    problems = fb.compare(_manifest(entry, tmp_path), tmp_path)
    assert any("子模块检出" in item or "检出 " in item for item in problems)


def test_model_env_falls_back_to_claude_settings(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"env": {"ANTHROPIC_MODEL": "EB-DeepSeek-Flash"}}),
                        encoding="utf-8")
    monkeypatch.setattr(fb, "CLAUDE_SETTINGS", settings)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SUBAGENT_MODEL", raising=False)

    values = fb._model_env()
    assert values["ANTHROPIC_MODEL"]["value"] == "EB-DeepSeek-Flash"
    assert values["ANTHROPIC_MODEL"]["source"] == str(settings)
    assert values["CLAUDE_CODE_SUBAGENT_MODEL"]["source"] == "unset"


def test_process_env_wins_over_settings(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"env": {"ANTHROPIC_MODEL": "settings-model"}}),
                        encoding="utf-8")
    monkeypatch.setattr(fb, "CLAUDE_SETTINGS", settings)
    monkeypatch.setenv("ANTHROPIC_MODEL", "env-model")

    values = fb._model_env()
    assert values["ANTHROPIC_MODEL"] == {"value": "env-model", "source": "process-env"}


def test_archived_model_reads_the_baseline_zip(tmp_path):
    """已跑基线的模型只能从归档包读，不能靠记忆写死。"""
    import zipfile

    docs = tmp_path / "docs" / "baseline-runs"
    docs.mkdir(parents=True)
    with zipfile.ZipFile(docs / "20261207-01-sdk-baseline.zip", "w") as bundle:
        bundle.writestr("hct/analysis-report.json",
                        json.dumps({"runtimeProfile": {"modelId": "EB-Minimax-M4"}}))
        bundle.writestr("led/analysis-report.json",
                        json.dumps({"runtimeProfile": {"modelId": "EB-Minimax-M4"}}))

    assert fb._archived_model(tmp_path) == "EB-Minimax-M4"


def test_missing_zip_yields_none(tmp_path):
    assert fb._archived_model(tmp_path) is None


def test_verify_returns_nonzero_on_drift(repo_with_tool_commit, tmp_path):
    repo, base = repo_with_tool_commit
    entry = fb._business_entry(tmp_path, "hct", _spec(base))
    manifest_path = tmp_path / "frozen.json"
    manifest_path.write_text(
        json.dumps(_manifest(entry, tmp_path), ensure_ascii=False), encoding="utf-8")

    assert fb.verify(manifest_path, tmp_path) == 0

    (repo / "app.js").write_text("drift\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "drift")
    assert fb.verify(manifest_path, tmp_path) == 1


def test_released_repo_stops_being_verified(tmp_path):
    """放回给用户的仓不再冻结：不校验，但记录保留、verify 明确报出来。"""
    import json

    from evals.frozen_baseline import compare, main

    repos = tmp_path / "repos"
    repo = repos / "hct"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "a.ts").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    head = _git(repo, "rev-parse", "HEAD").strip()

    manifest = {
        "reposRoot": repos.as_posix(),
        "business": {
            "hct": {"name": "hct", "path": repo.as_posix(), "head": head, "baseCommit": head,
                    "submodules": [], "businessDiffVsBase": [],
                    "nonToolDiffVsBase": []},
            "transport": {"name": "transport", "path": (repos / "transport").as_posix(),
                          "head": "deadbeef", "baseCommit": "deadbeef",
                          "submodules": [], "businessDiffVsBase": [],
                          "nonToolDiffVsBase": [],
                          "releasedAt": "2026-12-08T00:00:00+08:00"},
        },
        "platform": {},
    }
    path = tmp_path / "frozen-baseline.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")

    # transport 的 HEAD 完全对不上（已放出）也不该报错。
    assert compare(manifest, repos) == []
    assert main(["verify", "--file", str(path), "--repos-root", str(repos)]) == 0
