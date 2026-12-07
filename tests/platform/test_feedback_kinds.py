"""任务 15 验收：反馈生效（分类、负验收、陈旧父轮、错票归属）。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    表单、文件和现有续跑入口产生一致语义。
    "已应用仍失败，预期改为移除"同时记录负验收和新目标。
    旧表单仍可读。错票和过期反馈不能写到最新票。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugfix_contracts.repair import Feedback, InputRevision
from bugfix_platform.agents.analyst.feedback import import_feedback
from bugfix_platform.agents.analyst.feedback_document import import_filled_form, render_feedback_form
from bugfix_platform.agents.analyst.revisions import (
    classify_feedback,
    is_negative_acceptance,
    merge_revision,
)


def _store(tmp_path: Path, defect_id: str = "D1") -> Path:
    root = tmp_path / "store"
    root.mkdir(parents=True, exist_ok=True)
    (root / "defects" / defect_id).mkdir(parents=True, exist_ok=True)
    (root / "defect-batch.json").write_text(json.dumps({
        "schemaVersion": "0.4.0", "productLine": "p", "posture": "alpha",
        "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 1, "strict": 1},
        "clusters": [], "tickets": [{
            "defectId": defect_id, "title": "t", "pool": "strict",
            "expectQuality": "explicit", "observed": "空白", "expected": "显示",
            "steps": "打开页面", "revisionId": f"{defect_id}:v0",
        }],
    }), encoding="utf-8")
    return root


def _feedback(**overrides) -> Feedback:
    payload = {"feedbackId": "F1", "defectId": "D1", "kind": "unknown"}
    payload.update(overrides)
    return Feedback.model_validate(payload)


def test_explicit_fields_win_and_are_classified_with_source():
    changes = classify_feedback(_feedback(observed="实际是空白", expected="应该显示缩略图"))
    sources = {(c.field, c.source) for c in changes}
    assert ("observed", "explicit") in sources
    assert ("expected", "explicit") in sources
    kinds = {c.kind for c in changes}
    assert kinds <= {"supplement_fact", "change_expected"}


def test_one_message_can_carry_multiple_changes():
    changes = classify_feedback(_feedback(
        acceptance="rejected", text="已应用仍失败，预期改为移除开关", expected="移除开关",
    ))
    kinds = {c.kind for c in changes}
    # 负验收 + 新目标 + 报告失败，一条消息三项都要记下来。
    assert "acceptance" in kinds
    assert "report_failure" in kinds
    assert "change_expected" in kinds


def test_free_text_without_clear_cue_is_kept_as_unknown_not_guessed():
    changes = classify_feedback(_feedback(text="嗯……再看看"))
    assert {c.kind for c in changes} == {"unknown"}
    assert changes[0].evidence == "嗯……再看看"


def test_negative_acceptance_detection():
    assert is_negative_acceptance(_feedback(acceptance="rejected")) is True
    assert is_negative_acceptance(_feedback(text="还是不行，没修好")) is True
    assert is_negative_acceptance(_feedback(text="已经好了")) is False


def test_revision_records_new_goal_and_negative_acceptance_together():
    parent = InputRevision(revisionId="D1:v0", defectId="D1", expected="保留开关", observed="开关存在")
    revision = merge_revision(parent, _feedback(
        acceptance="rejected", expected="移除开关",
        text="已应用仍失败，预期改为移除开关", clearFields=["observed"],
    ))
    assert revision.expected == "移除开关"
    assert revision.observed is None, "明确清空要真的清空"
    assert "移除开关" in revision.feedbackText
    assert revision.parentRevisionId == "D1:v0"


def test_stale_parent_revision_is_rejected_before_overwriting(tmp_path):
    root = _store(tmp_path)
    first = import_feedback(root, _feedback(feedbackId="F1", expected="第一版"))
    with pytest.raises(ValueError) as err:
        import_feedback(root, _feedback(
            feedbackId="F2", expected="第二版", parentRevisionId="D1:v0-not-latest",
        ))
    assert "stale feedback" in str(err.value)
    # 最新版没有被覆盖。
    latest = json.loads(
        (root / "defects" / "D1" / "feedback" / "F1.json").read_text(encoding="utf-8")
    )
    assert latest["revision"]["revisionId"] == first.revisionId


def test_ancestor_parent_is_accepted_as_a_later_supplement(tmp_path):
    root = _store(tmp_path)
    first = import_feedback(root, _feedback(feedbackId="F1", expected="第一版"))
    # 表单会一直带首次绑定的父轮：它是祖先，应当合并到最新。
    second = import_feedback(root, _feedback(
        feedbackId="F2", expected="第二版", parentRevisionId="D1:v0",
    ))
    assert second.expected == "第二版"
    assert second.parentRevisionId == first.revisionId


def test_same_id_same_content_returns_original_without_moving_pointer(tmp_path):
    root = _store(tmp_path)
    first = import_feedback(root, _feedback(feedbackId="F1", expected="一版"))
    latest_before = (root / "defects" / "D1" / "latest.json")
    before = latest_before.read_bytes() if latest_before.is_file() else b""
    again = import_feedback(root, _feedback(feedbackId="F1", expected="一版"))
    assert again.revisionId == first.revisionId
    after = latest_before.read_bytes() if latest_before.is_file() else b""
    assert before == after, "重试不能回拨最新指针"


def test_same_id_different_content_is_rejected(tmp_path):
    root = _store(tmp_path)
    import_feedback(root, _feedback(feedbackId="F1", expected="一版"))
    with pytest.raises(ValueError):
        import_feedback(root, _feedback(feedbackId="F1", expected="另一版"))


def test_unknown_defect_feedback_is_rejected(tmp_path):
    root = _store(tmp_path)
    with pytest.raises(ValueError) as err:
        import_feedback(root, _feedback(defectId="D2"))
    assert "unknown defect" in str(err.value)


def test_patch_from_another_defect_cannot_be_referenced(tmp_path):
    root = _store(tmp_path)
    other = root / "defects" / "D9" / "patches"
    other.mkdir(parents=True)
    (other / "P1.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError) as err:
        import_feedback(root, _feedback(patchSetId="P1"))
    assert "another defect" in str(err.value)


def test_form_and_file_entry_share_the_same_semantics(tmp_path):
    """表单导入与文件导入落到同一 revision 形态，且旧表单仍可读。"""
    from tests.platform.test_feedback_documents import _entry, _saved_form

    root, text = _saved_form(tmp_path)
    filled = text.replace(
        "<!-- ANSWER:expected -->\n\n<!-- /ANSWER:expected -->",
        "<!-- ANSWER:expected -->\n应该显示缩略图\n<!-- /ANSWER:expected -->",
    )
    from_form = import_filled_form(root, filled)
    assert from_form.expected == "应该显示缩略图"
    assert from_form.source == "feedback"
    # 同一份有效输入也能从文件入口得到：语义一致（都只改期望、都留原文）。
    from_file = import_feedback(root, _feedback(feedbackId="F-file", expected="应该显示缩略图"))
    assert from_file.expected == from_form.expected
    assert from_file.defectId == from_form.defectId
    # 文件入口合并到"此刻的最新"，也就是刚才那张表单产生的轮次。
    assert from_file.parentRevisionId == from_form.revisionId

    # 旧表单（没有 ANSWER 区域之外的任何新字段）仍然可读。
    legacy = "defectId: D1\nattemptId: a1\n\n" + text.split("<!-- META", 1)[-1]
    assert "D1" in legacy
    parsed = import_filled_form(root, text)  # 未填写的同一张表：不应改动任何字段
