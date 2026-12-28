"""逐票 attempt 落盘：目录锁覆盖整段写入；已有锁则 busy。"""

from __future__ import annotations

import json
from pathlib import Path

from bugfix_contracts.repair import AttemptRecord
from bugfix_platform.run_artifacts import AttemptStoreBusy as AttemptStoreBusy, store_lock


def save_attempt(
    root: Path,
    attempt: AttemptRecord,
    *,
    already_locked: bool = False,
    update_latest: bool = True,
) -> Path:
    """原子写入 ``defects/<id>/attempts/<attemptId>/attempt.json``。"""

    def _write(base: Path) -> Path:
        dest = (
            base
            / "defects"
            / attempt.defectId
            / "attempts"
            / attempt.attemptId
            / "attempt.json"
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(attempt.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(dest)
        if update_latest:
            _write_latest(base, attempt.defectId, attempt.attemptId, dest)
        return dest

    if already_locked:
        return _write(Path(root))
    with store_lock(root) as base:
        return _write(base)


def _write_latest(base: Path, defect_id: str, attempt_id: str, dest: Path) -> None:
    latest = base / "defects" / defect_id / "latest.json"
    tmp = latest.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"attemptId": attempt_id, "path": str(dest)}, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(latest)


def load_attempt(path: Path) -> AttemptRecord:
    return AttemptRecord.model_validate_json(Path(path).read_text(encoding="utf-8"))
