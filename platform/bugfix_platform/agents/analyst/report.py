"""中文报告只展示已落盘的事实，不调用模型推算状态或成功率。"""

from __future__ import annotations

from collections import Counter
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import quote

from bugfix_contracts.analysis_report import AnalysisReport, TicketSlice
from bugfix_platform.agents.analyst.analysis_store import form_attempt_id, needs_feedback_form
from bugfix_platform.sdk.acceptance import acceptance_target


def resume_failure_reason(outcome: str, delivery_error: str | None, blocker_detail: str | None) -> str | None:
    if delivery_error:
        return delivery_error
    if outcome == "other_blocked":
        return blocker_detail or "retry failed"
    return None


_LABELS = {
    "outside_workspace": "非当前仓库职责", "already_fixed": "当前版本已修复",
    "already_satisfied": "当前实现已满足目标", "expected_behavior": "符合业务规范",
    "no_change_needed": "当前无需改码", "needs_ticket_info": "缺少必要信息",
    "needs_design_input": "业务目标待明确", "needs_test_env": "缺少验证环境",
    "not_code": "非代码问题", "config_or_dependency": "配置或依赖问题",
    "unlocalized": "尚未定位", "other_blocked": "分析受阻", "plan_only": "仅有方案",
    "duplicate": "重复票", "excluded": "已排除", "security": "安全类分流", "hard_reject": "已筛除",
}
_VERIFY = {"passed": "通过", "failed": "失败", "blocked": "受阻", "skipped": "未验证",
           "not_run": "未执行", "not_applicable": "不适用"}
_CHECK = {"test": "单元测试", "syntax": "语法", "compile": "编译", "lint": "代码规范"}
_ERRORS = {
    "Missing semantic review of the final diff": "最终改动缺少有效的语义复核",
    "Verification of the final candidate was blocked by the environment": "当前环境无法完成补丁验证",
    "No applicable verification ran for the final candidate": "没有可执行的适用检查",
    "Verification of the final candidate failed": "最终补丁检查失败",
    "Candidate did not pass the delivery gates": "候选补丁未通过交付检查",
}
_COMMITTED = "已提交修复候选"
_GROUPS = ("已提交的修复候选", "尚未交付", "当前无需本地改码", "其他分流")


def _plain(value: Any, limit: int = 320) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    return escape(text, quote=False).replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")


def _status(item: dict) -> tuple[int, str]:
    outcome = item.get("outcome")
    reason = (item.get("blockers") or {}).get("kind")
    if outcome == "patch_ready" and item.get("repairShas") and not item.get("deliveryError") and not item.get("diagnosticPatch"):
        return 0, _COMMITTED
    if item.get("deliveryError") or item.get("diagnosticPatch"):
        return 1, "改码未交付"
    if outcome == "patch_ready":
        return 1, "已生成补丁，未提交"
    if outcome == "no_change_needed":
        return 2, _LABELS.get(reason, _LABELS[outcome])
    if outcome == "outside_workspace":
        return 2, _LABELS[outcome]
    if reason in {"duplicate", "excluded", "hard_reject", "security"}:
        return 3, _LABELS[reason]
    if outcome in {"not_code", "config_or_dependency"}:
        return 3, _LABELS[outcome]
    return 1, _LABELS.get(outcome, item.get("resolution") or "待核查")


def _link(path: str, label: str, root: Path | None) -> str:
    file = Path(path)
    if root:
        absolute = file.resolve() if file.is_absolute() or file.is_file() else (root / file).resolve()
        if absolute.is_relative_to(root.resolve()) and absolute.is_file():
            return f"[{label}]({quote(absolute.relative_to(root.resolve()).as_posix())})"
    return f"{label} `{_plain(path)}`"


def _verification_label(item: dict) -> str:
    status = _VERIFY.get(item.get("verifyStatus"), "未执行")
    checks = (item.get("suggestedVerify") or {}).get("commands") or []
    if item.get("verifyStatus") == "passed" and any(
        cmd.get("finalCandidate", True) and cmd.get("reason") == "baseline_unavailable" for cmd in checks
    ):
        return "通过，部分项目检查不可用"
    return status


def _details(item: dict, index: int, root: Path | None) -> str:
    group, status = _status(item)
    ticket = item.get("ticket") or {}
    did = item["defectId"]
    cause = item.get("rootCause") or {}
    blockers = item.get("blockers") or {}
    proposed = item.get("proposedFix") or {}
    patch = item.get("patch") or {}
    lines = [f'<a id="ticket-{index}"></a>', "", f"### {_plain(did)} · {_plain(ticket.get('title') or status)}",
             "", f"**{status}**　验证{_verification_label(item)}"]

    def field(label: str, value: Any) -> None:
        if value:
            lines.extend(["", f"**{label}**　{_plain(value)}"])

    error = item.get("deliveryError")
    field("未交付原因", _ERRORS.get(error, error))
    if blockers.get("detail") and blockers["detail"] != error:
        field("判断依据" if group in {2, 3} else "当前情况", blockers["detail"])
    if group != 3:
        field("验收目标", acceptance_target(TicketSlice.model_validate(ticket)))
    if cause.get("summary") != blockers.get("detail") and item.get("outcome") != "needs_ticket_info":
        field("判断" if group else "问题原因", cause.get("summary"))
    if group == 2:
        for reason in (cause.get("ruledOut") or [])[:2]:
            field("已排除", reason)
        for claim in cause.get("claims") or []:
            if claim.get("role") == "conclusion" and claim.get("statement") != cause.get("summary"):
                field("证据说明", claim.get("statement"))
    if item.get("outcome") in {"patch_ready", "plan_only"}:
        field("修复方案", proposed.get("summary"))
    files = proposed.get("targetFiles") or []
    if files:
        field("修改文件" if patch else "计划涉及", "、".join(files))
    elif group == 2 or item.get("outcome") == "unlocalized":
        paths = [str(Path(c.get("repoPath") or ".") / c["path"]).replace("\\", "/")
                 for c in (item.get("localization") or {}).get("candidates") or [] if c.get("path")]
        field("调查位置", "、".join(dict.fromkeys(paths)))
    if item.get("repairShas"):
        field("隔离分支提交", "、".join(f"{repo} `{sha[:8]}`" for repo, sha in item["repairShas"].items()))
    for record, label in ((patch, "查看补丁"), (item.get("diagnosticPatch") or {}, "诊断补丁")):
        if record.get("path"):
            lines.extend(["", _link(record["path"], label, root)])

    verify = item.get("suggestedVerify") or {}
    checks = [cmd for cmd in verify.get("commands") or [] if cmd.get("finalCandidate", True)]
    if checks:
        lines.extend(["", "| 检查 | 结果 | 命令与记录 |", "|---|---|---|"])
        for cmd in checks:
            coverage = cmd.get("coverage")
            name = _CHECK.get(coverage, coverage or "项目检查")
            command = _plain(" ".join(cmd.get("command") or []), 100)
            status_text = _VERIFY.get(cmd.get("result"), "未知")
            note = (cmd.get("note") or "").partition("\n")[0]
            if cmd.get("reason") == "baseline_unavailable":
                status_text = "修改前不可用，不阻止提交"
            elif note.startswith("test failed before, passed after"):
                status_text = "修复前失败，修复后通过"
            elif note.startswith("failed before the change too"):
                status_text = "已有报错，未新增"
            elif note == "no tests executed":
                status_text = "受阻，没有执行到测试用例"
            elif note.startswith("existing failing tests"):
                status_text = "受阻，原有测试仍失败"
            elif note.startswith("new problems introduced"):
                status_text = "失败，出现新增报错"
            elif note.startswith("check could not be executed"):
                status_text = "受阻，检查命令无法执行"
            if cmd.get("logRef") and cmd.get("result") != "passed":
                command += " · " + _link(cmd["logRef"], "日志", root)
            lines.append(f"| {_plain(name)} | {status_text} | {command} |")
    for step in (verify.get("steps") or [])[:3]:
        if not step.startswith("check not executed ("):
            field("验收建议", step)
    missing = [m for m in blockers.get("missingInfo") or [] if m != blockers.get("detail")]
    field("缺少的信息", "、".join(missing))
    if item.get("attemptId"):
        path = f"defects/{did}/feedback-form.md"
        if root is None and needs_feedback_form(item):
            lines.extend(["", f"[补充或修订信息]({quote(path)})"])
        elif root and (root / path).is_file():
            if form_attempt_id(root / path) == item["attemptId"]:
                lines.extend(["", f"[补充或修订信息]({quote(path)})"])
            else:
                lines.extend(["", "旧表单已保留，原答案需复核后再使用。"])
                template = f"defects/{did}/attempts/{item['attemptId']}/feedback-form.md"
                if (root / template).is_file():
                    lines.extend(["", f"[本轮反馈模板]({quote(template)})"])
    return "\n".join(lines)


def render_analysis_markdown(report: AnalysisReport, *, root: Path | None = None,
                             limit: int | None = None) -> str:
    return render_report(report.model_dump(), root=root, limit=limit)


def render_report(report: dict[str, Any], *, root: Path | None = None, limit: int | None = None) -> str:
    tickets = report.get("tickets") or []
    counts = Counter(_status(t)[1] for t in tickets)
    product = _plain(report.get("productLine") or report.get("batchId"))
    head = [f"# 缺陷修复报告 · {product}", "",
            f"共处理 **{len(tickets)}** 张票，其中 **{counts[_COMMITTED]}** 张已提交修复候选。"]
    if branch := report.get("batchBranch"):
        head.extend(["", f"隔离分支 `{_plain(branch)}`。提交结果仍需业务验收。"])
    elif report.get("applyFix") is False:
        head.extend(["", "本次仅分析，未启用自动改码。"])
    head.extend(["", "| 处理结果 | 票数 |", "|---|---:|"])
    head.extend(f"| {_plain(label)} | {count} |" for label, count in counts.items())
    sections = ["\n".join(head)]
    if tickets:
        rows = ["## 缺陷处理清单", "", "| 票号 | 缺陷描述 | 处理结果 | 验证 |", "|---|---|---|---|"]
        for index, item in enumerate(tickets, 1):
            title = _plain((item.get("ticket") or {}).get("title"), 64) or "未提供标题"
            did = _plain(item["defectId"])
            link = did if limit else f"[{did}](#ticket-{index})"
            result = _verification_label(item)
            rows.append(f"| {link} | {title} | {_plain(_status(item)[1])} | {result} |")
        sections.append("\n".join(rows))
    for group, label in enumerate(_GROUPS):
        first = True
        for index, item in enumerate(tickets, 1):
            if _status(item)[0] == group:
                sections.append((f"## {label}\n\n" if first else "") + _details(item, index, root))
                first = False
    if worktree := report.get("batchWorktree"):
        appendix = ["## 工作区与清理", "", f"工作区 `{_plain(worktree)}`。平台保留隔离分支和工作区供检查。"]
        if commands := report.get("batchWorktreeCleanup"):
            appendix.extend(["", "验收后可按子仓到父仓的顺序手动清理工作区。分支会保留。", "",
                             "```sh", *commands, "```"])
        sections.append("\n".join(appendix))
    if limit is not None:
        footer = "\n\n报告预览已截断，完整报告见产物目录的 analysis-report.md。"
        if sum(len(part) + 2 for part in sections) - 1 > limit:
            preview = ""
            for part in sections:
                if len(preview) + len(part) + 2 + len(footer) > limit:
                    break
                preview += ("\n\n" if preview else "") + part
            return (preview + footer).strip() if limit >= len(footer) else ""
    return "\n\n".join(sections).strip() + "\n"
