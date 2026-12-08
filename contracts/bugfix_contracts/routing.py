"""Shared inputs and decisions for adaptive defect investigation."""

from typing import Any, Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field

READER_VERSION = "1.0"
"""本构建能正确解释的产物格式版本。

产物用 ``minReaderVersion`` 声明「读我需要多新的代码」。缺省表示任何读取者都够用，
现存产物因此全部保持可读；只有 adaptive 路径写出的产物才会声明它。
"""


class IncompatibleArtifactError(ValueError):
    """产物要求的读取者比本构建新；继续写入会静默丢掉它依赖的字段。"""


def _version_key(version: str) -> tuple[int, ...]:
    parts = version.split(".")
    if not parts or any(not part.isdigit() for part in parts):
        raise IncompatibleArtifactError(f"unreadable minReaderVersion: {version!r}")
    numbers = [int(part) for part in parts]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


def check_reader_version(required: str | None) -> None:
    """拒绝需要更新读取者的产物。

    尾随零不改变比较结果：``1.0`` 与 ``1.0.0`` 等价。
    """
    if required is None:
        return
    if _version_key(required) > _version_key(READER_VERSION):
        raise IncompatibleArtifactError(
            f"artifact requires reader {required}; this build reads {READER_VERSION}"
        )


ADAPTIVE_FIELDS = (
    "routeDecision", "verificationCoverage", "decisionLedger", "sdkTurnBudget",
)


def _field(carrier: Any, key: str) -> Any:
    if isinstance(carrier, dict):
        return carrier.get(key)
    return getattr(carrier, key, None)


def _adaptive_carriers(payload: dict[str, Any]) -> list[Any]:
    """发布、快照、嵌套 tickets / defectCodeMatches 都要能发现新版字段。"""
    carriers: list[Any] = [payload]
    ticket_report = payload.get("ticketReport")
    if ticket_report is not None and not isinstance(ticket_report, (str, bytes)):
        carriers.append(ticket_report)
    for key in ("tickets", "defectCodeMatches"):
        items = payload.get(key)
        if isinstance(items, list):
            carriers.extend(
                item for item in items if item is not None and not isinstance(item, (str, bytes))
            )
    return carriers


def stamp_reader_version(payload: dict[str, Any], *, when: Iterable[str] = ADAPTIVE_FIELDS) -> dict[str, Any]:
    """写了新版字段就声明最低读取者版本。

    旧读取器遇到会明确报 ``IncompatibleArtifactError``，而不是把
    ``routeDecision`` / ``verificationCoverage`` 静默丢掉继续写。
    旧产物不带新版字段时不动它，摘要逐字节不变。

    扫描顶层、``ticketReport``、``tickets[]`` 与 ``defectCodeMatches[]``，避免
    只看单票对象时正式汇总漏标。
    """
    if payload.get("minReaderVersion"):
        return payload
    fields = tuple(when)
    for carrier in _adaptive_carriers(payload):
        if any(_field(carrier, key) is not None for key in fields):
            payload["minReaderVersion"] = READER_VERSION
            break
    return payload


def require_reader_compatible(artifact: Any) -> None:
    """对已校验的契约模型做读取者门禁；模型没有该字段时放行。"""
    check_reader_version(getattr(artifact, "minReaderVersion", None))


class AcceptanceCriterion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criterionId: str = Field(min_length=1)
    expected: str = Field(min_length=1)
    source: Literal["expected", "feedback", "sourceDocument"]
    certainty: Literal["explicit", "inferred", "conflicting"]


class SearchHint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=240)
    source: Literal["title", "testModule", "observed", "expected", "steps"]
    inferred: bool = False


class RouteDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    defectId: str = Field(min_length=1)
    revisionId: str | None = None
    parentDecisionId: str | None = None
    policyVersion: str = Field(min_length=1)
    baselineFingerprint: str = Field(min_length=1)
    level: Literal["L1", "L2", "L3", "unknown"]
    nextAction: Literal["analyze", "investigate", "ask", "stop"]
    readiness: Literal["ready", "needs_information", "external", "ineligible"]
    changeRisk: Literal["low", "medium", "high", "unknown"] = "unknown"
    verification: Literal["available", "partial", "unavailable", "unknown"] = "unknown"
    reasonCodes: list[str] = Field(min_length=1)
    evidenceRefs: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    remainingAnalysisTurns: int | None = Field(default=None, ge=0)


RoutingMode = Literal["legacy", "adaptive"]


class VerificationCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criterionId: str = Field(min_length=1)
    targetDigest: str = Field(min_length=1)
    environment: str = Field(min_length=1)
    baselineCheckRef: str | None = None
