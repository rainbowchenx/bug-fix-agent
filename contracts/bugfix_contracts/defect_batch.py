from __future__ import annotations

import json

from pathlib import Path
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

# defect-batch 单独升版：0.5.0 删掉了下游不读的字段与 clusters[]，其余产物仍是 CONTRACT_SCHEMA_VERSION。
DEFECT_BATCH_SCHEMA_VERSION = "0.5.0"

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
    intentRationale: Optional[str] = None
    expectQuality: ExpectQuality
    reasonCode: Optional[str] = None
    reasonDetail: Optional[str] = None
    observed: Optional[str] = None
    expected: Optional[str] = None
    steps: Optional[str] = None
    preAnalysisSupplement: Optional[str] = None
    status: Optional[str] = None
    severity: Optional[str] = None
    revisionId: Optional[str] = None
    """指向 ``InputRevision``；缺省表示本票尚未做保真修订。"""
    attachmentRefs: Optional[list[str]] = None
    sourceDocument: Optional[SourceDocument] = None
    inputQuality: InputQuality = Field(default_factory=InputQuality)


class DefectBatch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schemaVersion: Literal["0.5.0"]
    productLine: str
    posture: Posture = "beta"
    generatedAt: str
    funnel: dict[str, int]
    tickets: list[BatchTicket]


def validate_defect_batch(data: Any) -> DefectBatch:
    """按契约校验 ``defect-batch`` 载荷。

    Args:
        data: dict 或已接近契约形状的对象。

    Returns:
        校验通过的 ``DefectBatch``。

    Raises:
        ValidationError: 字段或类型不符合 v0.1 契约。
    """
    return DefectBatch.model_validate(data)


def safe_validate_defect_batch(data: Any) -> tuple[bool, DefectBatch | str]:
    try:
        return True, DefectBatch.model_validate(data)
    except Exception as e:  # noqa: BLE001
        return False, str(e)


# 路径 / 已解析 dict / 已构造模型 —— 三种入口都用它标注。
DefectBatchInput = Union[str, Path, dict[str, Any], DefectBatch]


def load_defect_batch(value: DefectBatchInput) -> DefectBatch:
    """加载并校验 defect-batch（路径 / dict / 已构造模型）。

    住在 ``contracts/`` 而不是 ``workflow/`` 或 ``defect_batch/``：``apply-review``
    （图外，Agent-1）和 LangGraph 父编排（平台侧）都要用它，两侧共享的只有
    ``contracts/``。放错一侧就会把另一侧本不该有的模块拖进产物。
    """
    if isinstance(value, DefectBatch):
        return value
    if isinstance(value, dict):
        return validate_defect_batch(value)
    data = json.loads(Path(value).read_text(encoding="utf-8-sig"))
    return validate_defect_batch(data)
