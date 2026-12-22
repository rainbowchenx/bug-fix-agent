"""Evidence requirements for closing an investigated ticket without a local edit."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.repair import TaskContext
from bugfix_platform.component_libraries import LibraryEvidence

# The two legacy outcomes must not become shortcuts around the same checks.
NO_EDIT = {"outside_workspace", "no_change_needed", "not_code", "config_or_dependency"}
_RULE_SUFFIXES = {".md", ".mdx", ".rst", ".txt", ".adoc"}
_DATA_SUFFIXES = {".json", ".jsonc", ".json5", ".yaml", ".yml", ".toml", ".lock", ".ini", ".env", ".csv"}


def _has_fix_commit(root: Path, detail: str, locations: set[tuple[str, str]]) -> bool:
    """Only attribute a repair to a commit in the history of a cited implementation."""
    match = re.search(r"\b[0-9a-fA-F]{7,40}\b", detail)
    if not match:
        return False
    sha = match[0].lower()
    for repo, path in locations:
        try:
            # The object must be reachable from this checkout and actually touch the cited file.
            def git(*args: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    ["git", "--literal-pathspecs", *args], cwd=root / repo,
                    capture_output=True, timeout=5, check=False,
                )

            if git("merge-base", "--is-ancestor", sha, "HEAD").returncode != 0:
                continue
            result = git("log", "-1", "--format=%H", sha, "--", path)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and result.stdout.startswith(sha.encode()):
            return True
    return False


def disposition_gap(entry: dict, ctx: TaskContext, ticket: BatchTicket, root: Path,
                    libraries: LibraryEvidence | None = None) -> str:
    """Check evidence bindings. A real quotation alone cannot establish causality."""
    outcome = entry.get("outcome")
    if outcome not in NO_EDIT:
        return ""
    cause = entry.get("rootCause") or {}
    blocker = entry.get("blockers") or {}
    detail = (blocker.get("detail") or "").strip()
    if not detail or not any(str(item).strip() for item in cause.get("ruledOut") or []):
        return "缺少判断依据或未排除当前仓库仍可修复的路径"
    if (cause.get("openQuestions") and not cause.get("questions")) or any(
        q.get("kind") in {"blocking", "choice"} and q.get("status", "open") in {"open", "reopened"}
        for q in cause.get("questions") or []
    ):
        return "仍有影响修复目标的未决问题"
    conclusions = [c for c in cause.get("claims") or [] if c.get("role") == "conclusion"]
    if any(c.get("role") == "fact" and c.get("status") != "supported" for c in cause.get("claims") or []):
        return "支持判断的事实仍有未证实或相互矛盾的部分"
    if not conclusions or any(c.get("status") != "supported" or not c.get("statement", "").strip()
                              for c in conclusions):
        return "缺少经过当前源码验证的明确结论"
    cited = {ref for c in conclusions for ref in c.get("evidenceRefs") or []}
    cited_locations = {}
    for ev in ctx.evidence:
        if (ev.evidenceId not in cited or ev.validity != "valid" or ev.category != "code_observation"
                or not ev.path or ev.source not in {"read", "codegraph", "agent2"}):
            continue
        repo = ev.repoId or "."
        if (root / repo / ev.path).resolve().is_relative_to(root.resolve()):
            cited_locations[ev.evidenceId] = (repo, ev.path)
    locations = set(cited_locations.values())
    # Data can support a claim, but it cannot by itself establish how the application uses it.
    rules = {(repo, path) for repo, path in locations if Path(path).suffix.lower() in _RULE_SUFFIXES}
    code = {(repo, path) for repo, path in locations - rules
            if Path(path).suffix and Path(path).suffix.lower() not in _DATA_SUFFIXES}
    if not code:
        return "未引用可核验的本地实现或调用边界"
    if outcome == "outside_workspace" and blocker.get("kind") == "component_library":
        if not libraries:
            return "缺少组件库调查记录"
        callers = []
        for i, candidate in enumerate((entry.get("localization") or {}).get("candidates") or [], 1):
            location = (candidate.get("repoPath") or ".", candidate.get("path"))
            if location not in code:
                continue
            file = Path(*location)
            eid = candidate.get("evidenceId") if candidate.get("snippetSource") == "verified_agent2" else (
                f"read-{ticket.defectId}-{i}"
            )
            if cited_locations.get(eid) == location and not libraries.protected(file) and candidate.get("snippet"):
                callers.append((file, candidate["snippet"]))
        if not callers:
            return "需引用组件库之外的业务调用位置"
        return libraries.validate(blocker, callers)
    if outcome == "outside_workspace" and blocker.get("kind") != "outside_workspace":
        return "未明确当前工作区与外部组件的职责边界"
    if outcome != "no_change_needed":
        return ""
    kind = blocker.get("kind")
    if kind not in {"already_fixed", "already_satisfied", "expected_behavior"}:
        return "尚未说明当前版本为何无需改码"
    if not (ticket.expected or "").strip() or ticket.expectQuality != "explicit":
        return "缺少明确验收目标，无法确认当前行为已满足要求"
    if ticket.inputQuality.expectedRelevance == "conflicting":
        return "验收目标存在冲突"
    if kind == "expected_behavior" and not rules:
        return "仅有当前实现，缺少独立的业务规则原文"
    if kind == "already_fixed" and not _has_fix_commit(root, detail, code):
        return "未核实关联实现的修复提交，仅能评估当前行为"
    return ""
