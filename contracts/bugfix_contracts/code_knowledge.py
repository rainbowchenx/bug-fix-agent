from __future__ import annotations

import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from bugfix_contracts.routing import RouteDecision

from bugfix_contracts.common import CONTRACT_SCHEMA_VERSION, Confidence
from bugfix_contracts.repair import AnalysisSearchRecord

CODE_KNOWLEDGE_SCHEMA_VERSION = CONTRACT_SCHEMA_VERSION

CartographyProfile = Literal[
    "electron_node",
    "micro_frontend",
    "device_web",
    "unknown",
]
MatchSource = Literal["codegraph", "grep", "heuristic", "claude_md", "model_reported"]
MatchGap = Literal["no_path_token_overlap"]
FactValidity = Literal["unverified", "reference_verified", "rejected"]
FactSource = Literal["model_reported", "tool_observed"]
AcceptanceStatus = Literal["accepted", "rejected", "isolated"]
StorageStatus = Literal["saved", "artifact_error", "not_saved"]
ParseAction = Literal["isolate", "coerce", "drop", "reject", "record"]


class RepoRoot(BaseModel):
    path: str = Field(min_length=1)
    gitHead: Optional[str] = None
    fingerprint: Optional[str] = None


class CodeReference(BaseModel):
    """Fact 引用只说明来源位置；存在路径不等于 claim 因果成立。"""

    model_config = ConfigDict(extra="forbid")

    repoId: str = Field(min_length=1)
    path: str = Field(min_length=1)
    revision: Optional[str] = None
    contentDigest: Optional[str] = None
    snippet: Optional[str] = None
    startLine: Optional[int] = None
    endLine: Optional[int] = None


class InvestigationFact(BaseModel):
    """生产事实。字符串只是适配器输入，不能直接写入本类型。"""

    model_config = ConfigDict(extra="forbid")

    claim: str = Field(min_length=1)
    reference: Optional[CodeReference] = None
    validity: FactValidity = "unverified"
    source: FactSource = "model_reported"
    evidenceId: Optional[str] = None


class ParseIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fieldPath: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    action: ParseAction
    rawRef: Optional[str] = None


class RawResponseRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    digest: str = Field(min_length=1)
    callId: str = Field(min_length=1)
    truncated: bool = False


class MatchCandidate(BaseModel):
    repoPath: str = "."
    path: str = Field(min_length=1)
    symbol: Optional[str] = None
    why: str = ""
    source: MatchSource = "heuristic"


class DefectCodeMatch(BaseModel):
    routeDecision: Optional[RouteDecision] = None
    @model_validator(mode="after")
    def _route_decision_matches_ticket(self):
        if self.routeDecision is not None and self.routeDecision.defectId != self.defectId:
            raise ValueError("route decision belongs to a different defect")
        return self

    defectId: str = Field(min_length=1)
    clusterId: Optional[str] = None
    title: Optional[str] = None
    candidates: list[MatchCandidate] = Field(default_factory=list)
    confidence: Confidence = "low"
    gap: Optional[MatchGap] = None
    """空候选原因。``no_path_token_overlap`` = 票面词与路径词表不重合，不是检索失败。"""
    investigationStatus: Optional[
        Literal["not_investigated", "search_draft", "partial", "complete", "failed"]
    ] = None
    """Agent-2 逐票覆盖。缺省表示旧产物未声明，不能当成已调查。"""
    investigationDisposition: Optional[Literal["handoff", "waiting_feedback"]] = None
    investigationRetryable: Optional[bool] = None
    searchedScopes: list[str] = Field(default_factory=list)
    observedScopes: list[str] = Field(default_factory=list)
    openQuestions: list[str] = Field(default_factory=list)
    facts: list[InvestigationFact] = Field(default_factory=list)
    hypotheses: list[str] = Field(default_factory=list)
    ruledOut: list[str] = Field(default_factory=list)
    nextChecks: list[str] = Field(default_factory=list)
    screenshotClues: list[str] = Field(default_factory=list)
    """Agent-2 从票面截图读出的可见线索（界面文字、菜单路径、报错文案）。没读过截图的票程序会清空。"""
    investigationSource: Literal["model_reported", "tool_observed"] = "model_reported"
    acceptanceStatus: Optional[AcceptanceStatus] = None
    storageStatus: Optional[StorageStatus] = None


class SpecEntry(BaseModel):
    path: str
    kind: Literal[
        "guide", "skill", "rule", "command", "agent_def", "doc_ref", "dr", "ds", "unknown"
    ] = "unknown"
    source: Literal["claude_dir", "repo_root", "explicit", "follow_ref"] = "repo_root"


class SpecAtlas(BaseModel):
    frameworkId: str = "unknown"
    entries: list[SpecEntry] = Field(default_factory=list)
    drDs: list[dict[str, Any]] = Field(default_factory=list)
    bindings: list[dict[str, Any]] = Field(default_factory=list)


class ArchModule(BaseModel):
    id: str
    path: Optional[str] = None
    role: Optional[str] = None
    shared: Optional[bool] = None
    notes: Optional[str] = None


class TechStack(BaseModel):
    languages: list[str] = Field(default_factory=list)
    frameworks: list[str] = Field(default_factory=list)
    notes: str = ""


class Architecture(BaseModel):
    summary: str = ""
    entryPoints: list[str] = Field(default_factory=list)
    modules: list[ArchModule] = Field(default_factory=list)


class Conventions(BaseModel):
    fromClaudeMd: list[str] = Field(default_factory=list)
    """保留字段，**不再填充**：CLAUDE.md 的正文截取没有任何定位价值，文件本身记在
    ``specAtlas.entries``。留着是为了旧产物还能通过校验。"""
    fromRules: list[str] = Field(default_factory=list)


class Capabilities(BaseModel):
    codeGraph: bool = False
    runtimeVerify: bool = False


VerifyKind = Literal["syntax", "compile", "lint", "test"]
VerifyTrial = Literal["passed", "failed", "blocked"]


class VerifyCommand(BaseModel):
    """一条改码后必须通过的检查命令。``repoPath`` 与 :class:`RepoRoot.path` 同口径。"""

    id: str = Field(min_length=1)
    kind: VerifyKind
    command: str = Field(min_length=1)
    repoPath: str = "."
    cwd: str = "."
    """相对仓根的子目录；pnpm/yarn workspace 子包的命令在这里执行。"""
    source: Literal["script", "config", "claude_md", "model"] = "script"
    note: str = ""
    trialFingerprint: Optional[str] = None
    trial: Optional[VerifyTrial] = None
    """Agent-2 建图时在源仓上试跑一次的结果。``None`` = 没试跑过（旧产物 / 试跑被关）。"""
    files: str = ""
    """非空时，执行前把仓内匹配这个 glob 的文件显式追加到命令末尾。

    显式列文件而不是传目录名：工具对不存在的目录会静默成功（实测
    ``compileall`` 对缺失目录 exit 0），那样的「通过」是假的。
    """

    @model_validator(mode="after")
    def _no_mutating_flag(self) -> VerifyCommand:
        reason = mutating_reason(self.command)
        if reason:
            raise ValueError(f"verify command must not modify files, install, serve or build: {reason}")
        return self


_MUTATING_FLAG = re.compile(
    r"(?<![\w-])--(?:fix|write|apply|output-file|out-file)\b"
    r"|\b(?:install|publish)\b"
    r"|(?:npm|pnpm|yarn|bun)\s+(?:i|add)\b"
)
_LIFECYCLE_SCRIPT = re.compile(r"\brun\s+[\w@/:.-]*?\b(build|dev|start|serve)\b")
# 缺包时会联网下载再执行；检查命令不该有这种行为。
_DOWNLOADER = re.compile(r"(?:^|[\s;&|(])(?:npx|pnpm\s+dlx|yarn\s+dlx|bunx|npm\s+exec)\b")
_GIT_WRITE = re.compile(
    r"(?:^|[\s;&|(])git\s+(?:add|commit|checkout|switch|restore|reset|clean|stash|apply|merge|rebase|pull|rm|mv|tag|push)\b"
)
_FILE_WRITE = re.compile(
    r"(?:^|[\s;&|(])(?:rm|del|rmdir|remove-item|move-item|copy-item|rename-item|set-content|add-content|out-file|tee)\b"
)
# 输出重定向到文件（2>&1 与 /dev/null、NUL 不算）。
_REDIRECT = re.compile(r"(?<![=<>])>>?(?![=&>])\s*(?!/dev/null\b)(?!nul\b)\S")
# 内联代码静态看不出写不写文件。
_INLINE_CODE = re.compile(
    r"(?:^|[\s;&|(])(?:python(?:3)?\s+-c|node\s+(?:-e|--eval)|ruby\s+-e|perl\s+-e|"
    r"sh\s+-c|bash\s+-c|cmd\s+/c|powershell\s+-(?:c|command))\b"
)
# 这些工具不带任何参数也直接改写文件。
_WRITES_BY_DEFAULT = re.compile(
    r"(?:^|[\s;&|(])(?:vue-cli-service\s+lint|ng\s+lint|black|isort|autopep8|ruff\s+format|rustfmt)\b"
)
_PRETTIER = re.compile(r"(?:^|[\s;&|(])prettier\b")
_PRETTIER_CHECK = re.compile(r"(?:^|\s)(?:--check|--list-different|-l)(?:\s|$)")

_MUTATING_REASONS = (
    (_MUTATING_FLAG, "modifies files, installs or publishes"),
    (_LIFECYCLE_SCRIPT, "runs a build / dev / serve script"),
    (_DOWNLOADER, "may download packages before running"),
    (_GIT_WRITE, "writes to git"),
    (_FILE_WRITE, "writes or deletes files"),
    (_REDIRECT, "redirects output into a file"),
    (_INLINE_CODE, "runs inline code that cannot be checked for writes"),
    (_WRITES_BY_DEFAULT, "tool rewrites files by default"),
)


def mutating_reason(command: str) -> str | None:
    """命令文本里能看出会改文件 / 装包 / 起服务 / 写 git 的理由；看不出返回 None。

    只是静态判断：覆盖常见写法，不是保证。执行方还要按 package.json 展开脚本正文再判一次。
    """
    text = " ".join((command or "").lower().split())
    if (command or "").strip() == "vue-cli-service lint --no-fix":
        return None
    for pattern, reason in _MUTATING_REASONS:
        if pattern.search(text):
            return reason
    if _PRETTIER.search(text) and not _PRETTIER_CHECK.search(text):
        return "prettier rewrites files unless --check or -l is given"
    return None


class CodeKnowledge(BaseModel):
    runtimeProfile: dict[str, Any] = Field(default_factory=dict)
    skillDiscovery: list[dict[str, Any]] = Field(default_factory=list)
    skillUsage: list[dict[str, Any]] = Field(default_factory=list)
    model_config = ConfigDict(extra="ignore")

    schemaVersion: Literal["0.4.0"]
    productLine: str = Field(min_length=1)
    workDir: str = Field(min_length=1)
    fixBranch: str | None = None
    investigationRuns: list[dict[str, Any]] = Field(default_factory=list)
    investigationProgress: dict[str, Any] = Field(default_factory=dict)
    investigationSearches: list[AnalysisSearchRecord] = Field(default_factory=list)
    partial: bool = False
    contentLoss: list[str] = Field(default_factory=list)
    """共享字段（architecture / verifyCommands / conventions / techStack / secondaryHints /
    boundSkills）被解析层 isolate 掉的元素，格式 ``<字段路径>:<原因>``。

    调查轮的 ``partial`` 只看它自己的信号，会把地图轮已经丢过内容的事实盖掉
    （hcp 2026-12-14：9 个 entryPoints 被 isolate，最终 code-knowledge.partial 仍是
    false）。有这个列表就必须 ``partial=true``，让产物和 attempt 层的 partial 一致。
    """
    generatedAt: str = Field(min_length=1)
    repoRoots: list[RepoRoot] = Field(default_factory=list)
    cartographyProfile: CartographyProfile = "unknown"
    secondaryHints: list[str] = Field(default_factory=list)
    techStack: TechStack = Field(default_factory=TechStack)
    architecture: Architecture = Field(default_factory=Architecture)
    conventions: Conventions = Field(default_factory=Conventions)
    boundSkills: list[str] = Field(default_factory=list)
    specAtlas: SpecAtlas = Field(default_factory=SpecAtlas)
    capabilities: Capabilities = Field(default_factory=Capabilities)
    verifyCommands: list[VerifyCommand] = Field(default_factory=list)
    """改码后必须通过的语法 / 编译 / lint / 单测命令，由 Agent-2 建图时发现并试跑。"""
    defectCodeMatches: list[DefectCodeMatch] = Field(default_factory=list)


class MatchParseResult(BaseModel):
    """不可信模型响应对单票的分层校验结果；不直接写业务文件。"""

    model_config = ConfigDict(extra="forbid")

    accepted: Optional[DefectCodeMatch] = None
    issues: list[ParseIssue] = Field(default_factory=list)
    acceptedFields: list[str] = Field(default_factory=list)
    rejectedFields: list[str] = Field(default_factory=list)
    candidateRefs: list[str] = Field(default_factory=list)
    factRefs: list[str] = Field(default_factory=list)


def validate_code_knowledge(data: Any) -> CodeKnowledge:
    return CodeKnowledge.model_validate(data)


def safe_validate_code_knowledge(data: Any) -> tuple[bool, CodeKnowledge | str]:
    try:
        return True, CodeKnowledge.model_validate(data)
    except Exception as e:  # noqa: BLE001
        return False, str(e)
