from bugfix_platform.http.store import create_run_dir
from bugfix_platform.run_artifacts import RUNS_DIR_NAME, ensure_runs_root


def test_runs_root_is_gitignored_so_code_search_skips_run_artifacts(tmp_path):
    """产物目录建在目标仓库里；Claude Code 的 Grep（ripgrep）遵守 .gitignore。

    2026-12-08 的运行里 5 次 Grep 结果混入了 transcript.jsonl / defect-batch.json。
    """
    root = ensure_runs_root(tmp_path)
    assert root.name == RUNS_DIR_NAME
    lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert lines[-2:] == ["*", "!.gitignore"]
    # 幂等：再次调用不覆盖、不报错。
    assert ensure_runs_root(tmp_path) == root


def test_nexas_run_dir_is_created_under_a_gitignored_root(tmp_path):
    run_id, run_dir = create_run_dir(tmp_path / "repo")
    assert run_dir.parent == tmp_path / "repo" / RUNS_DIR_NAME
    assert (run_dir.parent / ".gitignore").is_file()
    assert run_id
