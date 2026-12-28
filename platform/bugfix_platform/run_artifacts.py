"""运行产物目录 ``{workDir}/.bugfix-runs/`` 的公共约定。

产物目录建在目标仓库里面。Claude Code 的 Grep 走 ripgrep（``--hidden``，默认遵守
``.gitignore``），目录若不自带 ``.gitignore``，transcript.jsonl 里记录的 prompt 会被
每一次代码搜索命中：2026-12-08 的运行里 5 次 Grep 结果混入了运行自身的日志，
其中一次 23 行里 21 行是 transcript。``.codegraph/`` 目录正是靠自带 ``.gitignore``
避免了同样的问题。
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

RUNS_DIR_NAME = ".bugfix-runs"

_GITIGNORE = (
    "# bug-fix run artifacts: local only. Ignored by git and by ripgrep (Claude Code Grep),\n"
    "# so the run's own transcripts never show up in code search results.\n"
    "*\n"
    "!.gitignore\n"
)


def ensure_runs_root(work_dir: str | Path) -> Path:
    """返回 ``{workDir}/.bugfix-runs``，保证目录存在且带有 ``.gitignore``。

    写入失败（只读仓库等）不阻断运行，只是搜索结果里可能混入产物。
    """
    root = Path(work_dir).resolve() / RUNS_DIR_NAME
    root.mkdir(parents=True, exist_ok=True)
    marker = root / ".gitignore"
    if not marker.exists():
        try:
            marker.write_text(_GITIGNORE, encoding="utf-8")
        except OSError:
            pass
    return root

_LOCK_NAME = ".write.lock"


class AttemptStoreBusy(RuntimeError):
    """同一产物目录已有写入者。"""


@contextmanager
def store_lock(root: Path) -> Iterator[Path]:
    """用 mkdir 占锁，避免先检查再写的窗口。"""
    base = Path(root)
    base.mkdir(parents=True, exist_ok=True)
    lock = base / _LOCK_NAME
    if lock.exists():
        raise AttemptStoreBusy("artifact root is busy")
    try:
        lock.mkdir()
    except FileExistsError as err:
        raise AttemptStoreBusy("artifact root is busy") from err
    try:
        yield base
    finally:
        if lock.is_dir():
            lock.rmdir()
        elif lock.is_file():
            lock.unlink()
