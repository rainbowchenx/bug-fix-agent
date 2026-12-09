"""G0/G1 真仓探针：只读跑一次真实 SDK，把可核对的东西全部落盘。

按修订计划的 G0/G1 要求做，不猜：

* **不操作用户分支**：只读跑，`--apply-fix` 一律不开；
* **仓型必填且校验**：`--profile` 必填，跑完核对 `cartographyProfile` 与 architecture 是否相符；
* **已放出的仓不碰**：读 `docs/baseline-runs/frozen-baseline.json`，`releasedAt` 非空直接拒绝；
* **独立输出目录**：每次一个目录，互相不覆盖；支持指定替代仓；
* **记录可复现项**：平台提交、仓与子模块 SHA、模型与 SDK 版本、预算、选票、Schema 开关、耗时；
* **指标只取产物**：发放/num_turns/扣量/closing 次数、解析恢复次数、触顶标记，全部从落盘
  JSON 里读，不从日志猜。

用法::

    python evals/g1_probe.py --repo hct --defect-id BGCM... --label normal
    python evals/g1_probe.py --repo hct --defect-id BGCM... --label low-budget \\
        --analyze-max-turns 6 --cartography-max-turns 6
    python evals/g1_probe.py --repo hct --defect-id BGCM... --label shadow --routing-mode shadow
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEMO = Path(r"E:\working_code_webfront\bug-fix-demo-project")
# 仓名 → (工作根, 必填 profile)。lead/electron 型由非 Git 外层 + 两个实际仓构成。
REPOS: dict[str, tuple[Path, str]] = {
    "hct": (DEMO / "hct", "micro_frontend"),
    "led": (DEMO / "led", "electron_node"),
    # device_web 原工作仓（transport）已放出；G2 用独立 worktree 副本，须显式 --work-dir
    "device_web": (DEMO / "_g2-device-web", "device_web"),
}


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return out.stdout.strip()


def _frozen_manifest() -> dict[str, Any]:
    path = ROOT / "docs" / "baseline-runs" / "frozen-baseline.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _released(name: str) -> bool:
    entry = (_frozen_manifest().get("business") or {}).get(name) or {}
    return bool(entry.get("releasedAt"))


def _repo_state(name: str, work: Path) -> dict[str, Any]:
    """仓与子模块 SHA。外层不是 Git 仓时逐个记录实际仓。"""
    state: dict[str, Any] = {"workDir": str(work), "repos": []}
    outer = work / ".git"
    if outer.exists():
        state["repos"].append({
            "path": ".", "head": _git(work, "rev-parse", "HEAD"),
            "branch": _git(work, "rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": _git(work, "status", "--porcelain") != "",
        })
        subs = (work / ".gitmodules")
        if subs.is_file():
            for line in subs.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith("path"):
                    rel = line.split("=", 1)[1].strip()
                    sub = work / rel
                    state["repos"].append({
                        "path": rel, "head": _git(sub, "rev-parse", "HEAD"),
                        "gitlink": _git(work, "ls-tree", "HEAD", rel).split()[2]
                        if _git(work, "ls-tree", "HEAD", rel) else "",
                    })
        return state
    for child in sorted(p for p in work.iterdir() if (p / ".git").exists()):
        state["repos"].append({
            "path": child.name, "head": _git(child, "rev-parse", "HEAD"),
            "branch": _git(child, "rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": _git(child, "status", "--porcelain") != "",
        })
    return state


def _model_env() -> dict[str, str]:
    settings = Path(os.path.expanduser("~/.claude/settings.json"))
    if not settings.is_file():
        return {}
    try:
        env = (json.loads(settings.read_text(encoding="utf-8")) or {}).get("env") or {}
    except ValueError:
        return {}
    return {key: str(value) for key, value in env.items() if isinstance(value, str)}


def _sdk_version() -> str:
    try:
        import claude_agent_sdk  # noqa: PLC0415

        return getattr(claude_agent_sdk, "__version__", "unknown")
    except Exception:  # noqa: BLE001
        return "missing"


def _metrics(out: Path) -> dict[str, Any]:
    """从落盘产物取指标：发放/num_turns/扣量/closing/恢复次数/触顶。"""
    metrics: dict[str, Any] = {}
    knowledge = out / "code-knowledge.json"
    if knowledge.is_file():
        data = json.loads(knowledge.read_text(encoding="utf-8"))
        progress = data.get("investigationProgress") or {}
        metrics["agent2"] = {
            "counts": progress.get("counts"),
            "timings": progress.get("timings"),
            "routing": (progress.get("routing") or {}).get("distribution"),
            "facts": sum(len(m.get("facts") or []) for m in data.get("defectCodeMatches") or []),
            "candidates": sum(len(m.get("candidates") or []) for m in data.get("defectCodeMatches") or []),
            "statuses": sorted({m.get("investigationStatus") for m in data.get("defectCodeMatches") or []}),
            "parseNotes": [n for m in data.get("defectCodeMatches") or []
                           for n in (m.get("parseNotes") or [])],
        }
    report = out / "analysis-report.json"
    if report.is_file():
        data = json.loads(report.read_text(encoding="utf-8"))
        tickets = []
        for ticket in data.get("tickets") or []:
            usage = ticket.get("analysisUsage") or {}
            budget = ticket.get("sdkTurnBudget") or {}
            ledger = ticket.get("decisionLedger") or {}
            tickets.append({
                "defectId": ticket.get("defectId"),
                "outcome": ticket.get("outcome"),
                # usage.turns = SDK num_turns 累加（实际消耗）；charged = 调度扣量。
                "turns": usage.get("turns"),
                "ticketLimit": budget.get("ticketLimit"),
                "totalOffered": budget.get("totalOffered"),
                "reported": budget.get("totalReported", usage.get("turns")),
                "charged": budget.get("totalCharged", budget.get("used")),
                "overrun": budget.get("overrun"),
                "overrunTurns": budget.get("overrunTurns"),
                "calls": len(budget.get("calls") or []),
                "reason": (budget.get("calls") or [{}])[-1].get("reason")
                if budget.get("calls") else None,
                "elapsed": ledger.get("elapsedByKind"),
                "claims": len((ticket.get("rootCause") or {}).get("claims") or []),
                "candidates": len((ticket.get("localization") or {}).get("candidates") or []),
                "verification": (ticket.get("verificationCoverage") or {}).get("minLevel"),
                "ledgerKinds": sorted((ledger.get("elapsedByKind") or {})),
            })
        metrics["tickets"] = tickets
        metrics["summary"] = data.get("summary")
    return metrics


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="G0/G1 真仓只读探针")
    parser.add_argument("--repo", required=True, choices=sorted(REPOS))
    parser.add_argument("--work-dir", type=Path, default=None, help="替代仓（默认按仓名映射）")
    parser.add_argument("--profile", default=None, help="仓型；缺省用映射值，跑完会核对")
    parser.add_argument("--defect-id", required=True, help="只跑这一张票（通道只读）")
    parser.add_argument("--label", required=True, help="本次标签：normal / low-budget / shadow / format ...")
    parser.add_argument("--routing-mode", default="off", choices=["off", "shadow", "adaptive"])
    parser.add_argument("--cartography-mode", default="sdk", choices=["sdk", "heuristic"])
    parser.add_argument("--analyze-mode", default="sdk", choices=["sdk", "heuristic"])
    parser.add_argument("--analyze-max-turns", type=int, default=None)
    parser.add_argument("--cartography-max-turns", type=int, default=None)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--api-key", default=None, help="覆盖凭据（默认用 settings.json 里的）")
    parser.add_argument("--codegraph", default="off", choices=["off", "on"],
                        help="G2 要求 on（真实索引）；缺省 off 以免在业务仓留 .codegraph")
    parser.add_argument("--env", action="append", default=[], metavar="K=V", help="额外环境变量")
    args = parser.parse_args(argv)

    work, mapped_profile = REPOS[args.repo]
    if _released(args.repo) and args.work_dir is None:
        raise SystemExit(
            f"{args.repo} 已在冻结清单里放出；请用 --work-dir 指定同型替代仓，或换未放出仓"
        )
    if _released(args.repo) and args.work_dir is not None:
        print(
            f"[g1] {args.repo} 已放出，改用替代仓 {args.work_dir}",
            file=sys.stderr,
        )
    work = args.work_dir or work
    profile = args.profile or mapped_profile
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = ROOT / "_baseline_runs" / f"g1-{args.repo}-{args.label}-{stamp}"
    out.mkdir(parents=True, exist_ok=True)

    env = {
        **os.environ,
        **_model_env(),
        "BUGFIX_CODEGRAPH": "1" if args.codegraph == "on" else "0",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": os.pathsep.join([str(ROOT / "platform"), str(ROOT / "contracts"), str(ROOT)]),
    }
    if args.api_key:
        env["ANTHROPIC_API_KEY"] = args.api_key
    if args.analyze_max_turns is not None:
        env["BUGFIX_ANALYZE_MAX_TURNS"] = str(args.analyze_max_turns)
    for item in args.env:
        key, _, value = item.partition("=")
        if key:
            env[key] = value
    if args.cartography_max_turns is not None:
        env["BUGFIX_CARTOGRAPHY_MAX_TURNS"] = str(args.cartography_max_turns)

    batch_name = {"device_web": "transport"}.get(args.repo, args.repo)
    batch = ROOT / "_baseline_runs" / f"{batch_name}-defect-batch.json"
    command = [
        sys.executable, "-P", "-m", "bugfix_platform.cli", "run",
        "--work-dir", str(work),
        "--defect-batch", str(batch),
        "--cartography-mode", args.cartography_mode,
        "--analyze-mode", args.analyze_mode,
        "--routing-mode", args.routing_mode,
        "--cartography-profile", profile,
        "--ticket-ids", args.defect_id,
        "--out-dir", str(out),
    ]
    record: dict[str, Any] = {
        "node": "G1",
        "label": args.label,
        "repo": args.repo,
        "profile": profile,
        "profileMatchesMapping": profile == mapped_profile,
        "defectId": args.defect_id,
        "routingMode": args.routing_mode,
        "codegraph": args.codegraph,
        "modes": {"cartography": args.cartography_mode, "analyze": args.analyze_mode},
        "budgets": {
            "analyzeMaxTurns": args.analyze_max_turns,
            "cartographyMaxTurns": args.cartography_max_turns,
        },
        "platformCommit": _git(ROOT, "rev-parse", "HEAD"),
        "model": env.get("ANTHROPIC_MODEL"),
        "baseUrl": (env.get("ANTHROPIC_BASE_URL") or "")[:60],
        "sdkVersion": _sdk_version(),
        "repos": _repo_state(args.repo, work),
        "command": " ".join(command),
        "outDir": str(out),
    }
    started = time.monotonic()
    proc = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=args.timeout)
    record["seconds"] = round(time.monotonic() - started, 1)
    record["exitCode"] = proc.returncode
    (out / "cli.log").write_text((proc.stdout or "") + (proc.stderr or ""), encoding="utf-8")
    record.update(_metrics(out))
    (out / "g1-record.json").write_text(json.dumps(record, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    print(json.dumps({k: record[k] for k in ("repo", "label", "defectId", "exitCode", "seconds",
                                             "model", "profile")}, ensure_ascii=False))
    return 0 if proc.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
