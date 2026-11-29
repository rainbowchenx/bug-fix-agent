"""One turn budget shared by every SDK call for a ticket attempt."""

from dataclasses import dataclass

MAX_TICKET_TURNS = 24


@dataclass
class TicketTurnBudget:
    remaining: int = MAX_TICKET_TURNS

    @property
    def can_start(self) -> bool:
        return self.remaining >= 2

    def offer(self, requested: int) -> int:
        # Claude CLI can count the terminal turn on top of max_turns after a tool call.
        return min(requested, max(0, self.remaining - 1))

    def charge(self, offered: int, reported: object) -> None:
        # An interrupted transport may have used any of the turns it was offered.
        turns = reported if type(reported) is int and reported >= 0 else offered + 1
        self.remaining = max(0, self.remaining - turns)

    @property
    def used(self) -> int:
        return MAX_TICKET_TURNS - self.remaining
