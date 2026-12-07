"""Merge feedback without replacing the effective ticket by a free-text note."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from bugfix_contracts.repair import Feedback, InputRevision

ChangeKind = Literal[
    "supplement_fact", "change_expected", "reject_hypothesis", "report_failure",
    "acceptance", "unknown",
]

# 自由文本只有在能明确识别时才生成更新；否则保留歧义，不猜。
_TEXT_CUES: tuple[tuple[ChangeKind, tuple[str, ...]], ...] = (
    ("report_failure", ("仍失败", "还是失败", "还是不行", "依然失败", "没修好", "未修复", "still fails")),
    ("reject_hypothesis", ("不是这个原因", "排除", "假设不成立", "ruled out", "not the cause")),
    ("change_expected", ("应该改为", "预期改为", "期望是", "应该显示", "预期是")),
    ("supplement_fact", ("补充", "另外", "实际上", "实际表现")),
    ("acceptance", ("验证通过", "已通过", "验收通过", "可以了", "confirmed")),
)


@dataclass(frozen=True)
class DetectedChange:
    kind: ChangeKind
    field: str | None
    source: Literal["explicit", "text", "state"]
    evidence: str


def classify_feedback(feedback: Feedback) -> list[DetectedChange]:
    """把一条反馈拆成多项变化；显式字段优先，自由文本只取可明确识别的部分。

    一条消息可以同时"报告失败 + 改预期"（典型：已应用仍失败，预期改为移除）。
    识别不出来时返回 ``kind="unknown"``，不静默丢掉原文。
    """
    changes: list[DetectedChange] = []
    for field_name in ("observed", "expected", "steps"):
        if getattr(feedback, field_name) is not None:
            kind: ChangeKind = "change_expected" if field_name == "expected" else "supplement_fact"
            changes.append(DetectedChange(kind, field_name, "explicit", f"field:{field_name}"))
        if field_name in feedback.clearFields:
            changes.append(DetectedChange("change_expected", field_name, "explicit", f"clear:{field_name}"))
    if feedback.removeAttachmentIds:
        changes.append(DetectedChange(
            "supplement_fact", "attachments", "explicit",
            "remove:" + ",".join(feedback.removeAttachmentIds),
        ))
    if feedback.attachments:
        changes.append(DetectedChange("supplement_fact", "attachments", "explicit", "add:attachments"))
    for answer in feedback.questionAnswers or ():
        changes.append(DetectedChange("supplement_fact", "questionAnswers", "explicit",
                                      f"answer:{answer.questionId}"))
    text = (feedback.text or "").strip()
    if text:
        lowered = text.lower()
        for kind, cues in _TEXT_CUES:
            if any(cue in text or cue in lowered for cue in cues):
                changes.append(DetectedChange(kind, None, "text", _quote(text)))
    if feedback.kind != "unknown":
        changes.append(DetectedChange(feedback.kind, None, "explicit", f"kind:{feedback.kind}"))  # type: ignore[arg-type]
    if feedback.acceptance != "pending":
        changes.append(DetectedChange("acceptance", "acceptance", "state", f"acceptance:{feedback.acceptance}"))
    if feedback.application not in ("unknown",):
        changes.append(DetectedChange("report_failure", "application", "state",
                                      f"application:{feedback.application}"))
    if not changes:
        changes.append(DetectedChange("unknown", None, "text", _quote(text) or "empty feedback"))
    # 去重但保持首次出现的顺序：同一条消息的重复线索只记一次。
    return list({(c.kind, c.field, c.source, c.evidence): c for c in changes}.values())


def _quote(text: str, limit: int = 80) -> str:
    collapsed = " ".join(str(text).split())
    return collapsed[:limit]


def is_negative_acceptance(feedback: Feedback) -> bool:
    """用户说"已应用但还是不行"：既是负验收，也可能带来新目标。"""
    if feedback.acceptance == "rejected":
        return True
    if feedback.acceptance == "regression_reported":
        return True
    text = feedback.text or ""
    return any(cue in text for cue in ("仍失败", "还是失败", "还是不行", "没修好", "未修复"))

def merge_revision(parent: InputRevision, feedback: Feedback) -> InputRevision:
    if parent.defectId != feedback.defectId:
        raise ValueError("feedback defect does not match parent")
    if feedback.parentRevisionId and feedback.parentRevisionId != parent.revisionId:
        raise ValueError("unknown parent revision")
    data = parent.model_dump()
    for key in ("observed", "expected", "steps"):
        value = getattr(feedback, key)
        if value is not None:
            data[key] = value
        if key in feedback.clearFields:
            data[key] = None
    data.update(revisionId=f"{feedback.defectId}:{feedback.feedbackId}",
                parentRevisionId=parent.revisionId, parentId=parent.revisionId,
                feedbackText="\n\n".join(x for x in [parent.feedbackText, feedback.text] if x), source="feedback")
    data["attachments"] = list(dict.fromkeys(
        x for x in parent.attachments + feedback.attachments
        if x not in feedback.removeAttachmentIds))
    answers = list(parent.questionAnswers or [])
    latest = {a.questionId: i for i, a in enumerate(answers)}
    for item in feedback.questionAnswers or []:
        payload = item.model_copy(update={"answerRevisionId": item.answerRevisionId or data["revisionId"]})
        if item.questionId in latest:
            answers[latest[item.questionId]] = payload
        else:
            latest[item.questionId] = len(answers)
            answers.append(payload)
    data["questionAnswers"] = [a.model_dump() if hasattr(a, "model_dump") else a for a in answers]
    return InputRevision.model_validate(data)
