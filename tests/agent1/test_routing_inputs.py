import pytest

from bugfix_agent1.defect_batch.routing_inputs import populate_routing_inputs
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.routing import RouteDecision


@pytest.mark.parametrize("title,module,steps", [
    ("设备保存失败", "设备设置", "IPC-A 型号，移动端保存"),
    ("子应用详情打不开", "设备中心", "打开 /inventory/details"),
    ("校正程序报错 E203", "桌面应用", "调用 calibration:start"),
])
def test_ticket_hints_preserve_business_context(title, module, steps):
    ticket = BatchTicket(
        defectId="1", title=title, testModule=module, steps=steps,
        pool="strict", expectQuality="explicit", expected="1. 保存成功\n2. 刷新仍保留",
    )
    assert "searchHints" not in ticket.model_dump()
    enriched = populate_routing_inputs(ticket)
    assert steps in [hint.text for hint in enriched.searchHints]
    assert [item.expected for item in enriched.acceptanceCriteria] == ["保存成功", "刷新仍保留"]
    assert populate_routing_inputs(ticket) == enriched
    assert BatchTicket.model_validate_json(enriched.model_dump_json()) == enriched


def test_missing_expected_does_not_create_acceptance_criterion():
    ticket = BatchTicket(defectId="1", title="页面异常", pool="needs_info", expectQuality="absent")
    enriched = populate_routing_inputs(ticket)
    assert enriched.acceptanceCriteria == []
    assert enriched.hintReasons == ["missing_expected"]


def test_route_decision_rejects_negative_budget():
    with pytest.raises(ValueError, match="remainingAnalysisTurns"):
        RouteDecision(
            defectId="1", policyVersion="1", baselineFingerprint="source",
            level="L1", nextAction="analyze", readiness="ready",
            reasonCodes=["local"], remainingAnalysisTurns=-1,
        )
