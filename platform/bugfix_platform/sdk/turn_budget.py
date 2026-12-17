"""One turn budget shared by every SDK call for a ticket attempt."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

# 24 initial + 3 salvage + two possible CLI terminal turns. Keep the overall ceiling at 36.
MAX_TICKET_TURNS = 29
EXTENSION_TURNS = 36 - MAX_TICKET_TURNS


@dataclass
class TicketTurnBudget:
    configured_limit: int | None = None
    used: int = field(init=False, default=0)
    format_attempts: int = field(init=False, default=0)
    cost_exhausted: bool = field(init=False, default=False)
    analysis_deadline: float | None = field(init=False, default=None)
    extended: bool = field(init=False, default=False)
    phase_seconds: dict[str, float] = field(init=False, default_factory=dict)

    @contextmanager
    def measure(self, phase: str) -> Iterator[None]:
        started = time.monotonic()
        try:
            yield
        finally:
            elapsed = time.monotonic() - started
            self.phase_seconds[phase] = round(self.phase_seconds.get(phase, 0.0) + elapsed, 3)

    def can_extend(self, now: float) -> bool:
        return (
            self.configured_limit is None and not self.extended and not self.cost_exhausted
            and self.analysis_deadline is not None and now < self.analysis_deadline
        )

    @property
    def remaining(self) -> int:
        extra = EXTENSION_TURNS if self.extended else 0
        return (self.configured_limit or MAX_TICKET_TURNS + extra) - self.used

    @property
    def can_start(self) -> bool:
        return not self.cost_exhausted and self.remaining >= 2

    def offer(self, requested: int) -> int:
        # Claude CLI can count the terminal turn on top of max_turns after a tool call.
        return min(requested, max(0, self.remaining - 1))

    def charge(self, offered: int, reported: object) -> None:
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
        self.used += min(self.remaining, turns)
