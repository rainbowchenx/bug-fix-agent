"""L1 快速路径：入口已核实的局部票，不重复做全仓探索。

两件事：

1. **收紧上下文**：只给有效目标、已验证源码、影响范围和检查计划。原来每票都
   从"整仓可能相关"开始，局部票为此付出整轮探索成本。
2. **升级守卫**：分析过程中若出现共享消费者或跨仓改动，立即停止局部写入并
   请求回到 L2/L3。局部快速路径的授权是"这一处"，不是"这一类"。

守卫只看证据，不看模型自述：模型说"应该只改这里"不算证据。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Sequence

MAX_FAST_EVIDENCE = 6
MAX_FAST_REFERENCES = 8


@dataclass(frozen=True)
class FastPathPlan:
    """L1 的上下文裁剪结果。空白字段表示"这一项没有证据"，不是"没有限制"。"""

    enabled: bool
    target: str = ""
    evidence_ids: tuple[str, ...] = ()
    reference_ids: tuple[str, ...] = ()
    scope: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        if not self.enabled:
            return {}
        payload: dict[str, Any] = {"mode": "fast_path", "target": self.target}
        if self.evidence_ids:
            payload["evidenceIds"] = list(self.evidence_ids)
        if self.reference_ids:
            payload["referenceIds"] = list(self.reference_ids)
        if self.scope:
            payload["scope"] = list(self.scope)
        if self.checks:
            payload["checks"] = list(self.checks)
        if self.notes:
            payload["notes"] = list(self.notes)
        return payload


def plan_fast_path(
    *,
    route_level: Optional[str],
    target: str,
    evidence: Sequence[Any] = (),
    references: Sequence[Any] = (),
    candidate_paths: Iterable[str] = (),
    checks: Sequence[str] = (),
) -> FastPathPlan:
    """L1 才裁剪；其他等级一律原样传（返回空计划，调用方行为不变）。"""
    if route_level != "L1":
        return FastPathPlan(enabled=False)
    valid = [item for item in evidence if getattr(item, "validity", "valid") == "valid"]
    evidence_ids = tuple(
        dict.fromkeys(str(getattr(item, "evidenceId", "")) for item in valid if getattr(item, "evidenceId", ""))
    )[:MAX_FAST_EVIDENCE]
    reference_ids = tuple(
        dict.fromkeys(
            str(getattr(item, "evidenceId", "") or getattr(item, "refId", ""))
            for item in references
            if getattr(item, "evidenceId", None) or getattr(item, "refId", None)
        )
    )[:MAX_FAST_REFERENCES]
    scope = tuple(dict.fromkeys(path for path in candidate_paths if path))
    notes = []
    if not evidence_ids:
        notes.append("no verified source evidence; fast path cannot assert a root cause")
    if not scope:
        notes.append("no localized path; scope stays empty rather than guessed")
    return FastPathPlan(
        enabled=True,
        target=target,
        evidence_ids=evidence_ids,
        reference_ids=reference_ids,
        scope=scope,
        checks=tuple(dict.fromkeys(str(check) for check in checks if check)),
        notes=tuple(notes),
    )


def escalation_request(
    *,
    route_level: Optional[str],
    changed_paths: Sequence[str] = (),
    shared_consumers: Sequence[str] = (),
    repos: Sequence[tuple[str, str]] = (),
    evidence: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """局部路径下发现"这一处"之外的改动：停止写入并请求升级。

    Args:
        route_level: 当前等级；只有 L1 会被守卫拦下。
        changed_paths: 已产生的改动路径（相对仓根）。
        shared_consumers: 共享消费者标识（来自真实引用，不是目录名）。
        repos: ``(path, repo)`` 归属元组；超过一个仓即跨仓。
        evidence: 触发升级的证据描述。

    Returns:
        升级请求（写进报告，空即不写）；``None`` 表示可以继续局部交付。
    """
    if route_level != "L1":
        return None
    physical = {repo for _, repo in repos if repo}
    reasons: list[str] = []
    if shared_consumers:
        reasons.append("shared_consumer_discovered")
    if len(physical) > 1:
        reasons.append("cross_repo_discovered")
    if not reasons:
        return None
    request: dict[str, Any] = {
        "requested": "L2",
        "reasons": reasons,
        "paths": list(dict.fromkeys(changed_paths))[:10],
    }
    if shared_consumers:
        request["sharedConsumers"] = list(dict.fromkeys(shared_consumers))[:10]
    if len(physical) > 1:
        request["repos"] = sorted(physical)
    if evidence:
        request["evidence"] = evidence[:240]
    return request


def fast_path_usage(plan: FastPathPlan, *, baseline_evidence: int = 0) -> Mapping[str, int]:
    """对照日志用：这次快速路径省掉了多少探索输入。"""
    if not plan.enabled:
        return {}
    return {
        "evidencePassed": len(plan.evidence_ids),
        "evidenceAvailable": max(baseline_evidence, len(plan.evidence_ids)),
        "referencesPassed": len(plan.reference_ids),
    }
