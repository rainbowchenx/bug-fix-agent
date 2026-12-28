"""平台 CLI（``bugfix-platform`` console script）。

子命令
------
- ``run``：LangGraph Agent-2→3（需要已有 ``--defect-batch``）。
- ``feedback``：把用户反馈 JSON 导入产物根（不自动开下一轮）。
- ``resume``：按已落盘 attempt / revision 决定续接或新开。
- ``serve``：回环上的 FastAPI S4 壳。
- ``version``：打印包版本。

Agent-1 的 ``prepare-batch`` / ``apply-review`` 在 ``bugfix-agent``，不在这里。
"""

from __future__ import annotations

from bugfix_contracts.env import load_env_file
from bugfix_platform.sdk.project_mcp import ProjectMcpConfigError
from bugfix_platform.sdk.trace import TraceMode, trace_output
from bugfix_platform.workflow.persist import render_analysis_markdown

import argparse
import json
import sys
from pathlib import Path


def _cmd_feedback(root: str, file: str) -> int:
    from bugfix_platform.workflow.resume import import_run_feedback

    revision = import_run_feedback(Path(root), Path(file))
    print(json.dumps(revision.model_dump(), ensure_ascii=False, indent=2))
    return 0


def _cmd_resume(
    root: str,
    defect_ids: list[str] | None,
    revision_id: str | None,
    apply_fix: bool = False,
    execute: bool = False,
    agent3_mcp_tools: list[str] | None = None,
    trace_mode: TraceMode | None = None,
    extra_skill_dirs: list[str] | None = None,
    repair_skill_path: str | None = None,
    agent3_max_turns: int | None = None,
) -> int:
    from bugfix_platform.workflow.resume import (
        AttemptStoreBusy, ResumeRequestError, SessionDecision, resume_defect, resume_defects,
    )

    def print_decision(decision: SessionDecision) -> None:
        print(json.dumps(
            {"action": decision.action, "sessionId": decision.sessionId, "reason": decision.reason},
            ensure_ascii=False, indent=2,
        ))

    try:
        with trace_output(trace_mode) as display:
            if defect_ids and len(defect_ids) == 1:
                # 单票保留 revision_id 语义
                report = resume_defect(
                    Path(root), defect_ids[0], revision_id, apply_fix=apply_fix, execute=execute,
                    on_decision=print_decision, agent3_mcp_tools=agent3_mcp_tools or (),
                    extra_skill_dirs=extra_skill_dirs,
                    repair_skill_path=repair_skill_path, agent3_max_turns=agent3_max_turns,
                )
            else:
                if revision_id is not None:
                    print("--revision-id 只对单票有效：请同时只给一个 --defect-id", file=sys.stderr)
                    return 1
                report = resume_defects(
                    Path(root), defect_ids, apply_fix=apply_fix, execute=execute,
                    on_decision=print_decision, agent3_mcp_tools=agent3_mcp_tools or (),
                    extra_skill_dirs=extra_skill_dirs,
                    repair_skill_path=repair_skill_path, agent3_max_turns=agent3_max_turns,
                )
            if display.mode == "detailed" and report is not None:
                display.write("\n" + render_analysis_markdown(report, root=Path(root)))
    except (AttemptStoreBusy, ResumeRequestError, ProjectMcpConfigError) as err:
        print(str(err), file=sys.stderr)
        return 1
    return 0


def _langfuse_runs(path: str) -> list[Path]:
    target = Path(path)
    if (target / "run-identity.json").is_file() or (target / "logs").is_dir() or (target / "analysis-report.json").is_file():
        return [target]
    if target.is_dir():
        return sorted(p for p in target.iterdir() if p.is_dir() and (p / "run-identity.json").is_file())
    return []


def _cmd_langfuse(args: argparse.Namespace) -> int:
    from bugfix_platform.sdk.langfuse_export import (
        config_from_env, prune_logs, read_sync, ship_run,
    )

    runs = _langfuse_runs(args.path)
    if not runs:
        print(f"no run artifacts under {args.path}", file=sys.stderr)
        return 2
    if args.cmd == "langfuse-prune":
        results = []
        for run in runs:
            status = read_sync(run).get("status")
            if status != "synced" and not args.force:
                results.append({"run": run.name, "status": status or "pending", "pruned": []})
                continue
            removed = prune_logs(run, dry_run=bool(args.dry_run), force=args.force)
            results.append({"run": run.name, "pruned": removed})
        print(json.dumps({"runs": results}, ensure_ascii=False, indent=2))
        return 0
    if config_from_env() is None:
        print("Langfuse not configured (LANGFUSE_BASE_URL / LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY)", file=sys.stderr)
        return 2
    results = []
    for run in runs:
        status = ship_run(run, force=bool(args.force))
        if args.prune_logs and status.get("status") == "synced":
            removed = prune_logs(run)
            status = {**status, "prunedFiles": removed}
        results.append({"run": run.name, **status})
    print(json.dumps({"runs": results}, ensure_ascii=False, indent=2))
    return 0 if all(item.get("status") in {"synced", "sent_unverified", "empty"} for item in results) else 1


def main(argv: list[str] | None = None) -> int:
    # README 让用户 `cp .env.example .env`；不在这里读的话那个文件是摆设。
    # 已存在的环境变量优先，平台注入的值不会被仓里的 .env 覆盖。
    load_env_file()
    parser = argparse.ArgumentParser(
        prog="bugfix-platform",
        description="LangGraph Agent-2→3 (requires defect-batch from Agent-1)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_p = sub.add_parser(
        "run",
        help="使用 SDK 调查并分析已准备的缺陷批次",
        description="产品线和筛选模式从批次读取。Agent-2 和 Agent-3 固定使用 SDK。",
    )
    run_p.add_argument(
        "--work-dir", required=True, action="append", metavar="DIR",
        help="业务仓库或多仓工作目录；electron_node 可重复指定多个代码仓",
    )
    # Old batch guards are still checked. Explicit offline jobs must never turn into paid runs.
    run_p.add_argument("--product-line", help=argparse.SUPPRESS)
    run_p.add_argument("--posture", choices=["alpha", "beta"], help=argparse.SUPPRESS)
    for name in ("--cartography-mode", "--analyze-mode"):
        run_p.add_argument(name, choices=["sdk"], help=argparse.SUPPRESS)
    run_p.add_argument(
        "--defect-batch",
        required=True,
        metavar="FILE", help="Agent-1 生成的缺陷批次 JSON",
    )
    run_p.add_argument(
        "--apply-fix",
        action="store_true",
        help="授权通过检查的票在隔离工作区内改码",
    )
    run_p.add_argument(
        "--cartography-profile",
        choices=["electron_node", "micro_frontend", "device_web", "unknown"],
        default=None,
        help="指定业务仓型，省略时为 unknown",
    )
    run_p.add_argument("--fix-branch", help="本次调查和修复的基线分支，例如 release/B 或 origin/release/B")
    run_p.add_argument("--ticket-ids", metavar="IDS", help="仅处理指定票号，多个用逗号分隔")
    run_p.add_argument("--out-dir", metavar="DIR", help="产物目录，默认写入工作目录下的 .bugfix-runs")
    run_p.add_argument("--resume-dir", metavar="DIR", help="复用指定目录中 Agent-2 已保存的调查进度")

    fb_p = sub.add_parser(
        "feedback",
        help="Import a feedback form or JSON file into an artifact root (no auto-run)",
    )
    fb_p.add_argument("--root", required=True, help="Artifact / report root")
    feedback_action = fb_p.add_mutually_exclusive_group(required=True)
    feedback_action.add_argument("--file", help="Filled feedback-form.md or feedback JSON")
    feedback_action.add_argument("--create-form", metavar="DEFECT_ID", help="Generate a ticket feedback form")

    resume_p = sub.add_parser(
        "resume",
        help="按已填写的反馈表或指定票号续跑 Agent-3",
    )
    resume_p.add_argument("--execute", action="store_true", help="执行续跑，省略时只预览")
    resume_p.add_argument("--root", required=True, help="Artifact / report root")
    resume_p.add_argument(
        "--defect-id",
        action="append",
        dest="defect_ids",
        default=None,
        help="指定票号，可重复。省略时处理所有已填反馈表的票。",
    )
    resume_p.add_argument(
        "--all-filled",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    resume_p.add_argument(
        "--revision-id",
        default=None,
        help="指定已导入的反馈版本，默认使用最新反馈",
    )
    resume_p.add_argument(
        "--apply-fix",
        action="store_true",
        help="本次续跑授权改码，需同时提供 --execute",
    )
    for parser_for_action in (run_p, resume_p):
        command = parser_for_action.add_argument_group("业务规则与调优（可选）")
        command.add_argument(
            "--skills-dir", action="append", dest="skills_dirs", metavar="DIR",
            help="共享的业务规则目录，可重复。也可设置 BUGFIX_SKILLS_DIR。",
        )
        command.add_argument("--repair-skill", metavar="NAME_OR_PATH",
                             help="指定 Agent-3 使用的可信修复规则")
        command.add_argument("--agent3-max-turns", type=int, metavar="N",
                             help="单票分析轮次预算，最小为 2")
        command.add_argument(
            "--trace-mode", choices=["off", "summary", "detailed"],
            help="日志详细程度，默认 summary",
        )
        command.add_argument(
            "--agent3-mcp-tool", action="append", default=[], metavar="MCP_TOOL",
            help="授权 Agent-3 使用指定的项目 MCP 工具，可重复",
        )

    commit_p = sub.add_parser("commit", help="Commit a staged Agent-3 candidate locally")
    commit_p.add_argument("--root", required=True, help="Artifact / report root")
    commit_p.add_argument("--defect-id", required=True)

    sync_p = sub.add_parser(
        "langfuse-sync",
        help="把运行日志同步到 Langfuse（不传文件；可选清理本地日志）",
    )
    sync_p.add_argument("path", help="产物目录，或包含多个运行目录的 .bugfix-runs 根")
    sync_p.add_argument("--force", action="store_true", help="已同步过也重新发送")
    sync_p.add_argument("--prune-logs", action="store_true", help="上传并校验通过后删除本地日志类文件")

    prune_p = sub.add_parser("langfuse-prune", help="删除已同步运行的本地日志类文件（需已 synced）")
    prune_p.add_argument("path", help="产物目录，或包含多个运行目录的 .bugfix-runs 根")
    prune_p.add_argument("--force", action="store_true", help="未同步也强制删除（慎用）")
    prune_p.add_argument("--dry-run", action="store_true", help="只列出待删文件")

    serve_p = sub.add_parser("serve", help="HTTP API (S4 FastAPI): POST/GET /v1/runs")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8787)

    ver = sub.add_parser("version")
    ver.set_defaults(cmd="version")

    args = parser.parse_args(argv)
    if args.cmd in {"run", "resume"} and args.agent3_max_turns is not None and args.agent3_max_turns < 2:
        parser.error("--agent3-max-turns must be at least 2")
    if args.cmd == "resume" and args.apply_fix and not args.execute:
        parser.error("续跑改码需要同时提供 --execute 和 --apply-fix")
    if args.cmd == "version":
        from bugfix_platform import __version__

        print(__version__)
        return 0

    if args.cmd == "serve":
        from bugfix_platform.http.app import run_server

        run_server(host=args.host, port=args.port)
        return 0

    if args.cmd == "commit":
        from bugfix_platform.workflow.commit import AttemptStoreBusy, commit_candidate

        try:
            sha = commit_candidate(Path(args.root), args.defect_id)
        except (OSError, ValueError, AttemptStoreBusy) as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps({"defectId": args.defect_id, "commitSha": sha}))
        return 0

    if args.cmd in {"langfuse-sync", "langfuse-prune"}:
        return _cmd_langfuse(args)

    if args.cmd == "feedback":
        if args.create_form is not None:
            from bugfix_platform.workflow.resume import AttemptStoreBusy, create_feedback_form

            try:
                print(create_feedback_form(Path(args.root), args.create_form))
            except (OSError, ValueError, AttemptStoreBusy) as err:
                print(str(err), file=sys.stderr)
                return 1
            return 0
        return _cmd_feedback(args.root, args.file)

    if args.cmd == "resume":
        ids = args.defect_ids
        if args.all_filled:
            if ids:
                print("--all-filled 与 --defect-id 不能同时使用", file=sys.stderr)
                return 1
            ids = None
        mcp_kwargs = {"agent3_mcp_tools": args.agent3_mcp_tool} if args.agent3_mcp_tool else {}
        if args.trace_mode is not None:
            mcp_kwargs["trace_mode"] = args.trace_mode
        if args.skills_dirs:
            mcp_kwargs["extra_skill_dirs"] = args.skills_dirs
        if args.repair_skill:
            mcp_kwargs["repair_skill_path"] = args.repair_skill
        if args.agent3_max_turns is not None:
            mcp_kwargs["agent3_max_turns"] = args.agent3_max_turns
        return _cmd_resume(
            args.root,
            ids,
            args.revision_id,
            apply_fix=bool(getattr(args, "apply_fix", False)),
            execute=bool(args.execute),
            **mcp_kwargs,
        )

    if args.cmd != "run":  # pragma: no cover
        raise SystemExit(f"unknown command: {args.cmd}")

    from bugfix_platform.workflow import run_three_agent_workflow

    work_dir_values = args.work_dir or []
    work_dir = work_dir_values[0] if len(work_dir_values) == 1 else work_dir_values
    with trace_output(args.trace_mode) as display:
        result = run_three_agent_workflow(
            work_dir=work_dir,
            product_line=args.product_line,
            defect_batch=args.defect_batch,
            posture=args.posture,
            apply_fix=True if args.apply_fix else None,
            cartography_profile=args.cartography_profile,
            fix_branch=args.fix_branch,
            extra_skill_dirs=args.skills_dirs,
            repair_skill_path=args.repair_skill,
            agent3_max_turns=args.agent3_max_turns,
            agent3_mcp_tools=args.agent3_mcp_tool,
            artifact_dir=args.out_dir,
            resume_dir=getattr(args, "resume_dir", None),
            ticket_ids=args.ticket_ids.split(",") if args.ticket_ids and args.ticket_ids.strip() else None,
        )
        if display.mode == "detailed" and result.artifacts.analysis_report is not None:
            display.write("\n" + render_analysis_markdown(
                result.artifacts.analysis_report, root=Path(result.artifact_dir) if result.artifact_dir else None,
            ))
    payload = {
        "ok": result.ok,
        "stage": result.stage,
        "error": result.error,
        "artifactDir": result.artifact_dir,
        "funnel": result.artifacts.defect_batch.funnel if result.artifacts.defect_batch else None,
        "profile": (
            result.artifacts.code_knowledge.cartographyProfile
            if result.artifacts.code_knowledge
            else None
        ),
        "summary": (
            result.artifacts.analysis_report.summary.model_dump()
            if result.artifacts.analysis_report and result.artifacts.analysis_report.summary
            else None
        ),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))

    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
