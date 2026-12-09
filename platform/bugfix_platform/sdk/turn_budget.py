"""One turn budget shared by every SDK call for a ticket attempt.

五个口径分开记，别混：

* **请求上限**（caller 想要多少轮，``requested``）
* **整票上限**（一次逻辑尝试的总预算，``configured_limit`` + ``source``）
* **原始 SDK turns**（``reported``，``num_turns`` 是 API 往返数，含 schema 校验重试）
* **实际扣量**（``charged``，只认 ``offer`` 说明的溢出，别的一律截断）
* **超额**（``overrun`` / ``overrunTurns``：``reported`` 超出 ``offered + CLI_OVERCOUNT``
  的部分）。成本对照用 ``totalReported``，**不要**把 ``used``/``totalCharged`` 当实际消耗。

局部核查（L1）另有更短的单独上限 ``PROBE_MAX_TURNS``，但仍受整票余额约束。

主调用若需保证一次只输出收尾：预留启动收尾的 2 个单位 + 本次可能多扣的 1 个
单位。余额 B≥4 时主调用上限取 min(Q, B−3)。见设计 §1.2 与验收 T01/T02。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Literal

MAX_TICKET_TURNS = 24
PROBE_MAX_TURNS = 6
LIMIT_ENV = "BUGFIX_AGENT3_MAX_TURNS"

# 收尾至少余 2 才能启动；主调用最坏多扣 1 个终止轮 → 预留 3。
CLOSING_START_COST = 2
CLI_OVERCOUNT = 1
MAIN_RESERVE_FOR_CLOSING = CLOSING_START_COST + CLI_OVERCOUNT

BudgetAction = Literal["none", "closing_only", "main", "closing"]


def resolve_ticket_limit(
    cli: int | None = None, environ: dict[str, str] | None = None
) -> tuple[int | None, str]:
    """整票轮次上限及来源：``cli`` > ``env`` > ``default``。

    ``None`` 表示不设显式上限，按 ``MAX_TICKET_TURNS`` 用。来源要写进产物，
    否则事后无法解释为什么是 24 而不是 14。
    """
    if cli is not None:
        return int(cli), "cli"
    raw = ((environ or os.environ).get(LIMIT_ENV) or "").strip()
    if raw.isdigit() and int(raw) >= 2:
        return int(raw), "env"
    return None, "default"


@dataclass(frozen=True)
class BudgetGrant:
    """一次发放：实际可写进 ``max_turns`` 的值，以及策略动作。"""

    offered: int
    action: BudgetAction
    requested: int
    remaining_before: int
    reserve_closing: bool = False

    @property
    def can_send(self) -> bool:
        return self.offered > 0 and self.action != "none"


@dataclass
class TicketTurnBudget:
    configured_limit: int | None = None
    source: str = "default"
    used: int = field(init=False, default=0)
    history: list[dict] = field(default_factory=list)
    resumed: bool = False
    # 单次主调用请求帽（如 BUGFIX_ANALYZE_MAX_TURNS），与整票 ticketLimit 分列。
    request_cap: int | None = None
    request_cap_source: str | None = None
    _pending: tuple[int, int, str] | None = field(init=False, default=None, repr=False)

    @property
    def remaining(self) -> int:
        return (self.configured_limit or MAX_TICKET_TURNS) - self.used

    @property
    def can_start(self) -> bool:
        return self.remaining >= CLOSING_START_COST

    def plan_main(self, requested: int, *, reserve_closing: bool = True) -> BudgetGrant:
        """按设计表分配主调用（或余额不足时的单次短输出）。

        * B∈{0,1} → 不发
        * B∈{2,3} 且要预留收尾 → 只发一次短输出（无第二次机会）
        * B≥4 且要预留 → min(Q, B−3)
        * 不预留 → min(Q, B−1)（仅 CLI 终止轮）
        """
        balance = self.remaining
        want = max(0, int(requested))
        if balance < CLOSING_START_COST or want <= 0:
            return BudgetGrant(0, "none", want, balance, reserve_closing)
        if reserve_closing and balance < MAIN_RESERVE_FOR_CLOSING + 1:
            # 2 或 3：只能安排一次，上限 B−1（最坏扣光）。
            offered = min(want, balance - CLI_OVERCOUNT)
            return BudgetGrant(max(0, offered), "closing_only", want, balance, True)
        if reserve_closing:
            offered = min(want, max(0, balance - MAIN_RESERVE_FOR_CLOSING))
            return BudgetGrant(offered, "main", want, balance, True)
        offered = min(want, max(0, balance - CLI_OVERCOUNT))
        return BudgetGrant(offered, "main", want, balance, False)

    def plan_closing(self, requested: int = CLOSING_START_COST) -> BudgetGrant:
        """只输出收尾：上限 min(requested, B−1)，调用前 B≥2。"""
        balance = self.remaining
        want = max(0, int(requested))
        if balance < CLOSING_START_COST or want <= 0:
            return BudgetGrant(0, "none", want, balance, False)
        offered = min(want, balance - CLI_OVERCOUNT)
        return BudgetGrant(max(0, offered), "closing", want, balance, False)

    def offer(self, requested: int, *, stage: str = "analysis") -> int:
        """低层发放：只预留 CLI 终止轮（B−1）。新路径优先 ``plan_main`` / ``plan_closing``。"""
        offered = min(int(requested), max(0, self.remaining - CLI_OVERCOUNT))
        self._pending = (int(requested), int(offered), stage)
        return offered

    def offer_grant(self, grant: BudgetGrant, *, stage: str | None = None) -> int:
        """把 ``plan_*`` 结果登记为待扣量并返回 offered。"""
        label = stage or (
            "closing" if grant.action in {"closing", "closing_only"} else "analysis"
        )
        self._pending = (int(grant.requested), int(grant.offered), label)
        return grant.offered

    def probe_offer(self, requested: int = PROBE_MAX_TURNS) -> int:
        """L1 局部核查的短请求：先按 6 轮，再受整票余额与收尾预留约束。"""
        grant = self.plan_main(min(int(requested), PROBE_MAX_TURNS), reserve_closing=True)
        return self.offer_grant(grant, stage="probe")

    def restore(self, used: int) -> None:
        """重启后恢复同一逻辑尝试的余额；只允许恢复一次。"""
        if self.resumed:
            raise ValueError("ticket turn budget already restored")
        self.used = max(0, int(used))
        self.resumed = True

    def describe(self) -> dict:
        """产物里记的实际值：票面上限、实际发放、已用、剩余、每次调用明细。

        ``ticketLimit`` / ``limitSource`` 是整票上限口径（cli/env/default），
        **不是**某次 SDK 调用的发放量。压低 ``BUGFIX_ANALYZE_MAX_TURNS`` 时看
        ``requestCap`` 与 ``totalOffered``，别把 ticketLimit 当成实际发放。

        ``used`` / ``totalCharged`` 是调度扣量；成本对照用 ``totalReported``。
        ``overrun`` 为真时说明 SDK ``num_turns`` 超过发放帽，账本刻意低估了消耗。
        """
        total_offered = sum(int(call.get("offered") or 0) for call in self.history)
        total_reported = sum(
            int(call["reported"])
            for call in self.history
            if type(call.get("reported")) is int
        )
        reported_unknown = sum(1 for call in self.history if call.get("reported") is None)
        overrun_turns = sum(int(call.get("overrunTurns") or 0) for call in self.history)
        out = {
            "ticketLimit": self.configured_limit or MAX_TICKET_TURNS,
            "limitSource": self.source,
            "totalOffered": total_offered,
            "totalReported": total_reported,
            "totalCharged": self.used,
            "used": self.used,
            "remaining": max(0, self.remaining),
            "resumed": self.resumed,
            "overrun": overrun_turns > 0,
            "overrunTurns": overrun_turns,
            "reportedUnknownCalls": reported_unknown,
            "calls": list(self.history),
        }
        if self.request_cap is not None:
            out["requestCap"] = int(self.request_cap)
            out["requestCapSource"] = self.request_cap_source or "unknown"
        return out

    def stamp_request_cap(self, cap: int, *, source: str) -> None:
        """记录本阶段实际请求帽；不改整票 ``configured_limit``。"""
        self.request_cap = max(0, int(cap))
        self.request_cap_source = source

    def charge(self, offered: int, reported: object, *, stage: str | None = None) -> None:
        soft_cap = offered + CLI_OVERCOUNT
        if type(reported) is int and reported >= 0:
            # ``num_turns`` 数的是 API 往返次数，和 ``--max-turns`` 不是同一把尺子：
            # 实测 ``--max-turns 18`` 的单轮返回 ``num_turns=31`` 且 ``subtype=success``
            # —— ``--json-schema`` 的校验重试也算在里面。按 reported 直接扣会把留给
            # salvage 的余额一次打光，补救轮还没发就撞 ``can_start == False``。
            # 只接受 ``offer()`` 已说明的「CLI 多算一个终止轮」这点溢出，其余截断。
            turns = min(reported, soft_cap)
            overrun_turns = max(0, reported - soft_cap)
        else:
            # An interrupted transport may have used any of the turns it was offered.
            turns = soft_cap
            overrun_turns = 0
        charged = min(self.remaining, turns)
        self.used += charged
        requested, pending_offered, pending_stage = self._pending or (offered, offered, "analysis")
        self.history.append({
            "stage": stage or pending_stage,
            "requested": requested,
            "offered": pending_offered,
            "reported": reported if type(reported) is int else None,
            "charged": charged,
            "overrun": overrun_turns > 0,
            "overrunTurns": overrun_turns,
            "remaining": max(0, self.remaining),
        })
        self._pending = None
