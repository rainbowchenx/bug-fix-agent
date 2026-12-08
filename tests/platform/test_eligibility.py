"""任务 22 第 5 检查点：候选资格（审阅反例回归）。

审阅发现：在临时仓导入 `change_expected` + `rejected` 之后，`commit` 仍返回 0、
HEAD 前进——已失效候选还能作为当前结果交付。这里把三个窗口都钉住：

* 反馈已持久化、还没续跑；
* 续跑失败、保留父轮；
* 报告从快照重建。
"""

from __future__ import annotations

import json
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from bugfix_contracts.repair import (
    REPAIR_SCHEMA_VERSION,
    AttemptRecord,
    Feedback,
    InputRevision,
    PatchSet,
    WorkspaceSnapshot,
)
from bugfix_platform.agents.analyst.analysis_store import (
    build_snapshot_from_entry,
    save_analysis_snapshot,
)
from bugfix_platform.agents.analyst.eligibility import evaluate
from bugfix_platform.cli import main


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args]).decode("utf-8").strip()


@pytest.fixture
def staged(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "T")
    _git(repo, "config", "user.email", "t@example.test")
    (repo / "app.txt").write_text("old\n", encoding="utf-8")
    _git(repo, "add", "app.txt")
    _git(repo, "commit", "-m", "baseline")
    head = _git(repo, "rev-parse", "HEAD")
    (repo / "app.txt").write_text("new\n", encoding="utf-8")
    _git(repo, "add", "app.txt")

    root = tmp_path / "out"
    root.mkdir()
    bundle = root / "bundle.diff"
    bundle.write_bytes(subprocess.check_output(["git", "-C", str(repo), "diff", "--cached", "--binary"]))
    entry = {
        "defectId": "D1", "attemptId": "a1", "outcome": "patch_ready",
        "ticket": {"title": "t", "observed": "开关仍在", "expected": "保留开关"},
        "proposedFix": {"summary": "keep the switch"},
        "patch": {
            "path": str(bundle), "commitMessage": "fix: keep switch",
            "bundleDigest": sha256(bundle.read_bytes()).hexdigest(),
        },
    }
    (root / "analysis-report.json").write_text(json.dumps({
        "schemaVersion": "0.4.0", "productLine": "test", "workDir": str(repo),
        "generatedAt": "2026-01-01", "tickets": [entry],
    }), encoding="utf-8")
    patch_set = PatchSet(
        patchSetId="p", delivery="candidate", baselineHead=head,
        bundlePath=str(bundle), bundleDigest=entry["patch"]["bundleDigest"],
        patches=[{"path": "app.txt", "archivePath": str(bundle),
                  "digest": sha256((repo / "app.txt").read_bytes()).hexdigest()}],
    )
    attempt = AttemptRecord(
        schemaVersion=REPAIR_SCHEMA_VERSION, defectId="D1", attemptId="a1",
        execution="completed", patchSet=patch_set,
    )
    snapshot = build_snapshot_from_entry(
        entry, workspace=WorkspaceSnapshot(repoId=str(repo), head=head),
        # 候选是基于 D1:v0 这份有效输入产出的；后续反馈要与它比较才谈得上"变了"。
        revision=InputRevision(
            revisionId="D1:v0", defectId="D1", expected="保留开关", observed="开关仍在",
        ),
    )
    save_analysis_snapshot(root, attempt, snapshot)
    args = ["commit", "--root", str(root), "--defect-id", "D1"]
    return repo, head, root, args


def _import(root: Path, revision_id: str, *, parent: str, feedback: dict, revision: dict) -> None:
    folder = root / "defects" / "D1" / "feedback"
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "feedback": Feedback.model_validate({
            "feedbackId": revision_id, "defectId": "D1", **feedback,
        }).model_dump(),
        "revision": InputRevision.model_validate({
            "revisionId": revision_id, "defectId": "D1", "parentRevisionId": parent,
            "source": "feedback", **revision,
        }).model_dump(),
    }
    (folder / f"{revision_id.split(':')[-1]}.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    (folder.parent / "feedback-latest.json").write_text(
        json.dumps({"revisionId": revision_id}), encoding="utf-8"
    )


def test_rejected_feedback_blocks_commit_and_keeps_head(staged, capsys):
    repo, head, root, args = staged
    _import(root, "D1:F1", parent="D1:v0",
            feedback={"kind": "acceptance", "acceptance": "rejected", "text": "不要这个改法"},
            revision={"expected": "移除开关"})
    assert main(args) == 1
    err = capsys.readouterr().err
    assert "not deliverable" in err and "candidate_rejected" in err
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "diff", "--cached", "--name-only") == "app.txt"


def test_target_change_alone_pauses_delivery(staged, capsys):
    repo, head, root, args = staged
    # 只改目标、没说拒绝：旧候选不再对应现在的目标。
    _import(root, "D1:F2", parent="D1:v0",
            feedback={"kind": "change_expected"}, revision={"expected": "移除开关"})
    assert main(args) == 1
    assert "target_changed" in capsys.readouterr().err
    assert _git(repo, "rev-parse", "HEAD") == head


def test_newer_feedback_without_decision_pauses_delivery(staged, capsys):
    repo, head, root, args = staged
    _import(root, "D1:F3", parent="D1:v0",
            feedback={"kind": "supplement_fact"}, revision={"observed": "多了一条现象"})
    assert main(args) == 1
    assert "feedback_after_candidate" in capsys.readouterr().err
    assert _git(repo, "rev-parse", "HEAD") == head


def test_eligibility_reads_persisted_state_only(staged):
    """报告从快照重建时也用同一套判断：只看落盘记录。"""
    _, _, root, _ = staged
    from bugfix_platform.agents.analyst.analysis_store import load_analysis_snapshot

    snapshot = load_analysis_snapshot(root, "D1", "a1")
    assert evaluate(root, "D1", snapshot=snapshot).allowed is True
    _import(root, "D1:F4", parent="D1:v0",
            feedback={"kind": "acceptance", "acceptance": "rejected"}, revision={})
    again = evaluate(root, "D1", snapshot=snapshot)
    assert again.allowed is False
    assert "candidate_rejected" in again.reasons
    # 快照本身没被改写（历史保留）。
    assert load_analysis_snapshot(root, "D1", "a1").digest == snapshot.digest


def test_accepted_feedback_turns_delivery_into_archive(staged, capsys):
    repo, head, root, args = staged
    _import(root, "D1:F5", parent="D1:v0",
            feedback={"kind": "acceptance", "acceptance": "accepted"}, revision={})
    assert main(args) == 1
    err = capsys.readouterr().err
    assert "already accepted" in err
    assert _git(repo, "rev-parse", "HEAD") == head


def test_patch_ready_candidate_without_new_feedback_still_commits(staged, capsys):
    repo, head, root, args = staged
    assert main(args) == 0
    assert _git(repo, "rev-parse", "HEAD") != head
    assert json.loads(capsys.readouterr().out)["commitSha"] == _git(repo, "rev-parse", "HEAD")


def test_unreadable_feedback_pointer_blocks_commit(staged, capsys):
    """R02：有拒绝反馈后指针截断，不能当成无反馈而放行。"""
    repo, head, root, args = staged
    _import(root, "D1:F6", parent="D1:v0",
            feedback={"kind": "acceptance", "acceptance": "rejected", "attemptId": "a1"},
            revision={})
    (root / "defects" / "D1" / "feedback-latest.json").write_text("{", encoding="utf-8")
    assert main(args) == 1
    err = capsys.readouterr().err
    assert "not deliverable" in err and "feedback_unreadable" in err
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "diff", "--cached", "--name-only") == "app.txt"


def test_rejection_bound_to_other_attempt_does_not_block_new_candidate(staged):
    """R03：拒绝 A 后，基于反馈生成的 B 独立判断。"""
    from bugfix_platform.agents.analyst.analysis_store import (
        build_snapshot_from_entry,
        load_analysis_snapshot,
        save_analysis_snapshot,
    )
    from bugfix_contracts.repair import AttemptRecord, PatchSet, WorkspaceSnapshot

    _, head, root, _ = staged
    _import(root, "D1:F7", parent="D1:v0",
            feedback={
                "kind": "acceptance", "acceptance": "rejected",
                "attemptId": "a1", "text": "不要 A",
            },
            revision={"expected": "换一种改法"})
    old = load_analysis_snapshot(root, "D1", "a1")
    assert evaluate(root, "D1", snapshot=old).allowed is False

    bundle = root / "bundle-b.diff"
    bundle.write_bytes(b"diff --git a/app.txt b/app.txt\n")
    entry_b = {
        "defectId": "D1", "attemptId": "a2", "outcome": "patch_ready",
        "ticket": {"title": "t", "observed": "开关仍在", "expected": "换一种改法"},
        "proposedFix": {"summary": "alternate fix"},
        "patch": {
            "path": str(bundle), "commitMessage": "fix: alternate",
            "bundleDigest": sha256(bundle.read_bytes()).hexdigest(),
        },
    }
    attempt_b = AttemptRecord(
        schemaVersion=REPAIR_SCHEMA_VERSION, defectId="D1", attemptId="a2",
        execution="completed",
        patchSet=PatchSet(
            patchSetId="pb", delivery="candidate", baselineHead=head,
            bundlePath=str(bundle), bundleDigest=entry_b["patch"]["bundleDigest"],
            patches=[{"path": "app.txt", "archivePath": str(bundle),
                      "digest": sha256(b"x").hexdigest()}],
        ),
        parentAttemptId="a1",
    )
    snap_b = build_snapshot_from_entry(
        entry_b,
        workspace=WorkspaceSnapshot(repoId=str(root / "repo"), head=head),
        revision=InputRevision(
            revisionId="D1:F7", defectId="D1", parentRevisionId="D1:v0",
            source="feedback", expected="换一种改法",
        ),
        parent_attempt_id="a1",
    )
    save_analysis_snapshot(root, attempt_b, snap_b)
    # B 与拒绝绑定的 a1 不同：不因旧拒绝直接否定；但反馈后于候选基线时仍可能暂停。
    result = evaluate(root, "D1", snapshot=snap_b)
    assert "candidate_rejected" not in result.reasons


def test_partially_resolved_does_not_archive_full_delivery(staged):
    """部分解决不能整票归档交付。"""
    from bugfix_platform.agents.analyst.analysis_store import load_analysis_snapshot

    _, _, root, _ = staged
    snapshot = load_analysis_snapshot(root, "D1", "a1")
    _import(root, "D1:F8", parent="D1:v0",
            feedback={"kind": "acceptance", "acceptance": "partially_resolved", "attemptId": "a1"},
            revision={})
    result = evaluate(root, "D1", snapshot=snapshot)
    assert result.allowed is False
    assert "partially_resolved" in result.reasons


def test_rebuild_exposes_current_eligibility_after_rejection(staged):
    """重建报告保留历史 outcome，同时写出当前资格，避免展示与提交不一致。"""
    from bugfix_platform.agents.analyst.report_store import rebuild_analysis_report_from_snapshots

    _, _, root, _ = staged
    _import(root, "D1:F9", parent="D1:v0",
            feedback={"kind": "acceptance", "acceptance": "rejected", "attemptId": "a1"},
            revision={})
    rebuilt = rebuild_analysis_report_from_snapshots(root, product_line="test", work_dir=str(root / "repo"))
    assert rebuilt is not None
    ticket = rebuilt.tickets[0]
    assert ticket.outcome == "patch_ready"
    eligibility = (rebuilt.ticketEligibility or {}).get("D1") or {}
    assert eligibility.get("allowed") is False
    assert "candidate_rejected" in (eligibility.get("reasons") or [])
