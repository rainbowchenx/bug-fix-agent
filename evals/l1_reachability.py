"""L1 / L3 可达性诊断：真实仓票到底卡在哪一条（离线、零模型调用）。

回答两个问题：

1. **L1 为什么进不去**：把 ``adaptive_route._local_fast_check`` 的 7 条条件逐票拆开，
   统计每条条件卡掉多少票；再假设修掉已知的两处错误信号（入口文件占候选位、
   ``consumer`` 被当成共享消费者），看还剩多少票能到 L1。
2. **有没有真跨边界票**：候选的 ``repo`` 是否真的分布在多个物理仓（L3 的
   ``cross_repo_evidence`` 前提）。

用法::

    python -P evals/l1_reachability.py --repo led --repo hct
    python -P evals/l1_reachability.py --repo led --json out.json

约束：只读、不调模型、不建索引；建图走与生产同一个 ``map_architecture``。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "platform"), str(ROOT / "contracts"), str(ROOT)]

from bugfix_contracts import BatchTicket, DefectBatch  # noqa: E402
from bugfix_contracts.code_knowledge import RepoRoot  # noqa: E402
from bugfix_platform.agents.analyst.adaptive_route import (  # noqa: E402
    _concrete_checks,
    _scope_from_architecture,
)
from bugfix_platform.agents.cartographer.architecture import map_architecture  # noqa: E402
from bugfix_platform.agents.cartographer.detect import discover_repo_roots  # noqa: E402
from bugfix_platform.agents.cartographer.localize import (  # noqa: E402
    LocalizationResult,
    localize_ticket,
)

DEMO = Path("E:/working_code_webfront/bug-fix-demo-project")
REPOS: dict[str, tuple[Path, str, str]] = {
    "hct": (DEMO / "hct", "micro_frontend", "_baseline_runs/hct-defect-batch.json"),
    "led": (DEMO / "led", "electron_node", "_baseline_runs/led-defect-batch.json"),
    "device_web": (DEMO / "_g2-device-web", "device_web", "_baseline_runs/transport-defect-batch.json"),
}
SHARED_ROLES = {"shared_kernel", "mixin"}


class _Mod:
    """把 ``map_architecture`` 的模块适配成 route 侧读的字段名。"""

    def __init__(self, module: Any) -> None:
        self.id = str(getattr(module, "id", "") or getattr(module, "path", "") or "")
        self.path = str(getattr(module, "path", "") or "")
        self.shared = bool(getattr(module, "shared", None))
        self.boundary = str(getattr(module, "boundary", "") or "")
        self.role = str(getattr(module, "role", "") or "")
        self.consumer = getattr(module, "consumer", None)


def _architecture(work: Path, roots: list[RepoRoot], profile: str) -> tuple[Any, list[_Mod], set[str]]:
    mapped = map_architecture(work, list(roots), profile)
    mapped.entryPoints = list(mapped.entry_points)  # localize 读的是契约字段名
    modules = [_Mod(m) for m in mapped.modules or ()]
    entries = {str(e).replace("\\", "/").lstrip("./") for e in (mapped.entry_points or ())}
    return mapped, modules, entries


def _module_of(modules: list[_Mod], rel: str) -> Optional[_Mod]:
    hits = [m for m in modules if m.path and (rel == m.path or rel.startswith(m.path.rstrip("/") + "/"))]
    return max(hits, key=lambda m: len(m.path)) if hits else None


def _is_shared(module: Optional[_Mod]) -> bool:
    """真正的共享信号：模块自身是共享代码。``consumer`` 不算（那是归属/路由信息）。"""
    if module is None:
        return False
    return module.shared or module.boundary == "shared" or module.role in SHARED_ROLES


def _check_plan(ticket: BatchTicket, located: bool, paths: tuple[str, ...]) -> bool:
    probe = type("D", (), {
        "concrete_checks": (), "ticket": ticket, "located": located, "candidate_paths": paths,
    })()
    return bool(_concrete_checks(probe))


def diagnose(
    name: str, work: Path, profile: str, batch: DefectBatch
) -> dict[str, Any]:
    roots = discover_repo_roots(work)
    mapped, modules, entries = _architecture(work, list(roots), profile)
    blockers: Counter[str] = Counter()
    signatures: Counter[tuple[str, ...]] = Counter()
    rows: list[dict[str, Any]] = []
    l1_now = l1_hypothetical = 0
    cross_repo: list[dict[str, Any]] = []
    consumer_shared = 0

    for ticket in batch.tickets:
        loc: LocalizationResult = localize_ticket(
            ticket, work_dir=work, repo_roots=list(roots), architecture=mapped
        )
        strong = [h for h in loc.candidates if h.snippet and not h.weak]
        # 入口文件（preload/main/index）是"入口证据"，不是业务落点候选。
        business = [h for h in strong if h.path.lstrip("./") not in entries and h.rel not in entries]
        sig = tuple(sorted({h.rel for h in loc.candidates}))
        signatures[sig] += 1

        all_shared, _, _ = _scope_from_architecture(mapped, tuple(h.rel for h in loc.candidates))
        biz_shared = [m.id for m in (_module_of(modules, h.rel) for h in business) if _is_shared(m)]
        biz_repos = {h.repo for h in business}
        has_check = _check_plan(ticket, loc.located, tuple(h.rel for h in business))

        if all_shared and not biz_shared:
            consumer_shared += 1
        if len(biz_repos) >= 2:
            cross_repo.append({
                "defectId": ticket.defectId,
                "repos": sorted(biz_repos),
                "candidates": [h.rel for h in business][:3],
            })

        strict = not (loc.located and len({h.rel for h in loc.candidates}) == 1)
        if not loc.located:
            blockers[f"not_located({loc.stop_reason})"] += 1
        if len({h.rel for h in loc.candidates}) != 1:
            blockers["multiple_candidates"] += 1
        if len({h.repo for h in loc.candidates}) > 1:
            blockers["multiple_repos"] += 1
        if all_shared:
            blockers["shared_consumer(as implemented)"] += 1
        if biz_shared:
            blockers["shared_consumer(business only)"] += 1
        if not has_check:
            blockers["no_concrete_check"] += 1
        if not strict:
            l1_now += 1
        if loc.located and len(business) == 1 and len(biz_repos) <= 1 and not biz_shared and has_check:
            l1_hypothetical += 1
            rows.append({
                "defectId": ticket.defectId,
                "candidate": business[0].rel,
                "why": business[0].why,
            })

    duplicate_sigs = {k: v for k, v in signatures.items() if v >= 3 and k}
    return {
        "repo": name,
        "profile": profile,
        "workDir": str(work),
        "repoRoots": [r.path for r in roots],
        "modules": len(modules),
        "architectureGaps": list(getattr(mapped, "gaps", None) or ()),
        "tickets": len(batch.tickets),
        "l1ByLiteralRule": l1_now,
        "l1AfterFixingEntryAndConsumer": l1_hypothetical,
        "l1Candidates": rows,
        "crossRepoCandidates": cross_repo,
        "identicalCandidateSets": [
            {"tickets": v, "candidates": list(k)} for k, v in sorted(duplicate_sigs.items(), key=lambda kv: -kv[1])
        ],
        "consumerCountedAsShared": consumer_shared,
        "blockers": dict(blockers.most_common()),
    }


def _print(report: dict[str, Any]) -> None:
    print(f"\n===== {report['repo']} | profile={report['profile']} | 仓根 {report['repoRoots']}")
    print(f"      模块 {report['modules']} 个 | architecture gaps {report['architectureGaps']} | 票 {report['tickets']}")
    print(f"      L1：按字面规则 {report['l1ByLiteralRule']} 张"
          f" | 修掉入口占位 + consumer 误判后 {report['l1AfterFixingEntryAndConsumer']} 张")
    print(f"      L3：真跨 2 仓候选 {len(report['crossRepoCandidates'])} 张")
    print(f"      consumer 被当成共享消费者（仅因此被判 shared 的票）：{report['consumerCountedAsShared']}")
    print(f"      阻断项分布：{report['blockers']}")
    for sig in report["identicalCandidateSets"]:
        print(f"      同签名 ×{sig['tickets']} 票：{sig['candidates'][:3]}")
    for row in report["l1Candidates"]:
        print(f"      假设可达 L1：{row['defectId']} → {row['candidate']} ({row['why']})")
    for row in report["crossRepoCandidates"]:
        print(f"      跨仓候选：{row['defectId']} {row['repos']}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", action="append", required=True, choices=sorted(REPOS))
    parser.add_argument("--json", default=None, help="把完整诊断写到这个文件")
    args = parser.parse_args()

    reports = []
    for name in args.repo:
        work, profile, batch_rel = REPOS[name]
        if not (ROOT / batch_rel).is_file():
            print(f"跳过 {name}：缺批次 {batch_rel}", file=sys.stderr)
            continue
        batch = DefectBatch.model_validate(json.loads((ROOT / batch_rel).read_text(encoding="utf-8")))
        reports.append(diagnose(name, work, profile, batch))
        _print(reports[-1])
    if args.json:
        Path(args.json).write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n已写 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
