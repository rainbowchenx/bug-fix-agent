import shutil
from pathlib import Path

import pytest

from bugfix_agent1.defect_batch.run import run_defect_batch_prepare
from bugfix_platform.workflow import run_three_agent_workflow
from tests.helpers import ensure_git_repo


@pytest.mark.parametrize(("fixture", "profile"), [
    ("device-web", "device_web"),
    ("micro-frontend-in-repo", "micro_frontend"),
    ("electron", "electron_node"),
])
def test_ticket_inputs_reach_report_via_workflow(tmp_path, fixture, profile):
    work = tmp_path / "repo"
    source = Path(__file__).resolve().parents[1] / "fixtures" / "repos" / fixture
    shutil.copytree(source, work)
    ensure_git_repo(work)
    batch = run_defect_batch_prepare(product_line="test", posture="alpha", source=[{
        "defectId": "D1", "title": "保存后页面状态错误",
        "description": "操作步骤：在设置页面点击保存\n实际结果：状态不更新\n预期结果：显示已保存状态",
    }])
    result = run_three_agent_workflow(
        defect_batch=batch, work_dir=work, artifact_dir=tmp_path / "out",
        cartography_profile=profile, cartography_mode="heuristic",
        analyze_mode="heuristic", apply_fix=False,
    )
    assert result.ok, result.error
    assert result.artifacts.code_knowledge.cartographyProfile == profile
    ticket = result.artifacts.analysis_report.tickets[0].ticket
    assert ticket.sourceDocument == batch.tickets[0].sourceDocument
    assert ticket.inputQuality == batch.tickets[0].inputQuality
    assert ticket.expected == batch.tickets[0].expected
