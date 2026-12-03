"""T07：隐藏错误不能当合格候选；基线已通过的测试不算修复证据。"""

from __future__ import annotations

from bugfix_contracts.repair import EditDecision, Evidence, InputRevision, TaskContext, VerificationRun
from bugfix_platform.agents.analyst.loop import (
    _as_review, assertion_removal_warning, run_ticket, semantic_review,
)


def _ctx() -> TaskContext:
    return TaskContext(
        defectId="D1",
        generatePatch=True,
        evidence=[
            Evidence(
                evidenceId="e1",
                category="code_observation",
                summary="read src/a.ts",
                path="src/a.ts",
                validity="valid",
            )
        ],
    )


def test_hiding_error_is_not_candidate():
    issues = semantic_review(
        "diff --git a/src/a.ts b/src/a.ts\n"
        "+try { foo() } catch (e) {}\n",
        TaskContext(defectId="D1"),
        EditDecision(allowed=True, mechanism="x"),
    )
    assert "hides error" in issues


def test_i18n_wording_is_not_a_deleted_assertion():
    """英文文案里的 should / expect 不是被删的测试断言。

    实测踩过：改写 ``"The radar should trigger before video..."`` 这句提示时，
    旧正则把 ``should`` 当成断言删除，整票 35 个文件的候选全被判不合格。
    """
    diff = (
        "diff --git a/src/Common/static/i18n/en_US/Common.json b/src/Common/static/i18n/en_US/Common.json\n"
        "--- a/src/Common/static/i18n/en_US/Common.json\n"
        "+++ b/src/Common/static/i18n/en_US/Common.json\n"
        "@@ -5112 +5112 @@\n"
        '-  "followCloselDetWarmTips": "The radar should trigger before video for backward construction.",\n'
        '+  "followCloselDetWarmTips": "When the camera is mounted backward, make sure the radar triggers first.",\n'
        '-  "unexpectedError": "unexpected error",\n'
    )
    decision = EditDecision(
        allowed=True,
        behaviorTarget="提示文案可读",
        codeAssociation="src/Common/static/i18n/en_US/Common.json",
        mechanism="提示文案主语缺失",
        editRationale="补全主语与术语",
        evidenceRefs=[],
    )
    ctx = TaskContext(
        defectId="D1",
        revision=InputRevision(revisionId="D1:v0", defectId="D1", expected="提示文案可读"),
    )
    assert semantic_review(diff, ctx, decision) == []


def test_real_deleted_assertion_is_reported_not_blocking():
    """删断言只留提示，不阻断交付。

    改文案后同步更新测试期望是正当改动；是否作弊由人工看 diff 判断。
    """
    for removed in ("-expect(el.text).toBe('ok')", "-assert total == 3", "-should(visible).be(true)"):
        diff = f"diff --git a/tests/a.test.ts b/tests/a.test.ts\n{removed}\n"
        warning = assertion_removal_warning(diff)
        assert warning and "deleted assertion" in warning, removed
        # 不进入阻断列表
        assert "deleted assertion" not in semantic_review(
            diff, TaskContext(defectId="D1"), EditDecision(allowed=True, mechanism="x")
        ), removed


def test_assertion_word_in_comment_or_string_is_not_an_assertion():
    diff = (
        "diff --git a/src/a.ts b/src/a.ts\n"
        "-// this should not run twice\n"
        "-const msg = 'assert failed';\n"
    )
    assert assertion_removal_warning(diff) is None
    assert "deleted assertion" not in semantic_review(
        diff, TaskContext(defectId="D1"), EditDecision(allowed=True, mechanism="x")
    )


def test_semantic_review_uses_behavior_target_and_mechanism():
    ctx = TaskContext(
        defectId="D1",
        revision=InputRevision(
            revisionId="D1:v0",
            defectId="D1",
            observed="silent fail",
            expected="show error toast",
        ),
    )
    decision = EditDecision(
        allowed=True,
        behaviorTarget="show error toast",
        codeAssociation="src/a.ts:handleFail",
        mechanism="handleFail swallows the error",
        editRationale="rethrow",
        evidenceRefs=["e1"],
    )
    unrelated = semantic_review(
        "diff --git a/src/unrelated.ts b/src/unrelated.ts\n+console.log('ok');\n",
        ctx,
        decision,
    )
    assert unrelated
    related = semantic_review(
        "diff --git a/src/a.ts b/src/a.ts\n"
        "@@ handleFail\n"
        "-catch (e) { /* swallow */ }\n"
        "+catch (e) { showToast(e); throw e; }\n",
        ctx,
        decision,
    )
    assert related == []
    path_only = semantic_review(
        "diff --git a/src/a.ts b/src/a.ts\n"
        "+console.log('debug');\n",
        ctx,
        decision,
    )
    assert path_only, "touching the associated file is not enough without the cited mechanism"
    comment_only = semantic_review(
        "diff --git a/src/a.ts b/src/a.ts\n"
        "--- a/src/a.ts\n"
        "+++ b/src/a.ts\n"
        "@@ handleFail\n"
        " function handleFail() { return; }\n"
        "+// handleFail swallows the error\n",
        ctx,
        decision,
    )
    assert comment_only, "comment-only edits must not pass semantic review"


def test_baseline_already_passing_is_not_repair_evidence():
    check = VerificationRun.model_validate(
        {
            "command": ["pytest", "tests/test_foo.py"],
            "cwd": "work",
            "result": "passed",
            "exitCode": 0,
            "coverage": "baseline_already_passed",
        }
    )
    assert check.coverage != "defect_fix_evidence"


def test_empty_diff_is_not_candidate():
    ctx = _ctx()

    def analyze(_context):
        return EditDecision(
            behaviorTarget="btn",
            codeAssociation="src/a.ts",
            mechanism="null check missing",
            editRationale="guard",
            evidenceRefs=["e1"],
            allowed=True,
        )

    record = run_ticket(
        ctx,
        {
            "analyze": analyze,
            "edit": lambda *_a, **_k: "",
            "check": lambda *_a, **_k: VerificationRun(
                command=["pytest"], result="passed", exitCode=0
            ),
        },
    )
    assert record.patchDelivery != "candidate"
    assert record.resolution != "patch_produced"


def test_failed_check_retries_up_to_three_times():
    ctx = _ctx()
    calls = {"edit": 0, "check": 0}

    def analyze(_context):
        return EditDecision(
            behaviorTarget="btn",
            codeAssociation="src/a.ts",
            mechanism="null check missing",
            editRationale="guard",
            evidenceRefs=["e1"],
            allowed=True,
        )

    def edit(_context, _decision):
        calls["edit"] += 1
        return "diff --git a/src/a.ts b/src/a.ts\n+return x; // null check\n"

    def check(_context, _decision, *_rest):
        calls["check"] += 1
        return VerificationRun(command=["pytest"], result="failed", exitCode=1)

    record = run_ticket(ctx, {"analyze": analyze, "edit": edit, "check": check})
    assert calls["edit"] == 3
    assert calls["check"] == 3
    assert record.patchDelivery != "candidate"
    assert record.checks and record.checks[-1].result == "failed"


def test_check_fail_then_pass_is_candidate():
    ctx = _ctx()
    calls = {"edit": 0}

    def analyze(_context):
        return EditDecision(
            behaviorTarget="btn",
            codeAssociation="src/a.ts",
            mechanism="null check missing",
            editRationale="guard",
            evidenceRefs=["e1"],
            allowed=True,
        )

    def edit(_context, _decision):
        calls["edit"] += 1
        return "diff --git a/src/a.ts b/src/a.ts\n+return x; // null check\n"

    def check(_context, _decision, *_rest):
        result = "failed" if calls["edit"] == 1 else "passed"
        return VerificationRun(
            command=["pytest"], result=result, exitCode=0 if result == "passed" else 1
        )

    record = run_ticket(ctx, {"analyze": analyze, "edit": edit, "check": check})
    assert calls["edit"] == 2
    assert record.resolution == "patch_produced"
    assert record.patchDelivery == "candidate"


def test_failed_check_is_visible_on_next_edit():
    ctx = _ctx()
    seen: list[str] = []

    def analyze(_context):
        return EditDecision(
            behaviorTarget="btn",
            codeAssociation="src/a.ts",
            mechanism="null check missing",
            editRationale="guard",
            evidenceRefs=["e1"],
            allowed=True,
        )

    def edit(context, _decision):
        seen.append(" ".join(h.claim for h in context.hypotheses))
        return "diff --git a/src/a.ts b/src/a.ts\n+return x; // null check\n"

    def check(_context, _decision, *_rest):
        result = "failed" if len(seen) == 1 else "passed"
        return VerificationRun(
            command=["pytest"],
            result=result,
            exitCode=0 if result == "passed" else 1,
            coverage="unit",
            logRef="assertion failed on camera path",
        )

    record = run_ticket(ctx, {"analyze": analyze, "edit": edit, "check": check})
    assert len(seen) == 2
    assert "fail" in seen[1].lower() or "camera" in seen[1].lower()
    assert record.resolution == "patch_produced"


def test_retry_edit_sees_check_log_file(tmp_path):
    log = tmp_path / "check.log"
    log.write_text("camera_disconnected not handled\n", encoding="utf-8")
    ctx = _ctx()
    seen: list[str] = []

    def analyze(_context):
        return EditDecision(
            behaviorTarget="btn",
            codeAssociation="src/a.ts:handleFail",
            mechanism="handleFail swallows error",
            editRationale="rethrow",
            evidenceRefs=["e1"],
            allowed=True,
        )

    def edit(context, _decision):
        seen.append(" ".join(h.claim for h in context.hypotheses))
        return (
            "diff --git a/src/a.ts b/src/a.ts\n"
            "@@ handleFail\n"
            "+return x;\n"
        )

    def check(_context, _decision, *_rest):
        if len(seen) == 1:
            return VerificationRun(
                command=["pytest"],
                result="failed",
                exitCode=1,
                coverage="executed",
                logRef=str(log),
            )
        return VerificationRun(command=["pytest"], result="passed", exitCode=0, coverage="executed")

    record = run_ticket(ctx, {"analyze": analyze, "edit": edit, "check": check})
    assert len(seen) == 2
    assert "camera_disconnected" in seen[1]
    assert record.resolution == "patch_produced"


def test_run_ticket_uses_injected_services(tmp_path):
    ctx = TaskContext(defectId="D1", generatePatch=False)
    calls = {"n": 0}

    def analyze(context):
        calls["n"] += 1
        return EditDecision(
            behaviorTarget="t",
            codeAssociation="src/a.ts",
            mechanism="m",
            editRationale="r",
            evidenceRefs=["e1"],
            allowed=False,
            reason="need more logs",
        )

    record = run_ticket(
        ctx,
        {
            "analyze": analyze,
            "edit": lambda *a, **k: None,
            "check": lambda *a, **k: None,
            "save": lambda *a, **k: None,
        },
    )
    assert calls["n"] == 1
    assert record.resolution != "patch_produced"
    assert record.schemaVersion


def test_as_review_negative_text_without_status_is_not_executed():
    got = _as_review({"semanticReview": "修改仍未解决问题"})
    assert got["status"] == "not_executed"
    assert "修改仍未解决问题" in (got.get("text") or "")
    assert "missing" in (got.get("text") or "").lower() or "status" in (got.get("text") or "").lower()


def test_as_review_unknown_status_is_not_executed():
    got = _as_review({"status": "ok", "text": "looks fine"})
    assert got["status"] == "not_executed"
    assert "ok" in (got.get("text") or "").lower() or "unknown" in (got.get("text") or "").lower()
