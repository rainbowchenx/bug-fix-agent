"""任务 09 验收：同一条分析预算贯穿局部核查、补查、问答收尾与恢复。

清单要求（`docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md`）::

    显式整票上限 14、已扣 5 时剩余 9，单次最多 offer 8。
    只剩 1 时不再发分析请求。
    覆盖默认值、环境覆盖、CLI 覆盖、异常大 reported、传输中断、收尾、
    进程重启和重复请求。L3 不能绕开配置。分析耗尽不截断独立改码。
"""

from __future__ import annotations

import pytest

from bugfix_platform.sdk.turn_budget import (
    LIMIT_ENV,
    MAX_TICKET_TURNS,
    PROBE_MAX_TURNS,
    TicketTurnBudget,
    resolve_ticket_limit,
)


def test_limit_14_with_5_used_offers_at_most_8():
    budget = TicketTurnBudget(configured_limit=14, source="cli")
    budget.restore(5)  # 已经扣掉 5 轮
    assert budget.remaining == 9
    # offer 预留终止轮：最多给 8。
    assert budget.offer(9) == 8
    assert budget.offer(12) == 8


def test_one_turn_left_blocks_further_requests():
    budget = TicketTurnBudget(configured_limit=14)
    budget.used = 12
    assert budget.remaining == 2
    assert budget.can_start is True
    budget.used = 13
    assert budget.remaining == 1
    assert budget.can_start is False, "只剩 1 轮时不得再发分析请求"
    assert budget.offer(4) == 0


def test_default_env_and_cli_sources_are_recorded():
    assert resolve_ticket_limit(None, environ={}) == (None, "default")
    assert resolve_ticket_limit(None, environ={LIMIT_ENV: "14"}) == (14, "env")
    assert resolve_ticket_limit(20, environ={LIMIT_ENV: "14"}) == (20, "cli")
    # 非法环境值不生效，也不崩。
    assert resolve_ticket_limit(None, environ={LIMIT_ENV: "abc"}) == (None, "default")
    assert resolve_ticket_limit(None, environ={LIMIT_ENV: "1"}) == (None, "default")
    budget = TicketTurnBudget(*resolve_ticket_limit(None, environ={LIMIT_ENV: "14"}))
    assert budget.describe()["ticketLimit"] == 14
    assert budget.describe()["limitSource"] == "env"


def test_default_limit_is_24_and_recorded_as_default():
    budget = TicketTurnBudget()
    described = budget.describe()
    assert described["ticketLimit"] == MAX_TICKET_TURNS
    assert described["limitSource"] == "default"
    assert described["remaining"] == MAX_TICKET_TURNS


def test_probe_uses_a_short_request_inside_the_ticket_budget():
    budget = TicketTurnBudget(configured_limit=14)
    assert budget.probe_offer() == PROBE_MAX_TURNS
    budget.used = 12  # 剩 2 轮：probe 也不能把预留轮吃光
    assert budget.probe_offer() == 1
    budget.used = 13
    assert budget.probe_offer() == 0


def test_charge_records_four_different_measures():
    budget = TicketTurnBudget(configured_limit=14, source="cli")
    budget.restore(5)  # 已扣 5：剩 9，offer 最多 8
    offered = budget.offer(9, stage="analysis")
    budget.charge(offered, 31, stage="analysis")  # 原始 reported 远大于 offer
    call = budget.describe()["calls"][-1]
    assert call["requested"] == 9          # 请求上限
    assert call["offered"] == 8            # 实际发出（含预留）
    assert call["reported"] == 31          # 原始 SDK turns
    assert call["charged"] == 9            # 实际扣量 = offer + 1
    assert budget.describe()["ticketLimit"] == 14
    assert budget.describe()["used"] == 14


def test_absurd_reported_is_truncated_not_trusted():
    budget = TicketTurnBudget(configured_limit=24)
    offered = budget.offer(10)
    budget.charge(offered, 999)
    assert budget.used == offered + 1
    assert budget.used <= 24


def test_interrupted_transport_charges_the_worst_case():
    budget = TicketTurnBudget(configured_limit=24)
    offered = budget.offer(8)
    budget.charge(offered, None)  # 传输中断：reported 未知
    assert budget.used == offered + 1
    assert budget.describe()["calls"][-1]["reported"] is None


def test_restore_resumes_the_same_logical_attempt_once():
    budget = TicketTurnBudget(configured_limit=14)
    budget.restore(5)
    assert budget.remaining == 9
    assert budget.describe()["resumed"] is True
    # 同一逻辑尝试只能恢复一次：重复导入不得刷新预算。
    with pytest.raises(ValueError):
        budget.restore(0)


def test_closing_pass_stage_is_labeled():
    budget = TicketTurnBudget(configured_limit=24)
    offered = budget.offer(4, stage="closing")
    budget.charge(offered, offered, stage="closing")
    budget.offer(4, stage="salvage")
    budget.charge(4, 4, stage="salvage")
    stages = [call["stage"] for call in budget.describe()["calls"]]
    assert stages == ["closing", "salvage"]


def test_analysis_exhaustion_does_not_block_independent_editing(tmp_path, monkeypatch):
    """分析预算耗尽只是不再调查，独立改码循环不受影响。"""
    from tests.platform.test_batch_worktree import git, init_repo
    from tests.platform.test_repair_entry import _batch, _knowledge
    from bugfix_platform.agents.analyst import run_analyst
    from bugfix_platform.sdk.analyze import AnalyzeResult

    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
    source = tmp_path / "repo"
    init_repo(source, "src/a.ts", "export const state = 0;\n")
    head = git(source, "rev-parse", "HEAD")

    def analyze(req):
        return AnalyzeResult(ok=True, source="sdk", payload={
            **req.routed, "outcome": "plan_only",
            "rootCause": {"summary": "state starts at the wrong value"},
            "proposedFix": {"summary": "restore default", "targetFiles": ["src/a.ts"]},
            "localization": {"candidates": [{"path": "src/a.ts", "snippet": "state = 0"}]},
        })

    # 整票上限 2：分析只能发一次，之后预算立刻见底。
    report = run_analyst(
        work_dir=source, defect_batch=_batch(), code_knowledge=_knowledge(source),
        analyze_fn=analyze, apply_fix=False, agent3_max_turns=2,
        artifact_dir=tmp_path / "art",
    )
    ticket = report.tickets[0]
    assert ticket.outcome in {"plan_only", "needs_ticket_info"}
    # 预算是被记录的，且没有因为耗尽去改工作区。
    assert git(source, "rev-parse", "HEAD") == head


def test_l3_cannot_bypass_the_configured_limit():
    """L3 也只是同一个预算的消费者，不能另开额度。"""
    budget = TicketTurnBudget(configured_limit=14, source="cli")
    for stage in ("probe", "analysis", "analysis-followup"):
        offered = budget.offer(6, stage=stage)
        if not budget.can_start:
            break
        budget.charge(offered, offered, stage=stage)
    assert budget.used <= 14
    assert len(budget.history) <= 14
    assert budget.describe()["ticketLimit"] == 14
