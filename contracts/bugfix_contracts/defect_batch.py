from __future__ import annotations

import json

from pathlib import Path
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_serializer

from bugfix_contracts.common import CONTRACT_SCHEMA_VERSION, Confidence
from bugfix_contracts.routing import (
    AcceptanceCriterion,
    SearchHint,
    require_reader_compatible,
)

DEFECT_BATCH_SCHEMA_VERSION = CONTRACT_SCHEMA_VERSION

Pool = Literal[
    "strict",
    "locatable_only",
    "needs_info",
    "hard_reject",
    "security",
    "excluded",
    "duplicate",
]
ExpectQuality = Literal["explicit", "inferred", "ambiguous", "absent"]
Intent = Literal[
    "ui_layout",
    "i18n",
    "logic",
    "data_wrong",
    "perf",
    "compat",
    "config",
    "security_scan",
    "crash",
    "unclear",
]
IntentSource = Literal["ai", "heuristic", "field_fallback", "unclear"]
Posture = Literal["alpha", "beta"]


class SourceSection(BaseModel):
    name: str
    start: int
    end: int
    text: str

class SourceDocument(BaseModel):
    recordId: str
    fieldName: str = "description"
    description: str = ""
    sha256: str
    fields: dict[str, Any] = Field(default_factory=dict)
    sections: list[SourceSection] = Field(default_factory=list)

class InputQuality(BaseModel):
    expectedOrigin: Literal["explicit", "inferred", "absent"] = "absent"
    expectedRelevance: Literal["consistent", "conflicting", "uncertain"] = "uncertain"
    issues: list[str] = Field(default_factory=list)

class RawDefect(BaseModel):
    model_config = ConfigDict(extra="ignore")

    defectId: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = ""
    status: Optional[str] = None
    flowStatus: Optional[str] = None
    testModule: Optional[str] = None
    fieldType: Optional[str] = None
    severity: Optional[str] = None
    createdAt: Optional[str] = None
    duplicateOf: Optional[str] = None
    productLine: Optional[str] = None
    metadata: Optional[dict[str, Any]] = None


class RawDefectsFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: Optional[str] = None
    productLine: Optional[str] = None
    posture: Optional[Posture] = None
    defects: list[RawDefect]


class BatchTicket(BaseModel):
    model_config = ConfigDict(extra="ignore")

    defectId: str
    title: str
    pool: Pool
    clusterId: Optional[str] = None
    testModule: Optional[str] = None
    titleTag: Optional[str] = None
    intent: Optional[Intent] = None
    intentSource: Optional[IntentSource] = None
    intentConfidence: Optional[Confidence] = None
    intentRationale: Optional[str] = None
    fieldType: Optional[str] = None
    expectQuality: ExpectQuality
    reasonCode: Optional[str] = None
    reasonDetail: Optional[str] = None
    observed: Optional[str] = None
    expected: Optional[str] = None
    steps: Optional[str] = None
    status: Optional[str] = None
    severity: Optional[str] = None
    createdAt: Optional[str] = None
    duplicate: Optional[bool] = None
    semanticFree: Optional[bool] = None
    priority: Optional[float] = None
    revisionId: Optional[str] = None
    """指向 ``InputRevision``；缺省表示本票尚未做保真修订。"""
    sourceObserved: Optional[str] = None
    sourceExpected: Optional[str] = None
    sourceSteps: Optional[str] = None
    attachmentRefs: Optional[list[str]] = None
    sourceDocument: Optional[SourceDocument] = None
    inputQuality: InputQuality = Field(default_factory=InputQuality)

    acceptanceCriteria: Optional[list[AcceptanceCriterion]] = None
    searchHints: Optional[list[SearchHint]] = None
    hintReasons: Optional[list[str]] = None


    @model_serializer(mode="wrap")
    def _serialize_ticket(self, handler):
        payload = handler(self)
        for field in ("acceptanceCriteria", "searchHints", "hintReasons"):
            if payload.get(field) is None:
                payload.pop(field, None)
        return payload


class BatchCluster(BaseModel):
    model_config = ConfigDict(extra="ignore")

    clusterId: str
    testModule: str
    titleTag: str
    intent: Intent
    size: int = Field(ge=0)
    openCount: int = Field(ge=0)
    oversized: Optional[bool] = None
    priority: Optional[float] = None
    defectIds: list[str]


class DefectBatch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: Literal["0.4.0"]
    minReaderVersion: Optional[str] = None
    """读懂本批次所需最低读取者版本；缺省表示任何读取者都够用。"""
    productLine: str
    posture: Posture = "beta"
    generatedAt: str
    funnel: dict[str, int]
    clusters: list[BatchCluster]
    tickets: list[BatchTicket]

    @model_serializer(mode="wrap")
    def _serialize_batch(self, handler):
        payload = handler(self)
        if payload.get("minReaderVersion") is None:
            payload.pop("minReaderVersion", None)
        return payload


def validate_defect_batch(data: Any) -> DefectBatch:
    """按契约校验 ``defect-batch`` 载荷。

    Args:
        data: dict 或已接近契约形状的对象。

    Returns:
        校验通过的 ``DefectBatch``。

    Raises:
        ValidationError: 字段或类型不符合 v0.1 契约。
        IncompatibleArtifactError: 批次声明的最低读取者版本高于本构建。
    """
    batch = DefectBatch.model_validate(data)
    require_reader_compatible(batch)
    return batch


def safe_validate_defect_batch(data: Any) -> tuple[bool, DefectBatch | str]:
    """校验失败返回 ``(False, 原因)``。

    Raises:
        IncompatibleArtifactError: 批次需要更新读取者。它不是格式错误，不能降级成
            「校验未通过」，否则调用方会带着不认识的字段继续写入。
    """
    try:
        batch = DefectBatch.model_validate(data)
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    require_reader_compatible(batch)
    return True, batch


# 路径 / 已解析 dict / 已构造模型 —— 三种入口都用它标注。
DefectBatchInput = Union[str, Path, dict[str, Any], DefectBatch]


def load_defect_batch(value: DefectBatchInput) -> DefectBatch:
    """加载并校验 defect-batch（路径 / dict / 已构造模型）。

    住在 ``contracts/`` 而不是 ``workflow/`` 或 ``defect_batch/``：``apply-review``
    （图外，Agent-1）和 LangGraph 父编排（平台侧）都要用它，两侧共享的只有
    ``contracts/``。放错一侧就会把另一侧本不该有的模块拖进产物。

    Raises:
        IncompatibleArtifactError: 批次声明的最低读取者版本高于本构建。
    """
    if isinstance(value, DefectBatch):
        batch = value
    elif isinstance(value, dict):
        batch = validate_defect_batch(value)
    else:
        data = json.loads(Path(value).read_text(encoding="utf-8"))
        batch = validate_defect_batch(data)
    require_reader_compatible(batch)
    return batch
