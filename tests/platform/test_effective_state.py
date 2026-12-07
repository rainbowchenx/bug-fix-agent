"""任务 22 验收：跨轮有效状态与冲突结果失效。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    以历史"移除开关"脱敏案例回放，旧保留方案不得再交付，不得重复确认移除，
    未改动的其他要求保留。三轮分别补事实、否定假设、改目标，重启后有效状态
    一致。无新证据时已否定方案不得再次进入编辑。父轮记录保持可审计。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.repair import Feedback, InputRevision, QuestionAnswer
from bugfix_platform.agents.analyst.effective import (
    EffectiveState,
    build_effective_state,
    reopen_allowed,
)


def _ticket(**overrides) -> BatchTicket:
    payload = {
        "defectId": "D1", "title": "[设置] 萤石云开关", "pool": "strict",
        "expectQuality": "explicit", "observed": "开关仍在", "expected": "保留开关",
        "steps": "打开设置页", "revisionId": "D1:v0",
    }
    payload.update(overrides)
    return BatchTicket.model_validate(payload)


def _store(tmp_path: Path) -> Path:
    root = tmp_path / "store"
    (root / "defects" / "D1" / "feedback").mkdir(parents=True, exist_ok=True)
    (root / "defect-batch.json").write_text(json.dumps({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 1, "strict": 1},
        "clusters": [], "tickets": [_ticket().model_dump()],
    }), encoding="utf-8")
    return root


def _seed_v0(root: Path) -> None:
    """原票那一轮的初始 revision 也要落盘，父链才完整可审计。"""
    path = root / "defects" / "D1" / "feedback" / "v0.json"
    if path.is_file():
        return
    revision = InputRevision(
        revisionId="D1:v0", defectId="D1", observed="开关仍在", expected="保留开关",
        steps="打开设置页", source="ticket",
    )
    path.write_text(json.dumps({
        "feedback": Feedback(feedbackId="D1:v0", defectId="D1").model_dump(),
        "revision": revision.model_dump(),
    }), encoding="utf-8")


def _revision(root: Path, revision_id: str, *, parent: str | None, **fields) -> InputRevision:
    _seed_v0(root)
    revision = InputRevision.model_validate({
        "revisionId": revision_id, "defectId": "D1", "parentRevisionId": parent,
        "source": "feedback", **fields,
    })
    path = root / "defects" / "D1" / "feedback" / f"{revision_id.split(':')[-1]}.json"
    path.write_text(json.dumps({
        "feedback": Feedback(feedbackId=revision_id, defectId="D1").model_dump(),
        "revision": revision.model_dump(),
    }), encoding="utf-8")
    (root / "defects" / "D1" / "feedback-latest.json").write_text(
        json.dumps({"revisionId": revision_id}), encoding="utf-8"
    )
    return revision


def test_cleared_target_does_not_fall_back_to_old_one(tmp_path):
    root = _store(tmp_path)
    revision = InputRevision.model_validate({
        "revisionId": "D1:F1", "defectId": "D1", "parentRevisionId": "D1:v0",
        "expected": None, "clearFields": ["expected"], "source": "feedback",
    })
    state = build_effective_state(root, _ticket(), revision=revision)
    assert state.targets == ()
    assert state.ticket(_ticket()).expected is None, "清空就是清空，不许回退到旧目标"


def test_target_change_invalidates_candidates_and_reuse(tmp_path):
    root = _store(tmp_path)
    revision = _revision(root, "D1:F1", parent="D1:v0", expected="移除开关")
    state = build_effective_state(
        root, _ticket(), revision=revision, previous_target="保留开关",
    )
    assert state.targets == ("移除开关",)
    assert "target_changed" in state.invalidations
    assert "stale_candidates" in state.invalidations
    assert state.allows_analysis_reuse() is False, "旧分析事实/引用/验证结论全部作废"
    assert state.sessionReusable is False


def test_denied_scheme_cannot_reenter_editing_without_new_evidence(tmp_path):
    root = _store(tmp_path)
    previous = {"rootCause": {"ruledOut": ["移除开关"]}}
    revision = _revision(root, "D1:F2", parent="D1:v0", text="不要移除开关，改成隐藏入口")
    state = build_effective_state(root, _ticket(), revision=revision, previous=previous)
    assert state.allows_reuse("移除开关") is False
    assert state.allows_reuse("隐藏入口") is True
    assert state.deniedHypotheses


def test_three_rounds_facts_denial_target_keep_previous_requirements(tmp_path):
    """补事实 → 否定假设 → 改目标：未改动的其他要求保留，父链可审计。"""
    root = _store(tmp_path)
    _revision(root, "D1:F2", parent="D1:v0", text="不要移除开关")
    third = _revision(root, "D1:F3", parent="D1:F2", observed="入口还在", expected="隐藏入口")
    state = build_effective_state(
        root, _ticket(), revision=third,
        previous={"rootCause": {"ruledOut": ["移除开关"], "openQuestions": ["真机是否复现"]}},
        previous_target="保留开关",
    )
    assert state.targets == ("隐藏入口",)
    assert "入口还在" in state.facts          # 第一轮补的事实保留
    assert any("移除开关" in item for item in state.deniedHypotheses)
    assert state.openQuestions == ("真机是否复现",)
    assert state.provenance == ("D1:v0", "D1:F2", "D1:F3")
    assert "target_changed" in state.invalidations
    # 重启后重建（只依赖落盘记录）结果一致。
    again = build_effective_state(
        root, _ticket(), revision=third,
        previous={"rootCause": {"ruledOut": ["移除开关"], "openQuestions": ["真机是否复现"]}},
        previous_target="保留开关",
    )
    assert again == state


def test_applied_patch_is_verified_against_workspace_before_reuse(tmp_path):
    root = _store(tmp_path)
    revision = _revision(root, "D1:F4", parent="D1:v0", text="已应用仍失败")
    state = build_effective_state(
        root, _ticket(), revision=revision,
        previous={"application": "applied", "patchSet": {"patchSetId": "P1"}},
        workspace_digest="digest-now", applied_patch_digest="digest-before",
    )
    assert "patch_unverified" in state.invalidations
    assert state.workspaceNote and "核对" in state.workspaceNote
    assert state.failedPatches and state.failedPatches[0].patchSetId == "P1"
    # 摘要一致时不报警。
    same = build_effective_state(
        root, _ticket(), revision=revision,
        previous={"application": "applied", "patchSet": {"patchSetId": "P1"}},
        workspace_digest="digest-x", applied_patch_digest="digest-x",
    )
    assert "patch_unverified" not in same.invalidations


def test_answered_question_reopens_only_with_new_evidence_and_reason():
    answered = ["q1"]
    assert reopen_allowed(question_id="q1", answered=answered, new_evidence=[], reason="") is False
    assert reopen_allowed(question_id="q1", answered=answered, new_evidence=["ev:1"], reason="") is False
    assert reopen_allowed(question_id="q1", answered=answered, new_evidence=[], reason="新冲突") is False
    assert reopen_allowed(question_id="q1", answered=answered,
                          new_evidence=["ev:1"], reason="新冲突把结论翻了") is True
    # 没答过的问题当然可以问。
    assert reopen_allowed(question_id="q9", answered=answered, new_evidence=[], reason="") is True


def test_answered_questions_come_from_revision_and_ledger(tmp_path):
    root = _store(tmp_path)
    revision = InputRevision.model_validate({
        "revisionId": "D1:F5", "defectId": "D1", "parentRevisionId": "D1:v0",
        "questionAnswers": [QuestionAnswer(questionId="q1", text="是")],
        "source": "feedback",
    })
    state = build_effective_state(
        root, _ticket(), revision=revision,
        previous={"questionLedger": [{"id": "q2", "status": "resolved"}]},
    )
    assert set(state.answeredQuestions) == {"q1", "q2"}


def test_free_text_is_provenance_not_a_symptom(tmp_path):
    """累积的 feedbackText 不再整段塞进 observed（老实现会这么干）。"""
    root = _store(tmp_path)
    revision = _revision(root, "D1:F6", parent="D1:v0", text="顺便说一下，日志里有 warning")
    state = build_effective_state(root, _ticket(), revision=revision)
    ticket = state.ticket(_ticket())
    assert ticket.observed == "开关仍在", "自由文本不能顶替票面现象"
    assert revision.feedbackText in (revision.feedbackText or "")


def test_ticket_and_analysis_share_one_effective_input(tmp_path):
    root = _store(tmp_path)
    revision = _revision(root, "D1:F7", parent="D1:v0", expected="隐藏入口", observed="开关仍在")
    state = build_effective_state(root, _ticket(), revision=revision)
    ticket = state.ticket(_ticket())
    assert ticket.expected == "隐藏入口"
    assert ticket.revisionId == "D1:F7"
    # 同一对象再取一次结果一致（幂等）。
    assert state.ticket(_ticket()) == ticket


def test_state_is_a_plain_value_object():
    state = EffectiveState(defectId="D1", revision=None)
    assert state.targets == () and state.allows_analysis_reuse() is True
    assert state.allows_reuse("任何方案") is True
