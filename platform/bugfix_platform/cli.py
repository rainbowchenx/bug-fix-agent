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
    repair_skill_path: str | None = None,
    extra_skill_dirs: list[str] | None = None,
    trace_mode: TraceMode | None = None,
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
                    repair_skill_path=repair_skill_path,
                    extra_skill_dirs=extra_skill_dirs or (),
                )
            else:
                if revision_id is not None:
                    print("--revision-id 只对单票有效：请同时只给一个 --defect-id", file=sys.stderr)
                    return 1
                report = resume_defects(
                    Path(root), defect_ids, apply_fix=apply_fix, execute=execute,
                    on_decision=print_decision, agent3_mcp_tools=agent3_mcp_tools or (),
                    repair_skill_path=repair_skill_path,
                    extra_skill_dirs=extra_skill_dirs or (),
                )
            if display.mode == "detailed" and report is not None:
                display.write("\n" + render_analysis_markdown(report))
    except (AttemptStoreBusy, ResumeRequestError, ProjectMcpConfigError) as err:
        print(str(err), file=sys.stderr)
        return 1
    return 0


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
        help="LangGraph Agent-2→3 (requires defect-batch from prepare-batch / skill)",
    )
    run_p.add_argument("--work-dir", required=True)
    run_p.add_argument("--product-line", help="If supplied, must match defect-batch.productLine")
    run_p.add_argument(
        "--defect-batch",
        required=True,
        help="Path to defect-batch.json from Agent-1 prepare-batch",
    )
    run_p.add_argument("--posture", choices=["alpha", "beta"], help="If supplied, must match defect-batch.posture")
    run_p.add_argument("--open-mr", action="store_true")
    run_p.add_argument(
        "--apply-fix",
        action="store_true",
        help="Agent-3: after the report, run a worktree fix session (default off)",
    )
    run_p.add_argument("--skip-agent2", action="store_true")
    run_p.add_argument("--skip-agent3", action="store_true")
    run_p.add_argument(
        "--analyze-mode",
        choices=["heuristic", "sdk"],
        default=None,
        help="Agent-3 analyze: heuristic (default without API key) or Claude Agent SDK",
    )
    run_p.add_argument(
        "--cartography-mode",
        choices=["heuristic", "sdk"],
        default=None,
        help="Agent-2 cartography enrich: heuristic or Claude Agent SDK",
    )
    run_p.add_argument(
        "--routing-mode",
        choices=["off", "shadow", "adaptive"],
        default=None,
        help=(
            "Per-ticket leveling before Agent-2: off (default), "
            "shadow (decide and record, still investigate all), "
            "adaptive (L1 hands off without a model call)."
        ),
    )
    run_p.add_argument(
        "--cartography-profile",
        choices=["electron_node", "micro_frontend", "device_web", "unknown"],
        default=None,
        help=(
            "Agent-2 repo type (caller-supplied; not detected). "
            "Omit to leave cartographyProfile=unknown."
        ),
    )
    run_p.add_argument(
        "--skills-dir",
        action="append",
        default=None,
        dest="skills_dirs",
        metavar="DIR",
        help=(
            "Extra Agent-2/3 overlay skill root (repeatable). Merged after "
            ".claude/skills and workDir/.bugfix/skills; overlay outranks "
            "package SOP. Also reads BUGFIX_SKILLS_DIR."
        ),
    )
    run_p.add_argument("--out-dir", default=None, help="Write artifacts JSON here")
    run_p.add_argument("--resume-dir", default=None, help="Agent-2 progress journal to resume")
    run_p.add_argument("--ticket-ids", default=None, help="Comma-separated defect IDs to investigate/analyze")

    fb_p = sub.add_parser(
        "feedback",
        help="Import a feedback JSON file into an artifact root (no auto-run)",
    )
    fb_p.add_argument("--root", required=True, help="Artifact / report root")
    fb_p.add_argument("--file", required=True, help="Feedback JSON file")

    resume_p = sub.add_parser(
        "resume",
        help="Choose resume/new for one defect from stored attempt + imported revision",
    )
    resume_p.add_argument("--execute", action="store_true", help="Run another report-only analysis")
    resume_p.add_argument("--root", required=True, help="Artifact / report root")
    resume_p.add_argument(
        "--defect-id",
        action="append",
        dest="defect_ids",
        default=None,
        help="Defect to continue (repeatable). Omit to continue every ticket whose feedback form is filled.",
    )
    resume_p.add_argument(
        "--all-filled",
        action="store_true",
        help="Continue every ticket whose defects/<id>/feedback-form.md has user text",
    )
    resume_p.add_argument(
        "--revision-id",
        default=None,
        help="Imported InputRevision id; omit to use the latest feedback file",
    )
    resume_p.add_argument(
        "--apply-fix",
        action="store_true",
        help="Run the next analyze/edit/check turn after writing the session decision",
    )
    for command in (run_p, resume_p):
        command.add_argument(
            "--trace-mode", choices=["off", "summary", "detailed"],
            help="SDK progress on stderr; defaults to BUGFIX_TRACE or summary",
        )
        command.add_argument(
            "--agent3-mcp-tool", action="append", default=[], metavar="MCP_TOOL",
            help="Approve an exact mcp__<server>__<tool> from the business repo for this Agent 3 run (repeatable)",
        )
        command.add_argument(
            "--repair-skill",
            default=None,
            dest="repair_skill",
            metavar="PATH_OR_NAME",
            help="Required user repair Skill (file/dir/native name); inherited by follow-up and resume",
        )
    resume_p.add_argument(
        "--skills-dir",
        action="append",
        default=None,
        dest="skills_dirs",
        metavar="DIR",
        help="Extra overlay skill root for resume (repeatable); same as run --skills-dir",
    )

    commit_p = sub.add_parser("commit", help="Commit a staged Agent-3 candidate locally")
    commit_p.add_argument("--root", required=True, help="Artifact / report root")
    commit_p.add_argument("--defect-id", required=True)

    serve_p = sub.add_parser("serve", help="HTTP API (S4 FastAPI): POST/GET /v1/runs")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8787)

    ver = sub.add_parser("version")
    ver.set_defaults(cmd="version")

    args = parser.parse_args(argv)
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

    if args.cmd == "feedback":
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
        if getattr(args, "repair_skill", None):
            mcp_kwargs["repair_skill_path"] = args.repair_skill
        if getattr(args, "skills_dirs", None):
            mcp_kwargs["extra_skill_dirs"] = args.skills_dirs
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

    with trace_output(args.trace_mode) as display:
        result = run_three_agent_workflow(
            work_dir=args.work_dir,
            product_line=args.product_line,
            defect_batch=args.defect_batch,
            posture=args.posture,
            open_mr=args.open_mr,
            apply_fix=True if args.apply_fix else None,
            skip_agent2=args.skip_agent2,
            skip_agent3=args.skip_agent3,
            analyze_mode=args.analyze_mode,
            cartography_mode=args.cartography_mode,
            cartography_profile=args.cartography_profile,
            routing_mode=getattr(args, "routing_mode", None),
            extra_skill_dirs=args.skills_dirs,
            agent3_mcp_tools=args.agent3_mcp_tool,
            repair_skill_path=getattr(args, "repair_skill", None),
            artifact_dir=args.out_dir,
            resume_dir=getattr(args, "resume_dir", None),
            ticket_ids=[x for x in (args.ticket_ids or "").split(",") if x] or None,
        )
        if display.mode == "detailed" and result.artifacts.analysis_report is not None:
            display.write("\n" + render_analysis_markdown(result.artifacts.analysis_report))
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
