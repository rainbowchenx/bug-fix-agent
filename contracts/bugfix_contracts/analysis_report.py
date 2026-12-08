from __future__ import annotations

from typing import Any, Literal, Optional, Self

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from bugfix_contracts.routing import (
    AcceptanceCriterion,
    RouteDecision,
    SearchHint,
    require_reader_compatible,
)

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
    "not_code",
    "config_or_dependency",
    "unlocalized",
    "other_blocked",
]


class TicketBlockers(BaseModel):
    kind: str = Field(min_length=1)
    detail: str = ""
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

    def plus(self, other: Self) -> Self:
        return type(self)(**{key: value + getattr(other, key) for key, value in self.model_dump().items()})


class AnalysisUsage(SdkUsage):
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
    repairUsage: Optional[SdkUsage] = None
    sdkTurnBudgetUsed: Optional[int] = None
    sdkTurnBudget: Optional[dict[str, Any]] = None
    """整票轮次预算的实际值：上限、来源、已用、每次调用的四口径明细。"""
    decisionLedger: Optional[dict[str, Any]] = None
    """决策账本摘要：按类型耗时、每票首候选与用量来源（明细在 ledger.json）。"""
    verificationCoverage: Optional[dict[str, Any]] = None
    fastPath: Optional[dict[str, Any]] = None
    """L1 快速路径的上下文裁剪与用量；非 L1 或未启用时省略。"""
    escalation: Optional[dict[str, Any]] = None
    """局部路径发现越界影响时的升级请求；无则省略。"""
    followupRequest: Optional[dict[str, Any]] = None
    """L2/L3 需要补查时的结构化请求（问题/范围/触发证据/预算/父尝试）；无则省略。"""
    """验证等级（V0~V4）与目标覆盖：等级、证据、缺口、是否可交付/已验收。"""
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
        # 新增可选字段"空即不写"：旧产物重算摘要逐字节不变。
        for key in ("sdkTurnBudget", "decisionLedger", "verificationCoverage"):
            if payload.get(key) is None:
                payload.pop(key, None)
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
    batchWorktree: Optional[str] = None
    batchBranch: Optional[str] = None
    schemaVersion: Literal["0.4.0"]
    minReaderVersion: Optional[str] = None
    """读懂本报告所需最低读取者版本；缺省表示任何读取者都够用。"""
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
    ticketEligibility: dict[str, Any] = Field(default_factory=dict)
    """逐票当前交付资格（与历史 outcome 分开）。空即不写，旧摘要不变。"""

    @model_serializer(mode="wrap")
    def _serialize_report(self, handler):
        payload = handler(self)
        if payload.get("minReaderVersion") is None:
            payload.pop("minReaderVersion", None)
        if not payload.get("ticketEligibility"):
            payload.pop("ticketEligibility", None)
        return payload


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
    """按契约校验 ``analysis-report`` 载荷。

    Raises:
        IncompatibleArtifactError: 报告声明的最低读取者版本高于本构建。
    """
    report = AnalysisReport.model_validate(data)
    require_reader_compatible(report)
    return report


def safe_validate_analysis_report(data: Any) -> tuple[bool, AnalysisReport | str]:
    """校验失败返回 ``(False, 原因)``。

    Raises:
        IncompatibleArtifactError: 报告需要更新读取者。它不是格式错误，不能降级成
            「校验未通过」，否则调用方会带着不认识的字段继续写入。
    """
    try:
        report = AnalysisReport.model_validate(data)
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    require_reader_compatible(report)
    return True, report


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
