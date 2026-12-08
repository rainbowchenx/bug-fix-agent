"""最低读取者版本门禁：不兼容产物必须拒绝写入，而不是静默丢字段。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugfix_contracts.analysis_report import (
    AnalysisReport,
    safe_validate_analysis_report,
    validate_analysis_report,
)
from bugfix_contracts.code_knowledge import (
    CodeKnowledge,
    safe_validate_code_knowledge,
    validate_code_knowledge,
)
from bugfix_contracts.defect_batch import (
    DefectBatch,
    load_defect_batch,
    safe_validate_defect_batch,
    validate_defect_batch,
)
from bugfix_contracts.routing import (
    READER_VERSION,
    IncompatibleArtifactError,
    check_reader_version,
)

BATCH = {
    "schemaVersion": "0.4.0", "productLine": "hc", "posture": "alpha",
    "generatedAt": "2026-01-01T00:00:00Z", "funnel": {"total": 0},
    "clusters": [], "tickets": [],
}
KNOWLEDGE = {
    "schemaVersion": "0.4.0", "productLine": "hc", "workDir": "/repo",
    "generatedAt": "2026-01-01T00:00:00Z", "partial": False, "defectCodeMatches": [],
}
REPORT = {
    "schemaVersion": "0.4.0", "productLine": "hc", "workDir": "/repo",
    "generatedAt": "2026-01-01T00:00:00Z", "tickets": [],
}
ARTIFACTS = [("defect-batch", BATCH), ("code-knowledge", KNOWLEDGE), ("analysis-report", REPORT)]


@pytest.mark.parametrize("required", ["2.0", "1.1", "1.0.1", "2"])
def test_newer_reader_requirement_is_rejected(required):
    with pytest.raises(IncompatibleArtifactError, match="requires reader"):
        check_reader_version(required)


@pytest.mark.parametrize("required", [None, "1.0", "1.0.0", "1", "0.9"])
def test_known_or_absent_requirement_passes(required):
    check_reader_version(required)


@pytest.mark.parametrize("required", ["", "latest", "1.x", "v1.0", "1.0-rc1"])
def test_unreadable_requirement_is_rejected_not_ignored(required):
    """无法比较的版本号不能当放行——那等于门禁不存在。"""
    with pytest.raises(IncompatibleArtifactError, match="unreadable minReaderVersion"):
        check_reader_version(required)


def test_reader_version_matches_the_declared_constant():
    check_reader_version(READER_VERSION)


@pytest.mark.parametrize(("name", "payload"), ARTIFACTS)
def test_artifacts_without_requirement_stay_readable(name, payload):
    """现存产物没有该字段，必须原样可读，否则门禁会把历史数据全部拒之门外。"""
    assert "minReaderVersion" not in payload
    model = {"defect-batch": validate_defect_batch,
             "code-knowledge": validate_code_knowledge,
             "analysis-report": validate_analysis_report}[name]
    artifact = model(payload)
    assert artifact.minReaderVersion is None
    assert "minReaderVersion" not in artifact.model_dump()


@pytest.mark.parametrize(("name", "payload"), ARTIFACTS)
def test_artifact_with_current_requirement_passes(name, payload):
    model = {"defect-batch": validate_defect_batch,
             "code-knowledge": validate_code_knowledge,
             "analysis-report": validate_analysis_report}[name]
    artifact = model({**payload, "minReaderVersion": READER_VERSION})
    assert artifact.minReaderVersion == READER_VERSION


@pytest.mark.parametrize(("name", "payload"), ARTIFACTS)
def test_artifact_requiring_newer_reader_is_rejected(name, payload):
    """三个入口都必须抛门禁错误，而不是各自的格式错误。"""
    model = {"defect-batch": validate_defect_batch,
             "code-knowledge": validate_code_knowledge,
             "analysis-report": validate_analysis_report}[name]
    with pytest.raises(IncompatibleArtifactError, match="requires reader"):
        model({**payload, "minReaderVersion": "9.9"})


@pytest.mark.parametrize(("name", "payload"), ARTIFACTS)
def test_safe_validate_raises_instead_of_reporting_invalid(name, payload):
    """门禁错误不能被 safe_validate_* 降级成 (False, 原因)。

    降级会让调用方按「产物损坏」处理并重建/续写，正是要防的旧写入器行为。
    """
    safe = {"defect-batch": safe_validate_defect_batch,
            "code-knowledge": safe_validate_code_knowledge,
            "analysis-report": safe_validate_analysis_report}[name]
    with pytest.raises(IncompatibleArtifactError):
        safe({**payload, "minReaderVersion": "9.9"})


def test_safe_validate_still_reports_malformed_payload():
    """门禁不能顺手把格式错误也改成抛异常。"""
    ok, reason = safe_validate_defect_batch({**BATCH, "schemaVersion": "0.1.0"})
    assert ok is False
    assert "schemaVersion" in reason


def test_load_defect_batch_gates_path_dict_and_model(tmp_path: Path):
    payload = {**BATCH, "minReaderVersion": "9.9"}
    path = tmp_path / "defect-batch.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(IncompatibleArtifactError):
        load_defect_batch(path)
    with pytest.raises(IncompatibleArtifactError):
        load_defect_batch(payload)
    with pytest.raises(IncompatibleArtifactError):
        load_defect_batch(DefectBatch.model_validate(payload))


def test_requirement_survives_json_round_trip():
    """声明必须在 JSON 往返后仍然存在；否则落盘再读回时门禁会失效。"""
    artifact = DefectBatch.model_validate({**BATCH, "minReaderVersion": "9.9"})
    assert DefectBatch.model_validate_json(artifact.model_dump_json()) == artifact
    with pytest.raises(IncompatibleArtifactError):
        load_defect_batch(json.loads(artifact.model_dump_json()))


def test_adaptive_fields_stamp_min_reader_version():
    """写了新版字段就声明最低读取版本；旧产物不动，摘要不变。"""
    from bugfix_contracts.routing import READER_VERSION, stamp_reader_version

    plain = {"ticketReport": {"defectId": "D1", "outcome": "plan_only"}}
    assert stamp_reader_version(dict(plain)) == plain, "旧产物不许被改写"

    adaptive = {"ticketReport": {"defectId": "D1", "verificationCoverage": {"minLevel": "V0"}}}
    stamped = stamp_reader_version(dict(adaptive))
    assert stamped["minReaderVersion"] == READER_VERSION

    # 顶层 ticket 形态（TicketReport 直接当 payload）同样生效。
    direct = {"defectId": "D1", "routeDecision": {"level": "L1"}}
    assert stamp_reader_version(dict(direct))["minReaderVersion"] == READER_VERSION


def test_stamp_reader_version_scans_nested_tickets_and_matches():
    """R15：正式汇总/知识产物的嵌套票也必须抬最低读取版本。"""
    from bugfix_contracts.routing import READER_VERSION, stamp_reader_version

    report = {
        "schemaVersion": "0.4.0",
        "tickets": [
            {"defectId": "D1", "outcome": "plan_only"},
            {"defectId": "D2", "outcome": "plan_only", "routeDecision": {"level": "L1"}},
        ],
    }
    assert stamp_reader_version(dict(report))["minReaderVersion"] == READER_VERSION

    knowledge = {
        "schemaVersion": "0.4.0",
        "defectCodeMatches": [
            {"defectId": "D1", "routeDecision": {"level": "L2"}},
        ],
    }
    assert stamp_reader_version(dict(knowledge))["minReaderVersion"] == READER_VERSION

    legacy = {"schemaVersion": "0.4.0", "tickets": [{"defectId": "D1", "outcome": "plan_only"}]}
    assert "minReaderVersion" not in stamp_reader_version(dict(legacy))
