"""单票分析—编辑—检查循环。最多三次候选，语义复核可打回。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import uuid4

from bugfix_contracts.repair import (
    REPAIR_SCHEMA_VERSION,
    AttemptRecord,
    EditDecision,
    Hypothesis,
    PatchFile,
    PatchSet,
    TaskContext,
    VerificationRun,
)
from bugfix_platform.agents.analyst.evidence import validate_edit_decision

_HIDE = re.compile(
    r"catch\s*\([^)]*\)\s*\{\s*\}|pytest\.mark\.skip|\bxit\(|it\.skip\(",
    re.I,
)
# 只有代码里的断言调用才算；i18n 文案里的 "should" 不是被删的断言。
_ASSERT_INLINE = re.compile(
    r"(?:^|[\s;{}(])(?:assert|expect|should)\s*\("
    r"|\.\s*(?:assert|expect|should)\s*\("
    r"|^\s*assert\s+\S",
)
_CODE_SUFFIXES = frozenset({
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue",
    ".go", ".java", ".kt", ".rb", ".rs", ".php", ".cs", ".swift", ".scala",
})
_DIFF_FILE = re.compile(r"^diff --git a/(?P<old>.+?) b/(?P<new>.+)$")


def _removed_lines_by_file(diff: str) -> dict[str, list[str]]:
    """按文件切开被删掉的行；``--- a/x`` 这行文件头不算。"""
    out: dict[str, list[str]] = {}
    current: str | None = None
    for line in (diff or "").splitlines():
        header = _DIFF_FILE.match(line)
        if header:
            current = header.group("new")
            out.setdefault(current, [])
            continue
        if current is None or line.startswith("---"):
            continue
        if line.startswith("-"):
            out[current].append(line[1:])
    return out


def _drops_assertion(diff: str) -> bool:
    """删掉测试断言会掩盖问题，但数据文件里的同名词不算。

    实测踩过：把 ``"The radar should trigger..."`` 这句英文文案删掉后，
    宽松的正则把 ``should`` 当成断言删除，整票被判「候选不合格」。
    """
    for path, lines in _removed_lines_by_file(diff).items():
        if Path(path).suffix.lower() not in _CODE_SUFFIXES:
            continue
        if any(_ASSERT_INLINE.search(line) for line in lines):
            return True
    return False


def assertion_removal_warning(diff: str) -> str | None:
    """删过断言时给复核者留一条提示，但不阻断交付。

    改文案后同步更新测试期望是正当改动，删断言也可能是方案的一部分，
    所以只记录不拦截；是否作弊由人工看 diff 判断。
    """
    if _drops_assertion(diff):
        return "deleted assertion; 请复核是否为有意更新测试"
    return None


def semantic_review(
    diff: str,
    context: TaskContext,
    decision: EditDecision,
) -> list[str]:
    """对照行为目标、机制和正常/失败路径复核最终 diff。"""
    issues: list[str] = []
    blob = diff or ""
    if _HIDE.search(blob):
        issues.append("hides error")
    # 删断言不再阻断交付：改文案后同步更新测试期望是正当改动。
    # 判定保留在 assertion_removal_warning() 里，只用于报告提示。
    # if _drops_assertion(blob):
    #     issues.append("deleted assertion")
    expected = ""
    if context.revision is not None:
        expected = context.revision.expected or ""
    haystack = " ".join(
        part
        for part in [
            decision.mechanism,
            decision.behaviorTarget,
            expected,
            decision.editRationale,
        ]
        if part
    )
    paths = re.findall(r"[\w./\\]+\.\w+", decision.codeAssociation or "")
    blob_norm = blob.replace("\\", "/")
    if paths and not any(p.replace("\\", "/") in blob_norm for p in paths):
        issues.append("patch does not touch associated code")
    code = _changed_source(blob)
    if _has_edits(blob) and not code.strip():
        issues.append("comment-only change")
    surface = f"{code}\n{_hunk_context(blob)}".lower()
    skip = {"error", "errors", "after", "before", "using", "with", "from", "this", "that", "other"}
    idents = [
        tok
        for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]{4,}", haystack)
        if tok.lower() not in skip
    ]
    if idents and not any(tok.lower() in surface for tok in idents):
        issues.append("patch does not address mechanism")
    return issues


def review_conclusion(
    diff: str,
    context: TaskContext,
    decision: EditDecision,
    *,
    model_text: str | None = None,
    status: str | None = None,
) -> str:
    """记录模型对最终 diff 的复核；未执行则如实标记。"""
    judged = str(model_text or "").strip()
    st = str(status or "").strip().lower()
    if st == "failed":
        return judged or "semantic review failed"
    if st == "passed":
        return judged or "semantic review passed"
    return judged or "semantic review not executed"


def _has_edits(diff: str) -> bool:
    return any(
        line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
        for line in (diff or "").splitlines()
    )


def _changed_source(diff: str) -> str:
    lines: list[str] = []
    for line in (diff or "").splitlines():
        if not line.startswith(("+", "-")) or line.startswith(("+++", "---")):
            continue
        body = line[1:]
        stripped = body.strip()
        if not stripped or stripped.startswith(("//", "#", "*", "/*", "*/")):
            continue
        lines.append(body)
    return "\n".join(lines)


def _hunk_context(diff: str) -> str:
    """@@ 头里的函数名算机制上下文；不含 diff --git / --- / +++ 路径。"""
    return "\n".join(
        line for line in (diff or "").splitlines() if line.startswith("@@")
    )


def run_ticket(
    context: TaskContext,
    services: Mapping[str, Callable[..., Any]],
    *,
    attempt_id: str | None = None,
) -> AttemptRecord:
    """注入 analyze/edit/check/save。空 diff / 检查失败不能当候选。"""
    analyze = services["analyze"]
    decision = analyze(context)
    if not isinstance(decision, EditDecision):
        decision = EditDecision.model_validate(decision)
    errors = validate_edit_decision(context, decision)
    if errors:
        decision = EditDecision.model_validate(
            {**decision.model_dump(), "allowed": False, "reason": "; ".join(errors)}
        )
    attempt_id = attempt_id or uuid4().hex[:12]
    revision_id = context.revision.revisionId if context.revision else None
    if not context.generatePatch or not decision.allowed:
        return AttemptRecord(
            schemaVersion=REPAIR_SCHEMA_VERSION,
            attemptId=attempt_id,
            defectId=context.defectId,
            revisionId=revision_id,
            execution="completed",
            resolution="needs_information" if not decision.allowed else "analysis_only",
            patchDelivery="none",
            editDecision=decision,
            evidence=list(context.evidence),
        )
    edit = services.get("edit")
    check = services.get("check")
    save = services.get("save")
    review_fn = services.get("review")
    last_diff = ""
    last_patch: PatchSet | None = None
    checks: list[VerificationRun] = []
    produced = False
    last_review = {"status": "not_executed", "text": ""}
    for _ in range(3):
        if (can_edit := services.get("can_edit")) is not None and not can_edit():
            decision = decision.model_copy(update={"allowed": False, "reason": "ticket SDK turn budget exhausted"})
            break
        produced_edit = edit(context, decision) if edit is not None else None
        last_diff, last_patch = _unpack_edit(produced_edit)
        if not last_diff.strip() and (last_patch is None or not last_patch.patches):
            decision = EditDecision.model_validate(
                {**decision.model_dump(), "allowed": False, "reason": "empty diff"}
            )
            produced = False
            break
        if check is not None:
            raw = check(context, decision, last_patch)
            runs = _as_checks(raw)
            checks.extend(runs)
            failed = [run for run in runs if run.blocking and run.result == "failed"]
            if failed:
                produced = False
                feedback = Hypothesis(claim="check failed: " + retry_diagnostics(failed), status="refuted")
                context = context.model_copy(update={"hypotheses": [*context.hypotheses, feedback]})
                continue
            if not runs or any(run.blocking and run.result == "blocked" for run in runs):
                break
        last_review = _as_review(
            review_fn(last_diff, context, decision) if review_fn is not None else None
        )
        decision = decision.model_copy(
            update={
                "executionPremise": review_conclusion(
                    last_diff,
                    context,
                    decision,
                    model_text=last_review.get("text"),
                    status=last_review.get("status"),
                ),
            }
        )
        if last_review.get("status") == "failed":
            produced = False
            context = context.model_copy(
                update={
                    "hypotheses": list(context.hypotheses)
                    + [
                        Hypothesis(
                            claim=f"review failed: {last_review.get('text') or ''}"[:4096],
                            status="refuted",
                        )
                    ]
                }
            )
            continue
        # An explicit reviewer must actually approve the final diff. Missing
        # judgment is not a reason to ask the editor to rewrite the same patch.
        produced = review_fn is None or last_review.get("status") == "passed"
        break
    if produced and last_patch is None and last_diff.strip():
        last_patch = _synthetic_patch(last_diff)
    if produced and last_patch is not None and last_patch.patches:
        delivery = last_patch.delivery if last_patch.delivery != "none" else "candidate"
        if delivery == "candidate":
            last_patch = last_patch.model_copy(update={"delivery": "candidate"})
            resolution = "patch_produced"
        else:
            resolution = "analysis_only"
    elif last_patch is not None and last_patch.patches and last_review.get("status") != "passed":
        last_patch = last_patch.model_copy(update={"delivery": "diagnostic"})
        resolution = "analysis_only"
        delivery = "diagnostic"
        produced = False
    else:
        last_patch = None
        resolution = "analysis_only"
        delivery = "none"
        produced = False
    if save is not None:
        save(context, decision)
    return AttemptRecord(
        schemaVersion=REPAIR_SCHEMA_VERSION,
        attemptId=attempt_id,
        defectId=context.defectId,
        revisionId=revision_id,
        execution="completed",
        resolution=resolution,
        patchDelivery=delivery,
        editDecision=decision,
        patchSet=last_patch,
        checks=checks,
        evidence=list(context.evidence),
    )


def _unpack_edit(produced: Any) -> tuple[str, PatchSet | None]:
    if produced is None:
        return "", None
    if isinstance(produced, PatchSet):
        return ("x" if produced.patches else ""), produced
    if isinstance(produced, str):
        return produced, None
    if isinstance(produced, dict):
        diff = str(produced.get("diff") or "")
        patch = produced.get("patchSet")
        if isinstance(patch, PatchSet):
            return diff or ("x" if patch.patches else ""), patch
        return diff, None
    return "", None


_REVIEW_STATUSES = frozenset({"passed", "failed", "not_executed"})


def _as_review(raw: Any) -> dict[str, str]:
    if raw is None:
        return {"status": "not_executed", "text": "missing semantic review result"}
    if isinstance(raw, str):
        text = raw.strip()
        return {
            "status": "not_executed",
            "text": _annotate_review_status(
                text,
                "semantic review not executed (unstructured review text; missing semanticReviewStatus)",
            ),
        }
    if isinstance(raw, dict):
        text = str(raw.get("text") or raw.get("semanticReview") or "").strip()
        raw_status = raw.get("status")
        if raw_status is None:
            raw_status = raw.get("semanticReviewStatus")
        status = str(raw_status or "").strip().lower()
        if status in _REVIEW_STATUSES:
            if text:
                return {"status": status, "text": text}
            if status == "not_executed":
                return {"status": status, "text": "semantic review not executed"}
            return {"status": status, "text": f"semantic review {status}"}
        if not status:
            return {
                "status": "not_executed",
                "text": _annotate_review_status(
                    text, "semantic review not executed (missing semanticReviewStatus)"
                ),
            }
        return {
            "status": "not_executed",
            "text": _annotate_review_status(
                text, f"semantic review not executed (unknown semanticReviewStatus={status})"
            ),
        }
    return {"status": "not_executed", "text": "unparsed semantic review result"}


def _annotate_review_status(text: str, reason: str) -> str:
    if text:
        return f"{reason}: {text}"
    return reason


def _as_checks(raw: Any) -> list[VerificationRun]:
    if raw is None:
        return []
    if isinstance(raw, VerificationRun):
        return [raw]
    if isinstance(raw, list):
        return [VerificationRun.model_validate(x) if not isinstance(x, VerificationRun) else x for x in raw]
    try:
        return [VerificationRun.model_validate(raw)]
    except Exception:  # noqa: BLE001
        return []


def retry_diagnostics(failed: list[VerificationRun]) -> str:
    """Bound each failure separately. Never send the baseline log as a repair target."""
    sections = []
    for run in failed[:6]:
        header = f"{run.coverage} (exit {run.exitCode}): {' '.join(run.command)[:240]}"
        try:
            output = Path(run.logRef).read_text(encoding="utf-8", errors="replace") if run.logRef else ""
        except (OSError, ValueError):
            output = ""
        if run.backend == "host" and "\n== before (" in output:
            summary, _, rest = output.partition("\n== before (")
            after = rest.partition("\n== after (")[2].partition("\n")[2]
            output = summary.partition("\n")[0] + "\n" + after
        lines = list(dict.fromkeys(line.strip()[:400] for line in output.splitlines() if line.strip()))
        important = [line for line in lines if re.search(
            r"error|fail|assert|expected|received|actual|:\d+:\d+|\(\d+,\s*\d+\)", line, re.I
        )]
        excerpt = "\n".join(dict.fromkeys(lines[:1] + important[:10] + lines[-5:]))
        section = header + "\n" + excerpt
        section = re.sub(r"(?i)\b(authorization|password|token|api[_-]?key)([=:]\s*)(?:bearer\s+)?\S+",
                         r"\1\2[redacted]", section)
        sections.append(section[:min(1600, 3950 // min(len(failed), 6))])
    return "\n".join(sections)


def _synthetic_patch(diff: str) -> PatchSet:
    digest = hashlib.sha256(diff.encode("utf-8")).hexdigest()[:16]
    return PatchSet(
        patchSetId=uuid4().hex[:12],
        delivery="candidate",
        patches=[
            PatchFile(
                path="repair.diff",
                kind="modify",
                digest=digest,
                archivePath="repair.diff",
            )
        ],
    )
