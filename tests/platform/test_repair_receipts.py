"""任务 19：候选循环内消费验证回执。

三件事必须分开且都要真测：没有检查（不编造失败）、环境阻断（不再盲改）、
功能失败（写入反证后允许一轮新假设）。回执必须绑定到"它实际跑过的候选"。
"""

from __future__ import annotations

from pathlib import Path

from bugfix_contracts.repair import (
    REPAIR_SCHEMA_VERSION, EditDecision, Evidence, InputRevision, TaskContext, VerificationRun,
)
from bugfix_platform.agents.analyst.loop import run_ticket


def _context(tmp_path: Path, **kwargs) -> TaskContext:
    return TaskContext(
        schemaVersion=REPAIR_SCHEMA_VERSION,
        defectId="D1",
        repoId=str(tmp_path),
        currentTarget="preview 打不开",
        revision=InputRevision(revisionId="D1:v0", defectId="D1", expected="能打开"),
        generatePatch=True,
        evidence=[Evidence(
            schemaVersion=REPAIR_SCHEMA_VERSION, evidenceId="E1", defectId="D1",
            repoId=str(tmp_path), path="src/a.ts", category="code_observation",
            summary="return builds wrong url", validity="valid",
        )],
        **kwargs,
    )


def _decision(tmp_path: Path) -> EditDecision:
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
    return EditDecision(
        schemaVersion=REPAIR_SCHEMA_VERSION, defectId="D1", allowed=True,
        summary="fix url builder", targetFiles=["src/a.ts"],
        behaviorTarget="预览链接可打开",
        codeAssociation="src/a.ts",
        mechanism="拼接把 id 丢了",
        evidenceIds=["E1"], evidenceRefs=["E1"],
        executionPremise="checked",
    )


def _patch(path: str, digest: str):
    from bugfix_contracts.repair import PatchFile

    return PatchFile(path=path, digest=digest, kind="modify", archivePath=path)


def test_failed_then_passed_binds_receipt_to_second_candidate(tmp_path):
    """首次失败、二次通过：最终回执只绑定第二个摘要。"""
    patches = [(_patch("src/a.ts", "aaaa"), "aaaa"), (_patch("src/a.ts", "bbbb"), "bbbb")]
    calls = {"edit": 0}

    def edit(ctx, decision):
        patch = patches[calls["edit"]][0]
        calls["edit"] += 1
        return {"diff": f"diff {patch.digest}", "patchSet": {
            "patchSetId": f"ps-{patch.digest}", "patches": [patch.model_dump()], "delivery": "candidate",
        }}

    def check(ctx, decision, patch):
        digest = patch.patches[0].digest if patch and patch.patches else None
        if digest == "aaaa":
            return [VerificationRun(command=["npm", "test"], result="failed", coverage="native_bash",
                                    exitCode=1, candidateDigest=digest)]
        return [VerificationRun(command=["npm", "test"], result="passed", coverage="native_bash",
                                exitCode=0, candidateDigest=digest)]

    record = run_ticket(_context(tmp_path), {"analyze": lambda c: _decision(tmp_path),
                                             "edit": edit, "check": check})
    assert calls["edit"] == 2, "失败后应允许一轮新假设（沿用最多三次候选循环）"
    final = [run for run in record.checks if run.candidateDigest == "bbbb"]
    assert final and all(run.result == "passed" for run in final)
    assert record.patchSet is not None
    assert record.patchSet.patches[0].digest == "bbbb", "不许交付失败过的候选"


def test_environment_blocked_stops_instead_of_blind_retry(tmp_path):
    """缺运行环境：不再盲改，停止原因可追溯。"""
    calls = {"edit": 0}

    def edit(ctx, decision):
        calls["edit"] += 1
        patch = _patch("src/a.ts", "cccc")
        return {"diff": "diff", "patchSet": {
            "patchSetId": f"ps-{patch.digest}", "patches": [patch.model_dump()], "delivery": "candidate",
        }}

    def check(ctx, decision, patch):
        return [VerificationRun(command=["npm", "test"], result="blocked",
                                coverage="environment", candidateDigest="cccc")]

    record = run_ticket(_context(tmp_path), {"analyze": lambda c: _decision(tmp_path),
                                             "edit": edit, "check": check})
    assert calls["edit"] == 1, "环境阻断不该反复重写"
    assert record.stopReason == "verification_blocked"
    assert record.patchDelivery != "candidate", "没验证过的候选不能当可交付"


def test_no_checks_is_not_a_failure(tmp_path):
    """没有声明的检查时：继续交付，但不能记成"检查失败"。"""
    def edit(ctx, decision):
        patch = _patch("src/a.ts", "dddd")
        return {"diff": "diff", "patchSet": {
            "patchSetId": f"ps-{patch.digest}", "patches": [patch.model_dump()], "delivery": "candidate",
        }}

    record = run_ticket(_context(tmp_path), {
        "analyze": lambda c: _decision(tmp_path), "edit": edit, "check": lambda *a: [],
    })
    assert record.stopReason is None
    assert record.checks == []
    assert not any("check" in h.claim for h in record.evidence if hasattr(h, "claim"))
    assert record.patchDelivery == "candidate", "没有检查不等于失败，仍可按候选交付"


def test_receipt_classification_ignores_other_candidates(tmp_path):
    """回执按工作区指纹归属：旧候选上跑的失败不能算到新候选头上。"""
    from bugfix_platform.agents.analyst.attempt import _classify_receipts

    class _Shell:
        def __init__(self):
            self.receipts = {
                "t1": (VerificationRun(command=["a"], result="failed", coverage="native_bash"), "old"),
                "t2": (VerificationRun(command=["b"], result="failed", coverage="native_bash"), "now"),
                "t3": (VerificationRun(command=["c"], result="passed", coverage="native_bash",
                                       exitCode=0), "now"),
            }

    feedback = _classify_receipts(_Shell(), set(), current="now", candidate_digest="d1")
    assert feedback == ["check failed b"], feedback
    # 已消费的不再重复喂给下一轮
    assert _classify_receipts(_Shell(), {"t1", "t2", "t3"}, current="now", candidate_digest="d1") == []


def test_no_declared_checks_never_fabricates_failure(tmp_path):
    """没有声明检查：分类结果为空，不允许编出"check failed"。"""
    from bugfix_platform.agents.analyst.attempt import _classify_receipts

    assert _classify_receipts(None, set(), current=None, candidate_digest=None) == []
