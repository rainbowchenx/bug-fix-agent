"""活仓零成本全链体检：heuristic 建图 + heuristic 分析 + 自适应分级。

不花钱（零 SDK、零建图索引），只验证：真实仓上不炸、分级分布合理、
账本/验证等级/定位耗时真的落盘。产物写 ``_baseline_runs/live-<模式>/<仓>``。

仓清单跟着冻结基线走：``transport`` 已放出（见 ``frozen-baseline.json`` 的
``releasedAt``），所以这里只剩 hct 与 led。要用它跑得先重新冻结。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEMO = Path(r"E:\working_code_webfront\bug-fix-demo-project")
REPOS = [
    ("hct", DEMO / "hct", "micro_frontend"),
    ("led", DEMO / "led", "electron_node"),
]


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "adaptive"
    out_root = Path(os.environ.get("BUGFIX_LIVE_REPO_OUT") or ROOT / "_baseline_runs" / f"live-{mode}")
    # -P 不把 cwd 放进 sys.path：必须显式指到工作树，否则跑的是已装的旧包。
    env = {
        **os.environ,
        "BUGFIX_CODEGRAPH": "0",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": os.pathsep.join([str(ROOT / "platform"), str(ROOT / "contracts"), str(ROOT)]),
    }
    summary = {"routingMode": mode, "runs": []}
    for name, work, profile in REPOS:
        out = out_root / name
        out.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        proc = subprocess.run(
            [sys.executable, "-P", "-m", "bugfix_platform.cli", "run",
             "--work-dir", str(work),
             "--defect-batch", str(ROOT / "_baseline_runs" / f"{name}-defect-batch.json"),
             "--cartography-mode", "heuristic",
             "--analyze-mode", "heuristic",
             "--routing-mode", mode,
             "--cartography-profile", profile,
             "--out-dir", str(out)],
            cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        (out / "cli.log").write_text((proc.stdout or "") + (proc.stderr or ""), encoding="utf-8")
        seconds = round(time.monotonic() - started, 1)
        entry = {"name": name, "ok": proc.returncode == 0, "seconds": seconds, "outDir": str(out)}
        knowledge = out / "code-knowledge.json"
        report = out / "analysis-report.json"
        if knowledge.is_file():
            data = json.loads(knowledge.read_text(encoding="utf-8"))
            routing = (data.get("investigationProgress") or {}).get("routing") or {}
            entry["routing"] = {
                "mode": routing.get("mode"),
                "distribution": routing.get("distribution"),
                "delegated": len(routing.get("delegated") or []),
                "localizeSeconds": routing.get("localizeSeconds"),
            }
            entry["gaps"] = (data.get("architecture") or {}).get("gaps")
            entry["boundaries"] = {
                m.get("role"): m.get("boundary") for m in (data.get("architecture") or {}).get("modules") or []
            }
            entry["timings"] = data.get("investigationProgress", {}).get("timings")
        if report.is_file():
            data = json.loads(report.read_text(encoding="utf-8"))
            tickets = data.get("tickets") or []
            entry["tickets"] = len(tickets)
            entry["outcomes"] = data.get("summary", {}).get("byOutcome")
            entry["verification"] = {
                t["defectId"]: (t.get("verificationCoverage") or {}).get("minLevel")
                for t in tickets
            }
            entry["ledger"] = {
                t["defectId"]: sorted((t.get("decisionLedger") or {}).get("elapsedByKind") or {})
                for t in tickets
            }
            entry["routes"] = {
                t["defectId"]: (t.get("routeDecision") or {}).get("level") for t in tickets
            }
        summary["runs"].append(entry)
        print(json.dumps(entry, ensure_ascii=False))
    (out_root / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 0 if all(run["ok"] for run in summary["runs"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
