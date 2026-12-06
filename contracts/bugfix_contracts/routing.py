"""Shared inputs and decisions for adaptive defect investigation."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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
