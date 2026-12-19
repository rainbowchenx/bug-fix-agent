"""按工作目录和批次标识定位原运行目录。"""

from __future__ import annotations

from pathlib import Path

from bugfix_platform.agents.analyst.feedback_workbook import load_run_identity

_RUNS = ".bugfix-runs"


class BatchLocateError(ValueError):
    """无法把反馈表关联到唯一的原批次。"""


def locate_batch_run(work_dir: Path | str, batch_id: str) -> Path:
    work = Path(work_dir)
    token = str(batch_id or "").strip()
    if not token:
        raise BatchLocateError("反馈表缺少批次标识。请使用本轮下载的缺陷反馈表，不要手工填写路径。")
    if not work.is_dir():
        raise BatchLocateError(
            f"工作目录不存在：{work}。请回到首次运行时的同一工作目录后续跑。"
        )
    runs = work / _RUNS
    matches: list[Path] = []
    foreign: list[Path] = []
    if runs.is_dir() and runs.resolve().parent == work.resolve():
        for child in sorted(runs.iterdir()):
            if not child.is_dir() or child.resolve().parent != runs.resolve():
                continue
            identity = load_run_identity(child)
            if str(identity.get("batchId") or "") != token:
                continue
            recorded = str(identity.get("workDir") or "").strip()
            if recorded and Path(recorded).resolve() != work.resolve():
                foreign.append(child)
                continue
            matches.append(child)
    if foreign and not matches:
        raise BatchLocateError(
            "反馈表对应的批次不属于当前工作目录。请改回首次运行时的工作目录，"
            f"或在该目录的 {_RUNS} 中查找原产物。"
        )
    if not matches:
        raise BatchLocateError(
            f"在 {runs} 中找不到批次 {token}。"
            "请确认工作目录与首次运行相同，并使用该轮下载的缺陷反馈表。"
            "不要改用其他目录，系统也不会自动改续最新一次运行。"
        )
    if len(matches) > 1:
        shown = "、".join(path.name for path in matches)
        raise BatchLocateError(
            f"批次 {token} 关联不唯一，对应多份运行记录（{shown}），已停止导入以免串票。"
            "请保留首次运行目录后重试，或联系维护人员核对产物。"
        )
    return matches[0]
