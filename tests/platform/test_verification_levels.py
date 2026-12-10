"""任务 25 验收：统一验证等级与成功判据。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    建议命令、工具缺失、非零退出、旧摘要和纯模型结论都不能算通过。
    构建通过最多支持 V1。V3 需要同场景前失败后通过。V4 需可追溯验收。
    双目标只通过一项不得整票通过。检查缺失不自动判定根因错误。
"""

from __future__ import annotations

import pytest

from bugfix_platform.agents.analyst.verification import (
    LEVELS,
    classify_runs,
    summarize,
)


def _run(command, *, result="passed", coverage="", exit_code=0, digest="cand-1", cwd="."):
    return {
        "command": list(command.split()), "cwd": cwd, "result": result,
        "coverage": coverage, "exitCode": exit_code, "candidateDigest": digest,
    }


_COVERED = dict(result="passed", command=["pytest"], exitCode=0, coverage="unit", candidateDigest="x",
                targetCoverage=dict(criterionId="T1", targetDigest="old", environment="lab"))


def test_formal_run_and_dict_grade_the_same():
    from bugfix_contracts.repair import VerificationRun

    grades = [
        classify_runs([row], targets=["T1"], candidate_digest="x", target_versions={"T1": "new"}).as_dict()
        for row in (_COVERED, VerificationRun.model_validate(_COVERED))
    ]
    assert grades[0] == grades[1]
    assert grades[1]["minLevel"] == "V0" and grades[1]["deliverable"] is False


def test_run_identity_survives_contract_roundtrip():
    from bugfix_contracts.repair import VerificationRun

    run = VerificationRun.model_validate({**_COVERED, "defectId": "D1", "repoPath": "r1"})
    again = VerificationRun.model_validate_json(run.model_dump_json())
    assert (again.defectId, again.repoPath) == ("D1", "r1")
    assert again.targetCoverage.environment == "lab"


def test_foreign_or_unowned_baseline_cannot_prove_v3():
    current = dict(_COVERED, defectId="D1", repoPath="r1")
    foreign = dict(current, defectId="D2", repoPath="r2", result="failed", exitCode=1)
    grade = classify_runs([current], baseline_runs=[foreign], targets=["T1"],
                          candidate_digest="x", defect_id="D1", repo="r1")
    assert grade.targets[0].level == "V2"
    unowned = {k: v for k, v in foreign.items() if k not in ("defectId", "repoPath")}
    grade = classify_runs([current], baseline_runs=[unowned], targets=["T1"],
                          candidate_digest="x", defect_id="D1", repo="r1")
    assert grade.targets[0].level == "V2"
    own = dict(foreign, defectId="D1", repoPath="r1")
    grade = classify_runs([current], baseline_runs=[own], targets=["T1"],
                          candidate_digest="x", defect_id="D1", repo="r1")
    assert grade.targets[0].level == "V3"


def test_build_pass_is_only_v1():
    grade = classify_runs([_run("npm run build")], candidate_digest="cand-1", targets=["t1"])
    assert grade.targets[0].level == "V1"
    assert grade.allPassed is False, "构建通过不能当目标级验证"
    assert grade.as_dict()["deliverable"] is True


def test_targeted_test_pass_is_v2_and_passes_the_ticket():
    grade = classify_runs([_run("npx vitest run src/a.spec.ts")], candidate_digest="cand-1",
                          targets=["t1"])
    assert grade.targets[0].level == "V2"
    assert grade.allPassed is True


def test_suggested_command_never_counts():
    grade = classify_runs([_run("npm test", coverage="suggested_only", exit_code=None)],
                          candidate_digest="cand-1", targets=["t1"])
    assert grade.targets[0].level == "V0"
    assert any("suggested" in gap for gap in grade.gaps)


def test_missing_tool_is_blocked_not_failed_nor_passed():
    grade = classify_runs([_run("npx vitest run", result="blocked", coverage="missing_binary",
                                exit_code=None)],
                          candidate_digest="cand-1", targets=["t1"])
    target = grade.targets[0]
    assert target.level == "V0"
    assert target.blocked is True and target.failed is False
    # 检查缺失只记缺口，不据此判定根因错误。
    assert grade.allPassed is False
    assert any("blocked" in gap for gap in grade.gaps)


def test_non_zero_exit_is_not_a_pass():
    grade = classify_runs([_run("npx vitest run", result="passed", exit_code=1)],
                          candidate_digest="cand-1", targets=["t1"])
    assert grade.targets[0].level == "V0"


def test_stale_candidate_digest_cannot_pass():
    grade = classify_runs([_run("npx vitest run", digest="old-cand")],
                          candidate_digest="cand-1", targets=["t1"])
    target = grade.targets[0]
    assert target.stale is True
    assert target.level == "V0"
    assert any("stale" in gap for gap in grade.gaps)


def test_model_only_conclusion_is_not_a_check():
    # 没有任何执行记录：只有模型说法 → V0。
    grade = classify_runs([], candidate_digest="cand-1", targets=["t1"])
    assert grade.targets[0].level == "V0"
    assert grade.automatedChecksRun is False


def test_v3_requires_same_scene_failure_before_success():
    baseline = [{**_run("npx vitest run src/a.spec.ts", result="failed", exit_code=1, digest="base"),
                 "environment": "lab"}]
    passed = [{**_run("npx vitest run src/a.spec.ts"), "environment": "lab"}]
    grade = classify_runs(passed, candidate_digest="cand-1", targets=["t1"], baseline_runs=baseline)
    assert grade.targets[0].level == "V3"
    # 不同命令/环境不算同场景。
    other = classify_runs([{**_run("npx vitest run src/b.spec.ts"), "environment": "lab"}],
                          candidate_digest="cand-1", targets=["t1"], baseline_runs=baseline)
    assert other.targets[0].level == "V2"
    # 两侧都没声明环境：不能当成同一环境。
    unknown = classify_runs([_run("npx vitest run src/a.spec.ts")], candidate_digest="cand-1",
                            targets=["t1"], baseline_runs=[_run("npx vitest run src/a.spec.ts",
                                                                 result="failed", exit_code=1, digest="base")])
    assert unknown.targets[0].level == "V2"


def test_v4_needs_traceable_acceptance_bound_to_candidate():
    # 五要件齐全：明确通过 + 确认人 + 目标 + 目标版本 + 当前候选摘要。
    manual = {"targetId": "t1", "candidateDigest": "cand-1", "confirmedBy": "业务验收人",
              "confirmed": True, "targetVersion": "D1:F3"}
    grade = classify_runs([], candidate_digest="cand-1", targets=["t1"], acceptance=manual)
    assert grade.targets[0].level == "V4"
    assert grade.as_dict()["automatedChecksRun"] is False
    assert any("without automated checks" in gap for gap in grade.gaps)
    # 任何一项缺失都不算 V4（审阅反例：只有确认人也曾判 V4）。
    for broken in (
        {"targetId": "t1", "candidateDigest": "cand-1"},                     # 缺确认人
        {"targetId": "t1", "candidateDigest": "cand-1", "confirmedBy": "x"},  # 缺明确通过
        {"targetId": "t1", "candidateDigest": "cand-2", "confirmedBy": "x",
         "confirmed": True, "targetVersion": "v"},                            # 候选对不上
        {"targetId": "other", "candidateDigest": "cand-1", "confirmedBy": "x",
         "confirmed": True, "targetVersion": "v"},                            # 目标对不上
        {"candidateDigest": "cand-1", "confirmedBy": "x",
         "confirmed": True, "targetVersion": "v"},                            # 缺目标
        {"targetId": "t1", "candidateDigest": "cand-1", "confirmedBy": "x",
         "confirmed": True},                                                  # 缺目标版本
    ):
        assert classify_runs([], candidate_digest="cand-1", targets=["t1"],
                             acceptance=broken).targets[0].level == "V0", broken


def test_two_targets_only_one_passing_does_not_pass_the_ticket():
    passing = {**_run("npx vitest run src/a.spec.ts"), "targetId": "t1"}
    grade = classify_runs([passing], candidate_digest="cand-1", targets=["t1", "t2"])
    assert [t.level for t in grade.targets] == ["V2", "V0"]
    assert grade.allPassed is False
    assert grade.minLevel == "V0"


def test_regression_failure_blocks_complete_pass():
    grade = classify_runs([
        _run("npx vitest run src/a.spec.ts"),
        _run("npx vitest run src/regression.spec.ts", result="failed", exit_code=1),
    ], candidate_digest="cand-1", targets=["t1"])
    assert grade.targets[0].failed is True
    assert grade.allPassed is False
    assert any("regression failed" in gap for gap in grade.gaps)


def test_summary_reports_coverage_lowest_level_and_gaps():
    a = classify_runs([_run("npm run build")], candidate_digest="cand-1", targets=["t1"])
    b = classify_runs([_run("npx vitest run")], candidate_digest="cand-1", targets=["t2"])
    blocked = classify_runs([_run("npx vitest run", result="blocked", coverage="missing_binary",
                                  exit_code=None)],
                            candidate_digest="cand-1", targets=["t3"])
    summary = summarize([a, b, blocked])
    assert summary["tickets"] == 3
    assert summary["levels"]["V1"] == 1 and summary["levels"]["V2"] == 1
    assert summary["levels"]["V0"] == 1
    assert summary["minLevel"] == "V0"
    assert summary["complete"] is False
    assert any("blocked" in gap for gap in summary["gaps"])


def test_levels_are_ordered():
    assert LEVELS == ("V0", "V1", "V2", "V3", "V4")


def test_single_target_rejects_check_bound_to_another_target():
    """F10 复现：唯一目标 T1，回执声明 targetId=T2，不能给 T1 评 V2。"""
    run = {**_run("pytest tests/test_a.py", coverage="unit"), "targetId": "T2"}
    grade = classify_runs([run], candidate_digest="cand-1", targets=["T1"])
    target = grade.targets[0]
    assert target.level == "V0"
    assert any("another target" in gap for gap in target.gaps)


def test_checks_for_other_ticket_or_repo_are_not_evidence():
    other_ticket = {**_run("npx vitest run"), "defectId": "D2"}
    other_repo = {**_run("npx vitest run"), "repoPath": "web"}
    grade = classify_runs([other_ticket, other_repo], candidate_digest="cand-1", targets=["t1"],
                          defect_id="D1", repo=".")
    assert grade.targets[0].level == "V0"


def test_old_failure_cannot_lower_new_candidate():
    """F10：旧候选上的失败不能压低当前候选。"""
    grade = classify_runs([
        _run("npx vitest run src/a.spec.ts", result="failed", exit_code=1, digest="old-cand"),
        _run("npx vitest run src/a.spec.ts"),
    ], candidate_digest="cand-1", targets=["t1"])
    target = grade.targets[0]
    assert target.level == "V2" and target.failed is False
    assert grade.allPassed is True


def test_old_acceptance_or_old_target_check_cannot_raise_new_target():
    """F10：目标改版后，旧版本上的确认和检查都不算。"""
    manual = {"targetId": "t1", "candidateDigest": "cand-1", "confirmedBy": "x",
              "confirmed": True, "targetVersion": "v-old"}
    grade = classify_runs([], candidate_digest="cand-1", targets=["t1"], acceptance=manual,
                          target_versions={"t1": "v-new"})
    assert grade.targets[0].level == "V0"
    same = classify_runs([], candidate_digest="cand-1", targets=["t1"],
                         acceptance={**manual, "targetVersion": "v-new"}, target_versions={"t1": "v-new"})
    assert same.targets[0].level == "V4"
    old_check = {**_run("npx vitest run"), "targetVersion": "v-old"}
    graded = classify_runs([old_check], candidate_digest="cand-1", targets=["t1"],
                           target_versions={"t1": "v-new"})
    assert graded.targets[0].level == "V0"
    assert any("older target version" in gap for gap in graded.gaps)


def test_attempt_report_carries_verification_coverage(tmp_path, monkeypatch):
    """端到端：报告里能看到等级、缺口和"是否可交付"，不等同于业务验收。"""
    import json

    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.sdk.analyze import AnalyzeResult
    from tests.platform.test_batch_worktree import init_repo
    from tests.platform.test_repair_entry import _batch, _knowledge

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "repo"
    init_repo(source, "src/a.ts", "export const state = 0;\n")

    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "state starts at the wrong value"},
            "proposedFix": {"summary": "restore default", "targetFiles": ["src/a.ts"]},
            "localization": {"candidates": [{"path": "src/a.ts", "snippet": "state = 0"}]},
            # 契约里 steps 是文本列表；"建议命令"只出现在 commands 里且没执行。
            "suggestedVerify": {"steps": ["npm run build"], "executed": False,
                                "commands": [{"command": ["npm", "run", "build"],
                                              "result": "not_run", "coverage": "suggested_only"}]},
        })

    out = tmp_path / "art"
    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=_knowledge(source),
        analyze_fn=analyze, apply_fix=False, artifact_dir=out,
    )
    attempt_id = report.tickets[0].attemptId
    snapshot = json.loads(
        (out / "defects" / "D1" / "attempts" / attempt_id / "analysis.json").read_text(encoding="utf-8")
    )
    coverage = snapshot["ticketReport"]["verificationCoverage"]
    # 只给了建议命令：等级必须停在 V0，且缺口写明"没执行"。
    assert coverage["minLevel"] == "V0"
    assert coverage["deliverable"] is False
    assert coverage["allPassed"] is False
    assert coverage["automatedChecksRun"] is False
