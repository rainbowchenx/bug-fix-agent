"""验证等级 V0～V4：把"到底验证到什么程度"算成一个可复核的等级。

设计 §7.2 的判据，逐条落地：

===========  ==========================================================
V0           仅分析，或已有候选但没有通过的有效检查（另列候选状态）
V1           当前候选的构建 / 语法 / 静态检查通过
V2           覆盖指定目标的组件 / 单元 / 契约检查通过
V3           原业务操作在注明环境中"修改前失败、同条件修改后通过"
V4           真机或业务验收人明确确认，并绑定目标/版本/候选/覆盖
===========  ==========================================================

不许算通过的东西：建议命令（``suggested_only``）、工具缺失（``missing_binary``）、
非零退出、旧候选摘要上的通过、纯模型结论。构建通过最多到 V1；V3 必须有同场景
的"前失败"证据；V4 必须有可追溯的人工验收。部分通过 / 过期 / 回归失败都不能
标完整通过，检查缺失只记缺口，不据此判定根因错误。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

LEVELS = ("V0", "V1", "V2", "V3", "V4")
_LEVEL_RANK = {level: index for index, level in enumerate(LEVELS)}

BUILD_HINTS = ("build", "tsc", "typecheck", "compile", "lint", "eslint", "prettier", "stylelint")
TARGETED_HINTS = ("test", "spec", "vitest", "jest", "pytest", "mocha", "karma")


@dataclass(frozen=True)
class TargetGrade:
    targetId: str
    level: str
    evidence: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()
    failed: bool = False
    stale: bool = False
    blocked: bool = False
    source: str = "check"

    def as_dict(self) -> dict[str, Any]:
        return {
            "targetId": self.targetId,
            "level": self.level,
            "evidence": list(self.evidence),
            "gaps": list(self.gaps),
            "failed": self.failed,
            "stale": self.stale,
            "blocked": self.blocked,
            "source": self.source,
        }


@dataclass(frozen=True)
class VerificationGrade:
    targets: tuple[TargetGrade, ...] = ()
    gaps: tuple[str, ...] = ()
    automatedChecksRun: bool = False

    @property
    def minLevel(self) -> str:
        if not self.targets:
            return "V0"
        return min((t.level for t in self.targets), key=lambda level: _LEVEL_RANK[level])

    @property
    def allPassed(self) -> bool:
        """整票通过：每个目标都至少到 V2，且没有失败/过期/阻断。"""
        if not self.targets:
            return False
        return all(
            _LEVEL_RANK[t.level] >= _LEVEL_RANK["V2"] and not (t.failed or t.stale or t.blocked)
            for t in self.targets
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "targets": [t.as_dict() for t in self.targets],
            "minLevel": self.minLevel,
            "allPassed": self.allPassed,
            # 交付资格 ≠ 业务验收：候选可交付不代表用户已接受。
            "deliverable": any(_LEVEL_RANK[t.level] >= _LEVEL_RANK["V1"] for t in self.targets),
            "automatedChecksRun": self.automatedChecksRun,
            "gaps": list(self.gaps),
        }


def classify_runs(
    runs: Iterable[Any],
    *,
    candidate_digest: Optional[str] = None,
    targets: Sequence[str] = (),
    acceptance: Optional[dict[str, Any]] = None,
    baseline_runs: Iterable[Any] = (),
    defect_id: Optional[str] = None,
    repo: Optional[str] = None,
    target_versions: Optional[Mapping[str, str]] = None,
) -> VerificationGrade:
    """按目标算等级。

    Args:
        runs: 当前轮检查回执（``VerificationRun`` 或 dict）。
        candidate_digest: 当前候选摘要；``None`` 表示无法绑定 → 一律过期。
        targets: 本票的目标 ID（多目标时逐个算，任一未达标则整票不通过）。
        acceptance: 人工验收（``{"targetId","candidateDigest","environment","confirmedBy"}``）。
        baseline_runs: 修改前的检查回执，V3 的"前失败"证据来源。
        defect_id / repo: 回执声明了别的票或别的仓时不算本票证据。
        target_versions: ``targetId -> 当前目标版本``；旧版本上的检查与确认不计。
    """
    current = [_row(run) for run in runs]
    baseline = [_row(run) for run in baseline_runs]
    target_ids = list(dict.fromkeys(t for t in targets if t)) or ["ticket"]
    graded: list[TargetGrade] = []
    for target_id in target_ids:
        graded.append(_grade_one(
            target_id, current, baseline, multi=len(target_ids) > 1,
            candidate_digest=candidate_digest, acceptance=acceptance,
            defect_id=defect_id, repo=repo, target_versions=target_versions,
        ))
    gaps: list[str] = []
    for grade in graded:
        gaps.extend(grade.gaps)
    return VerificationGrade(
        targets=tuple(graded),
        gaps=tuple(dict.fromkeys(gaps)),
        automatedChecksRun=any(run.get("exitCode") is not None for run in current),
    )


def _row(run: Any) -> dict[str, Any]:
    """字典与正式对象走同一条归一化：对象先完整序列化，嵌套摘要和环境不丢。"""
    if isinstance(run, Mapping):
        data = dict(run)
    elif hasattr(run, "model_dump"):
        data = run.model_dump(mode="json")
    else:
        data = {name: getattr(run, name, None) for name in (
            "command", "cwd", "result", "coverage", "exitCode", "candidateDigest", "logRef",
            "defectId", "repoPath", "targetCoverage", "targetId", "environment",
        )}
    coverage = data.get("targetCoverage")
    if coverage is not None and not isinstance(coverage, Mapping):
        coverage = coverage.model_dump(mode="json") if hasattr(coverage, "model_dump") else {
            name: getattr(coverage, name, None) for name in ("criterionId", "targetDigest", "environment")
        }
        data["targetCoverage"] = coverage
    if isinstance(coverage, Mapping):
        if not data.get("targetId"):
            data["targetId"] = coverage.get("criterionId")
        if not data.get("environment") and coverage.get("environment"):
            data["environment"] = coverage["environment"]
    return data


def _kind(run: dict[str, Any]) -> str:
    command = " ".join(str(part) for part in (run.get("command") or ())).lower()
    coverage = str(run.get("coverage") or "").lower()
    if coverage in {"suggested_only"}:
        return "suggested"
    if coverage in {"unit", "component", "contract", "regression", "target"}:
        return "targeted"
    if any(hint in command for hint in TARGETED_HINTS):
        return "targeted"
    if any(hint in command for hint in BUILD_HINTS):
        return "build"
    return "unknown"


def _grade_one(
    target_id: str,
    runs: Sequence[dict[str, Any]],
    baseline: Sequence[dict[str, Any]],
    *,
    multi: bool = False,
    candidate_digest: Optional[str],
    acceptance: Optional[dict[str, Any]],
    defect_id: Optional[str] = None,
    repo: Optional[str] = None,
    target_versions: Optional[Mapping[str, str]] = None,
) -> TargetGrade:
    evidence: list[str] = []
    gaps: list[str] = []
    failed = stale = blocked = False

    unbound = 0

    def _ref(run: dict[str, Any]) -> str:
        command = " ".join(str(part) for part in (run.get("command") or ()))
        return f"check:{command}@{run.get('cwd') or '.'}#{run.get('candidateDigest') or 'unknown'}"

    current_version = (target_versions or {}).get(target_id) or ""
    # 先核身份（票、仓、目标、目标版本），再分当前与历史，最后才看结果。
    usable: list[dict[str, Any]] = []
    for run in runs:
        bound = str(run.get("targetId") or "")
        if defect_id and run.get("defectId") and str(run["defectId"]) != defect_id:
            gaps.append(f"{target_id}: check belongs to ticket {run['defectId']}")
            continue
        if repo is not None and run.get("repoPath") is not None and _repo(run["repoPath"]) != _repo(repo):
            gaps.append(f"{target_id}: check ran in another repository ({run['repoPath']})")
            continue
        if bound and bound != target_id:
            if not multi:
                gaps.append(f"{target_id}: check is bound to another target ({bound})")
            continue
        if multi and not bound:
            # 多目标时必须能说明这条检查覆盖了哪个目标，否则不算这一目标的证据。
            unbound += 1
            continue
        run_version = _target_version(run)
        if current_version and run_version and run_version != current_version:
            gaps.append(f"{target_id}: check covers an older target version")
            continue
        kind = _kind(run)
        if kind == "suggested":
            gaps.append(f"{target_id}: suggested command was never executed")
            continue
        if candidate_digest is None or run.get("candidateDigest") != candidate_digest:
            # 历史回执：旧通过不能抬高、旧失败也不能压低当前候选。
            if run.get("result") == "passed":
                stale = True
                gaps.append(f"{target_id}: passing check is from a stale candidate digest")
            elif run.get("result") in {"failed", "blocked"}:
                gaps.append(f"{target_id}: {run.get('result')} check is from another candidate; not counted")
            continue
        if run.get("result") == "blocked":
            blocked = True
            gaps.append(f"{target_id}: check blocked ({run.get('coverage') or 'environment'})")
            continue
        if run.get("result") == "failed":
            failed = True
            evidence.append(_ref(run) + " -> failed")
            continue
        if run.get("result") != "passed":
            gaps.append(f"{target_id}: check not run ({kind})")
            continue
        if run.get("exitCode") in (None,) or run.get("exitCode") not in (0,):
            # 契约也拦这个：passed 必须有执行记录且退出码为 0。
            gaps.append(f"{target_id}: passed without a clean exit code")
            continue
        usable.append(run)

    level = "V0"
    if any(_kind(run) == "targeted" for run in usable):
        level = "V2"
        evidence.extend(_ref(run) for run in usable if _kind(run) == "targeted")
    elif any(_kind(run) == "build" for run in usable):
        level = "V1"
        evidence.extend(_ref(run) for run in usable if _kind(run) == "build")

    if level in {"V1", "V2"} and _reproduced(
        target_id, usable, baseline, candidate_digest, current_version, defect_id=defect_id, repo=repo,
    ):
        level = "V3"
        evidence.append(f"{target_id}: failed before, passed after in the same environment")

    manual = _manual_accepts(target_id, acceptance, candidate_digest, current_version)
    if manual:
        level = "V4"
        evidence.append(
            f"acceptance:{target_id}@{acceptance.get('candidateDigest')}"
            f"#{(acceptance or {}).get('confirmedBy') or 'unknown'}"
        )
        if not usable:
            gaps.append(f"{target_id}: manual acceptance without automated checks")

    if failed:
        gaps.append(f"{target_id}: regression failed; ticket cannot pass completely")
    if stale:
        level = "V0" if level != "V4" else level
    if multi and unbound:
        gaps.append(f"{target_id}: {unbound} passing check(s) did not declare target coverage")
    if not usable and not manual:
        gaps.append(f"{target_id}: no valid passing check for the current candidate")
    return TargetGrade(
        targetId=target_id,
        level=level,
        evidence=tuple(dict.fromkeys(evidence)),
        gaps=tuple(dict.fromkeys(gaps)),
        failed=failed,
        stale=stale,
        blocked=blocked,
        source="manual" if manual else "check",
    )


def _repo(value: Any) -> str:
    return str(value or ".").replace("\\", "/").strip().strip("/") or "."


def _key(run: dict[str, Any]) -> tuple[str, str]:
    return (" ".join(str(p) for p in (run.get("command") or ())), str(run.get("cwd") or "."))


def _reproduced(
    target_id: str,
    usable: Sequence[dict[str, Any]],
    baseline: Sequence[dict[str, Any]],
    candidate_digest: Optional[str],
    current_version: str = "",
    *,
    defect_id: Optional[str] = None,
    repo: Optional[str] = None,
) -> bool:
    """V3：同一命令、同一环境、同一目标版本，修改前失败、修改后通过。

    只比命令名不够——不同目标/不同环境下的同名命令不能互相证明；
    已知当前目标版本时，旧目标版本上的失败也不算"前失败"。前后两侧都要
    声明环境；已知票、仓时两侧都要声明且一致——身份缺失不能当成一致。
    """
    if candidate_digest is None:
        return False

    def owned(run: dict[str, Any]) -> bool:
        if not _env(run):
            return False
        if defect_id and str(run.get("defectId") or "") != defect_id:
            return False
        if repo is not None and (run.get("repoPath") is None or _repo(run["repoPath"]) != _repo(repo)):
            return False
        return True

    failing = {
        (_key(run), _env(run), _target_version(run), str(run.get("targetId") or ""))
        for run in baseline
        if run.get("result") == "failed" and _kind(run) in {"targeted", "build"}
        and owned(run)
        and _target_compatible(run, target_id)
        and not (current_version and _target_version(run) and _target_version(run) != current_version)
    }
    if not failing:
        return False
    for run in usable:
        if run.get("candidateDigest") != candidate_digest:
            continue
        if not owned(run) or not _target_compatible(run, target_id):
            continue
        key = (_key(run), _env(run), _target_version(run), str(run.get("targetId") or ""))
        if key in failing:
            return True
        # 允许基线未声明 targetVersion：此时按命令+环境+目标归属匹配。
        loose = {(k[0], k[1], k[3]) for k in failing}
        if (key[0], key[1], key[3]) in loose and not key[2]:
            return True
    return False


def _env(run: dict[str, Any]) -> str:
    return str(run.get("environment") or run.get("env") or "")


def _target_version(run: dict[str, Any]) -> str:
    coverage = run.get("targetCoverage") or {}
    if isinstance(coverage, dict):
        return str(coverage.get("targetDigest") or run.get("targetVersion") or "")
    return str(run.get("targetVersion") or "")


def _target_compatible(run: dict[str, Any], target_id: str) -> bool:
    bound = str(run.get("targetId") or "")
    return not bound or bound == target_id


def _manual_accepts(
    target_id: str,
    acceptance: Optional[dict[str, Any]],
    candidate_digest: Optional[str],
    current_version: str = "",
) -> bool:
    """V4：明确通过 + 确认人 + 目标 + 目标版本 + 当前候选摘要，缺一不算。

    只有确认人一件事远不够：没有目标、没有版本、没有候选，等于无法追溯。
    已知当前目标版本时必须与之相同：旧目标上的确认不能提升新目标。
    """
    if not acceptance:
        return False
    if acceptance.get("confirmed") is not True and str(acceptance.get("acceptance") or "") not in {
        "accepted", "passed", "confirmed",
    }:
        return False
    if not acceptance.get("confirmedBy"):
        return False
    if str(acceptance.get("targetId") or "") != target_id:
        return False
    accepted_version = str(acceptance.get("targetVersion") or acceptance.get("targetDigest") or "")
    if not accepted_version:
        return False
    if current_version and accepted_version != current_version:
        return False
    bound = acceptance.get("candidateDigest")
    if candidate_digest is None or bound != candidate_digest:
        return False
    return True


def summarize(grades: Iterable[VerificationGrade]) -> dict[str, Any]:
    """批次汇总：覆盖数、最低等级、失败与缺口统计。"""
    rows = list(grades)
    counts: dict[str, int] = {level: 0 for level in LEVELS}
    failures = 0
    gaps: list[str] = []
    for grade in rows:
        for target in grade.targets:
            counts[target.level] = counts.get(target.level, 0) + 1
            failures += int(target.failed)
        gaps.extend(grade.gaps)
    return {
        "tickets": len(rows),
        "levels": counts,
        "minLevel": min((g.minLevel for g in rows), key=lambda level: _LEVEL_RANK[level], default="V0"),
        "failedTargets": failures,
        "gaps": list(dict.fromkeys(gaps))[:40],
        "complete": bool(rows) and all(g.allPassed for g in rows),
    }
