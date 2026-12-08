"""续跑对账：先看磁盘上到底发生了什么，再决定还要做什么。

续跑最怕三种"看着像没做、其实做了"的状态：

* 工作区已经改了，但 attempt 没落盘（或落了一半）；
* attempt 落盘了，但 `latest` 指针没指到它（报告会沿用父轮）；
* 同一份快照被记了两次用量（重复计费）。

这里只**读**，不动任何记录：把不一致列出来，由调用方决定是继续、跳过还是让人看。
"已执行但提交状态不明"必须拒绝重复写，不能靠重试蒙。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from bugfix_platform.workspace_fingerprint import workspace_digest


@dataclass(frozen=True)
class Finding:
    defect_id: str
    kind: str
    detail: str
    blocking: bool = False


@dataclass
class Reconciliation:
    findings: list[Finding] = field(default_factory=list)

    @property
    def blocking(self) -> list[Finding]:
        return [item for item in self.findings if item.blocking]

    @property
    def ok(self) -> bool:
        return not self.blocking

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "findings": [
                {"defectId": f.defect_id, "kind": f.kind, "detail": f.detail,
                 "blocking": f.blocking}
                for f in self.findings
            ],
        }


def reconcile(
    root: Path | str,
    defect_ids: Optional[Sequence[str]] = None,
    *,
    workspace: Optional[Path | str] = None,
) -> Reconciliation:
    """对账 attempt / latest / 快照 / 用量；只读，不改写。

    Args:
        root: 产物根（含 ``defects/``）。
        defect_ids: 只对账这些票；缺省扫描全部。
        workspace: 需要核对工作区指纹的目录（改了没落盘时报警）。

    Returns:
        ``Reconciliation``；``blocking`` 非空时调用方必须停下来问人。
    """
    base = Path(root)
    result = Reconciliation()
    defects = base / "defects"
    if not defects.is_dir():
        return result
    wanted = set(defect_ids) if defect_ids else None
    current = None
    if workspace is not None:
        try:
            current = workspace_digest(Path(workspace))
        except OSError:
            current = None

    for folder in sorted(defects.iterdir()):
        if not folder.is_dir():
            continue
        defect_id = folder.name
        if wanted is not None and defect_id not in wanted:
            continue
        result.findings.extend(_check_ticket(folder, defect_id, current))
    return result


def _check_ticket(folder: Path, defect_id: str, current_digest: Optional[str]) -> list[Finding]:
    findings: list[Finding] = []
    latest = _load_latest(folder)
    attempts = sorted(
        (path for path in (folder / "attempts").glob("*") if path.is_dir()),
        key=lambda path: path.name,
    ) if (folder / "attempts").is_dir() else []

    if not attempts and latest is not None:
        findings.append(Finding(defect_id, "latest-without-attempts",
                                f"latest 指向 {latest}，但没有任何 attempt", blocking=True))
    if attempts and latest is None:
        findings.append(Finding(defect_id, "attempts-without-latest",
                                f"有 {len(attempts)} 个 attempt，但 latest 缺失"))
    if latest is not None and latest not in {path.name for path in attempts}:
        findings.append(Finding(defect_id, "latest-points-nowhere",
                                f"latest={latest} 不在 attempt 列表里", blocking=True))

    seen_runs: dict[tuple[str, str], int] = {}
    for attempt in attempts:
        snapshot = attempt / "analysis.json"
        if not snapshot.is_file():
            # 只有"声称做过分析"的 attempt 缺快照才算状态不明；只写了决策/排队的
            # attempt（needs_information 等）本来就不该有快照。
            claims_analysis = _claims_analysis(attempt)
            findings.append(Finding(
                defect_id, "attempt-without-snapshot",
                f"{attempt.name} 没有 analysis.json", blocking=claims_analysis,
            ))
            continue
        payload = _load_json(snapshot)
        if payload is None:
            findings.append(Finding(defect_id, "snapshot-unreadable",
                                    f"{attempt.name}/analysis.json 解析失败", blocking=True))
            continue
        report = payload.get("ticketReport") or {}
        digest = (payload.get("workspace") or {}).get("contentDigest")
        if current_digest and digest and digest != current_digest and attempt.name == latest:
            # 只是提醒：工作区可能被用户自己改了，不代表记录坏了。
            findings.append(Finding(defect_id, "workspace-drifted",
                                    "latest 快照的工作区指纹与当前工作区不一致"))
        for run in report.get("checks") or ():
            key = (attempt.name, str(run.get("command")))
            seen_runs[key] = seen_runs.get(key, 0) + 1
        budget = report.get("sdkTurnBudget") or {}
        if isinstance(budget, dict) and budget.get("used") and not budget.get("calls"):
            findings.append(Finding(defect_id, "budget-without-calls",
                                    f"{attempt.name} 记录了已用轮次但没有调用记录"))
    for (attempt_name, command), count in seen_runs.items():
        if count > 1:
            findings.append(Finding(defect_id, "duplicate-receipt",
                                    f"{attempt_name} 重复记录同一命令 {count} 次: {command}"))
    return findings


def _claims_analysis(attempt: Path) -> bool:
    """这轮 attempt 是否声称做过分析？只看落盘记录，不猜。"""
    record = _load_json(attempt / "attempt.json")
    if not isinstance(record, dict):
        return False
    if record.get("analysisRef") or record.get("checks"):
        return True
    return bool(record.get("patchSet") or record.get("resolution") in {"patch_produced", "analysis_only"}
                and record.get("analysisRef"))


def _load_latest(folder: Path) -> Optional[str]:
    path = folder / "latest.json"
    payload = _load_json(path) if path.is_file() else None
    if isinstance(payload, dict):
        return payload.get("attemptId") or None
    return path.read_text(encoding="utf-8").strip() or None if path.is_file() else None


def _load_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
