"""One turn budget shared by every SDK call for a ticket attempt.

四个口径分开记，别混：

* **请求上限**（caller 想要多少轮，``requested``）
* **整票上限**（一次逻辑尝试的总预算，``configured_limit`` + ``source``）
* **原始 SDK turns**（``reported``，``num_turns`` 是 API 往返数，含 schema 校验重试）
* **实际扣量**（``charged``，只认 ``offer`` 说明的溢出，别的一律截断）

局部核查（L1）另有更短的单独上限 ``PROBE_MAX_TURNS``，但仍受整票余额约束。
"""

import os
from dataclasses import dataclass, field

MAX_TICKET_TURNS = 24
PROBE_MAX_TURNS = 6
LIMIT_ENV = "BUGFIX_AGENT3_MAX_TURNS"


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


@dataclass
class TicketTurnBudget:
    configured_limit: int | None = None
    source: str = "default"
    used: int = field(init=False, default=0)
    history: list[dict] = field(default_factory=list)
    resumed: bool = False
    _pending: tuple[int, int, str] | None = field(init=False, default=None, repr=False)

    @property
    def remaining(self) -> int:
        return (self.configured_limit or MAX_TICKET_TURNS) - self.used

    @property
    def can_start(self) -> bool:
        return self.remaining >= 2

    def offer(self, requested: int, *, stage: str = "analysis") -> int:
        # Claude CLI can count the terminal turn on top of max_turns after a tool call.
        offered = min(requested, max(0, self.remaining - 1))
        self._pending = (int(requested), int(offered), stage)
        return offered

    def probe_offer(self, requested: int = PROBE_MAX_TURNS) -> int:
        """L1 局部核查的短请求：先按 6 轮，再受整票余额与预留约束。"""
        return self.offer(min(int(requested), PROBE_MAX_TURNS), stage="probe")

    def restore(self, used: int) -> None:
        """重启后恢复同一逻辑尝试的余额；只允许恢复一次。"""
        if self.resumed:
            raise ValueError("ticket turn budget already restored")
        self.used = max(0, int(used))
        self.resumed = True

    def describe(self) -> dict:
        """产物里记的实际值：上限、来源、已用、剩余、每次调用明细。"""
        return {
            "ticketLimit": self.configured_limit or MAX_TICKET_TURNS,
            "limitSource": self.source,
            "used": self.used,
            "remaining": max(0, self.remaining),
            "resumed": self.resumed,
            "calls": list(self.history),
        }

    def charge(self, offered: int, reported: object, *, stage: str | None = None) -> None:
        if type(reported) is int and reported >= 0:
            # ``num_turns`` 数的是 API 往返次数，和 ``--max-turns`` 不是同一把尺子：
            # 实测 ``--max-turns 18`` 的单轮返回 ``num_turns=31`` 且 ``subtype=success``
            # —— ``--json-schema`` 的校验重试也算在里面。按 reported 直接扣会把留给
            # salvage 的余额一次打光，补救轮还没发就撞 ``can_start == False``。
            # 只接受 ``offer()`` 已说明的「CLI 多算一个终止轮」这点溢出，其余截断。
            turns = min(reported, offered + 1)
        else:
            # An interrupted transport may have used any of the turns it was offered.
            turns = offered + 1
        charged = min(self.remaining, turns)
        self.used += charged
        requested, pending_offered, pending_stage = self._pending or (offered, offered, "analysis")
        self.history.append({
            "stage": stage or pending_stage,
            "requested": requested,
            "offered": pending_offered,
            "reported": reported if type(reported) is int else None,
            "charged": charged,
            "remaining": max(0, self.remaining),
        })
        self._pending = None
