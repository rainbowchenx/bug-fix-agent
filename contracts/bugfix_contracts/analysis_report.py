from __future__ import annotations

from typing import Any, Literal, Optional, Self

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from bugfix_contracts.routing import AcceptanceCriterion, SearchHint, RouteDecision

from bugfix_contracts.repair import (
    Claim,
    InputRevision,
    Question,
    QuestionResolution,
    WorkspaceSnapshot,
)
from bugfix_contracts.defect_batch import SourceDocument, InputQuality
from bugfix_contracts.common import CONTRACT_SCHEMA_VERSION, Confidence

ANALYSIS_REPORT_SCHEMA_VERSION = CONTRACT_SCHEMA_VERSION

TicketOutcome = Literal[
    "patch_ready",
    "plan_only",
    "needs_test_env",
    "needs_ticket_info",
    "needs_design_input",
    "outside_workspace",
    "no_change_needed",
    "not_code",
    "config_or_dependency",
    "unlocalized",
    "other_blocked",
]


class TicketBlockers(BaseModel):
    kind: str = Field(min_length=1)
    detail: str = ""
    libraryRef: Optional[str] = None
    libraryQuote: Optional[str] = None
    missingInfo: Optional[list[str]] = None
    envNeeds: Optional[list[str]] = None


class TicketSlice(BaseModel):
    acceptanceCriteria: Optional[list[AcceptanceCriterion]] = None
    searchHints: Optional[list[SearchHint]] = None
    hintReasons: Optional[list[str]] = None
    sourceDocument: Optional[SourceDocument] = None
    inputQuality: Optional[InputQuality] = None
    revisionId: Optional[str] = None
    attachmentRefs: list[str] = Field(default_factory=list)
    title: Optional[str] = None
    testModule: Optional[str] = None
    titleTag: Optional[str] = None
    intent: Optional[str] = None
    pool: Optional[str] = None
    observed: Optional[str] = None
    expected: Optional[str] = None
    steps: Optional[str] = None
    status: Optional[str] = None
    severity: Optional[str] = None
    reasonCode: Optional[str] = None
    reasonDetail: Optional[str] = None

    @model_serializer(mode="wrap")
    def _serialize_ticket_input(self, handler):
        payload = handler(self)
        for field in ("acceptanceCriteria", "searchHints", "hintReasons"):
            if payload.get(field) is None:
                payload.pop(field, None)
        return payload


class LocCandidate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    repoPath: str = "."
    path: str
    symbol: Optional[str] = None
    why: Optional[str] = None
    source: Optional[str] = None
    snippet: Optional[str] = None
    excerpt: Optional[str] = None
    snippetSource: Optional[str] = None
    evidenceId: Optional[str] = None


class Localization(BaseModel):
    candidates: list[LocCandidate] = Field(default_factory=list)
    notes: Optional[str] = None
    degradedSearch: Optional[bool] = None


class RootCause(BaseModel):
    claims: list[Claim] = Field(default_factory=list)
    questions: list[Question] | None = None
    summary: str = ""
    ruledOut: list[str] = Field(default_factory=list)
    openQuestions: list[str] = Field(default_factory=list)


class ProposedFix(BaseModel):
    summary: str = Field(min_length=1)
    steps: list[str] = Field(default_factory=list)
    targetFiles: Optional[list[str]] = None


class PatchInfo(BaseModel):
    path: Optional[str] = None
    summary: Optional[str] = None
    commitMessage: Optional[str] = None
    bundleDigest: Optional[str] = None


class SuggestedVerify(BaseModel):
    model_config = ConfigDict(extra="ignore")

    steps: list[str] = Field(default_factory=list)
    executed: bool = False
    commands: list[dict[str, Any]] = Field(default_factory=list)
    behavior: dict[str, Any] = Field(default_factory=dict)
    targetResults: list[dict[str, str]] = Field(default_factory=list)
    guidance: dict[str, Any] = Field(default_factory=dict)

    @model_serializer(mode="wrap")
    def _serialize_suggested_verify(self, handler):
        payload = handler(self)
        if not payload.get("behavior"):
            payload.pop("behavior", None)
        if not payload.get("targetResults"):
            payload.pop("targetResults", None)
        if not payload.get("guidance"):
            payload.pop("guidance", None)
        return payload


class SdkUsage(BaseModel):
    sdkCalls: int = 0
    sdkResults: int = 0
    turnReports: int = 0
    usageReports: int = 0
    turns: int = 0
    inputTokens: int = 0
    outputTokens: int = 0
    cacheReadTokens: int = 0
    cacheWriteTokens: int = 0
    costUsd: Optional[float] = None
    costComplete: bool = True
    costMissingSegments: int = 0
    billingSessionCosts: dict[str, float] = Field(default_factory=dict)
    billingSessionTurns: dict[str, int] = Field(default_factory=dict)
    billingSessionTokens: dict[str, dict[str, int]] = Field(default_factory=dict)

    def plus(self, other: Self) -> Self:
        # Older reports and external runners can have totals without session maps.
        # Keep that portion additive through repeated merges and mark its cost uncertain.
        usages = (self, other)
        untracked = sum(
            max(0.0, (item.costUsd or 0.0) - sum(item.billingSessionCosts.values()))
            for item in usages
        )
        costs = dict(self.billingSessionCosts)
        for sid, value in other.billingSessionCosts.items():
            costs[sid] = max(costs.get(sid, 0.0), float(value))
        turns = dict(self.billingSessionTurns)
        for sid, value in other.billingSessionTurns.items():
            turns[sid] = max(turns.get(sid, 0), int(value))
        tokens = dict(self.billingSessionTokens)
        for sid, value in other.billingSessionTokens.items():
            previous = tokens.get(sid, {})
            tokens[sid] = {**previous, **{key: max(previous.get(key, 0), n) for key, n in value.items()}}
        counted = {
            key: int(getattr(self, key) or 0) + int(getattr(other, key, 0) or 0)
            for key in self.model_dump()
            if key not in {
                "billingSessionCosts", "billingSessionTurns", "billingSessionTokens",
                "costUsd", "turns", "inputTokens", "outputTokens", "cacheReadTokens",
                "cacheWriteTokens", "costComplete",
            } and isinstance(getattr(self, key), int)
        }
        merged = type(self)(
            **counted,
            billingSessionCosts=costs,
            billingSessionTurns=turns,
            billingSessionTokens=tokens,
            costComplete=self.costComplete and other.costComplete,
        )
        if costs or any(item.costUsd is not None for item in usages):
            merged.costUsd = float(sum(costs.values())) + untracked
        if untracked > 1e-10 or any(item.costUsd is not None and not item.billingSessionCosts for item in usages):
            merged.costComplete = False
        merged.turns = sum(turns.values()) + sum(
            max(0, item.turns - sum(item.billingSessionTurns.values())) for item in usages
        )
        for attr, key in (("inputTokens", "input"), ("outputTokens", "output"),
                          ("cacheReadTokens", "cache_read"), ("cacheWriteTokens", "cache_write")):
            total = sum(values.get(key, 0) for values in tokens.values())
            for item in usages:
                tracked = sum(values.get(key, 0) for values in item.billingSessionTokens.values())
                total += max(0, getattr(item, attr) - tracked)
            setattr(merged, attr, total)
        if merged.costMissingSegments:
            merged.costComplete = False
        return merged


class RepairUsage(SdkUsage):
    independentReviews: int = 0
    investigationCalls: int = 0
    investigationReminders: int = 0
    duplicateInvestigationsBlocked: int = 0
    readCalls: int = 0
    grepGlobCalls: int = 0
    shellCalls: int = 0
    shellEditCalls: int = 0
    editCalls: int = 0
    elapsedMs: int = 0
    firstEditMs: int | None = None
    afterLastEditMs: int | None = None

    def plus(self, other: SdkUsage) -> "RepairUsage":
        merged = super().plus(other)
        merged.firstEditMs = self.firstEditMs
        if isinstance(other, RepairUsage):
            if self.firstEditMs is None and other.firstEditMs is not None:
                merged.firstEditMs = self.elapsedMs + other.firstEditMs
            merged.afterLastEditMs = other.afterLastEditMs
            if other.afterLastEditMs is None and self.afterLastEditMs is not None:
                merged.afterLastEditMs = self.afterLastEditMs + other.elapsedMs
        return merged


class AnalysisUsage(SdkUsage):
    batchReadCalls: int = 0
    batchReadRanges: int = 0
    readCalls: int = 0
    readRequests: int = 0
    readBlocked: int = 0
    readResultLines: int = 0
    readResultBytes: int = 0
    duplicateReadsBlocked: int = 0
    duplicateSearchesBlocked: int = 0
    upstreamReadsBlocked: int = 0
    upstreamSearchesReused: int = 0
    codeGraphCalls: int = 0
    codeGraphRequests: int = 0
    codeGraphBlocked: int = 0
    grepGlobCalls: int = 0
    grepGlobRequests: int = 0
    grepGlobBlocked: int = 0
    reusedReferences: int = 0
    upstreamReferencesUsed: int = 0


class FormatRepairUsage(BaseModel):
    """完整候选的格式/引用纠错用量；不计入 analysisUsage.turns。"""

    attempts: int = 0
    turns: int = 0
    recovered: bool = False


class TicketReport(BaseModel):
    routeDecision: Optional[RouteDecision] = None
    @model_validator(mode="after")
    def _route_decision_matches_ticket(self):
        if self.routeDecision is not None and self.routeDecision.defectId != self.defectId:
            raise ValueError("route decision belongs to a different defect")
        return self

    attemptId: Optional[str] = None
    baselineShas: Optional[dict[str, str]] = None
    repairShas: Optional[dict[str, str]] = None
    diagnosticPatch: Optional[PatchInfo] = None
    deliveryError: Optional[str] = None
    analysisStatus: Literal["completed", "incomplete", "not_executed"] = "not_executed"
    analysisUsage: Optional[AnalysisUsage] = None
    repairUsage: Optional[RepairUsage] = None
    formatRepairUsage: Optional[FormatRepairUsage] = None
    sdkTurnBudgetUsed: Optional[int] = None
    phaseSeconds: Optional[dict[str, float]] = None
    actionability: dict[str, Any] = Field(default_factory=dict)
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    model_config = ConfigDict(extra="ignore")

    defectId: str = Field(min_length=1)
    ticket: TicketSlice = Field(default_factory=TicketSlice)
    localization: Localization = Field(default_factory=Localization)
    rootCause: RootCause = Field(default_factory=RootCause)
    outcome: TicketOutcome
    proposedFix: Optional[ProposedFix] = None
    patch: Optional[PatchInfo] = None
    blockers: Optional[TicketBlockers] = None
    suggestedVerify: SuggestedVerify = Field(default_factory=SuggestedVerify)
    confidence: Confidence = "low"
    verifyStatus: Literal["passed", "failed", "blocked", "skipped"] = "skipped"

    @model_serializer(mode="wrap")
    def _serialize_ticket_report(self, handler):
        payload = handler(self)
        if payload.get("routeDecision") is None:
            payload.pop("routeDecision", None)
        return payload

    @model_validator(mode="after")
    def _outcome_body(self) -> TicketReport:
        actionable = self.outcome in ("patch_ready", "plan_only")
        if actionable and (self.proposedFix is None or not self.proposedFix.summary):
            raise ValueError(f"{self.outcome} requires proposedFix.summary")
        if not actionable and self.blockers is None:
            raise ValueError(f"{self.outcome} requires blockers")
        return self


class ReportSummary(BaseModel):
    total: int = Field(ge=0)
    byOutcome: dict[str, int] = Field(default_factory=dict)


class AnalysisReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    runtimeProfile: dict[str, Any] = Field(default_factory=dict)
    skillDiscovery: list[dict[str, Any]] = Field(default_factory=list)
    skillUsage: list[dict[str, Any]] = Field(default_factory=list)
    batchWorktree: Optional[str] = None
    batchBranch: Optional[str] = None
    batchWorktrees: list[dict[str, Any]] = Field(default_factory=list)
    batchWorktreeCleanup: list[str] = Field(default_factory=list)
    batchWorktreeNote: Optional[str] = None
    schemaVersion: Literal["0.4.0"]
    productLine: str = Field(min_length=1)
    workDir: str = Field(min_length=1)
    generatedAt: str = Field(min_length=1)
    openMr: bool = False
    applyFix: bool = False
    mrUrl: Optional[str] = None
    integrateMode: Literal["none", "single_mr"] = "none"
    summary: Optional[ReportSummary] = None
    boundSkills: list[str] = Field(default_factory=list)
    tickets: list[TicketReport]


class AnalysisSnapshot(BaseModel):
    """不可覆盖的逐票分析真源。digest 是规范化内容摘要，不含本字段自身。"""

    model_config = ConfigDict(extra="ignore")

    ticketReport: TicketReport
    effectiveRevision: Optional[InputRevision] = None
    workspaceSnapshot: Optional[WorkspaceSnapshot] = None
    questionResolutions: list[QuestionResolution] = Field(default_factory=list)
    questionLedger: list[Question] = Field(default_factory=list)
    parentAttemptId: Optional[str] = None
    digest: str = Field(min_length=1)
    baseRevisionId: Optional[str] = None


def validate_analysis_report(data: Any) -> AnalysisReport:
    return AnalysisReport.model_validate(data)


def safe_validate_analysis_report(data: Any) -> tuple[bool, AnalysisReport | str]:
    try:
        return True, AnalysisReport.model_validate(data)
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def normalize_root(root: dict) -> dict:
    data=dict(root)
    if data.get('questions') is not None:
        questions=[Question.model_validate(q) for q in data['questions']]
        data['questions']=[q.model_dump() for q in questions]
        data['openQuestions']=[q.reason for q in questions]
    claims=[Claim.model_validate(c) for c in data.get('claims',[])]
    for claim in claims:
        if claim.status=='supported' and (not claim.evidenceRefs or claim.assumptions):
            claim.status='conditional' if claim.assumptions else 'unverified'
    ids=[c.claimId for c in claims]
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate claimId')
    for question in data.get('questions') or []:
        if not set(question['relatedClaimIds']).issubset(ids):
            raise ValueError('question references unknown claim')
    if claims and not any(c.status == 'supported' and c.role == 'conclusion' for c in claims):
        summary=data.get('summary') or ''
        data['summary']=('[Conditional / unverified] ' + summary if not summary.startswith('[Conditional / unverified]') else summary) if summary else summary
    if 'claims' in data:
        data['claims']=[c.model_dump() for c in claims]
    return data
