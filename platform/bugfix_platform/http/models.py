from __future__ import annotations

from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field


class CreateRunOptions(BaseModel):
    analyzeMode: Optional[Literal["heuristic", "sdk"]] = None
    cartographyMode: Optional[Literal["heuristic", "sdk"]] = None
    cartographyProfile: Optional[
        Literal["electron_node", "micro_frontend", "device_web", "unknown"]
    ] = None
    routingMode: Optional[Literal["off", "shadow", "adaptive"]] = None
    """按票分级：off（默认）/ shadow（只算只记）/ adaptive（L1 直发交接）。"""
    skillsDirs: list[str] = Field(
        default_factory=list,
        description="Agent-2/3 overlay skill roots; overlay outranks package SOP",
    )
    repairSkillPath: Optional[str] = Field(
        default=None,
        description="Required user repair Skill (file/dir/native name)",
    )
    agent3McpTools: list[str] = Field(
        default_factory=list,
        description="Exact repository MCP tool names approved for this Agent 3 run",
    )
    skipAgent2: bool = False
    skipAgent3: bool = False
    openMr: bool = False
    applyFix: bool = False


class CreateRunRequest(BaseModel):
    """Agent-2→3 run request. Agent-1 defect-batch is prepared outside LangGraph."""

    workDir: str = Field(min_length=1)
    productLine: str | None = Field(default=None, min_length=1, description="Must match defectBatch.productLine if supplied")
    defectBatch: Union[str, dict[str, Any]] = Field(
        description="Path to defect-batch.json, or inline defect-batch object"
    )
    posture: Literal["alpha", "beta"] | None = Field(default=None, description="Must match defectBatch.posture if supplied")
    options: CreateRunOptions = Field(default_factory=CreateRunOptions)


class CreateRunResponse(BaseModel):
    runId: str
    workDir: str


class RunArtifactsRef(BaseModel):
    defectBatchPath: Optional[str] = None
    codeKnowledgePath: Optional[str] = None
    analysisReportPath: Optional[str] = None


class RunStatusResponse(BaseModel):
    runId: str
    workDir: str
    status: Literal["queued", "running", "succeeded", "failed"]
    stage: Optional[str] = None
    error: Optional[str] = None
    funnel: Optional[dict[str, int]] = None
    profile: Optional[str] = None
    summary: Optional[dict[str, Any]] = None
    artifacts: RunArtifactsRef = Field(default_factory=RunArtifactsRef)
    schemaVersion: str = "3-agent-0.1"


class HealthResponse(BaseModel):
    ok: bool = True
    service: str = "bugfix-agent"
    version: str
