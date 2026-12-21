"""Select one verifiable, verbatim anchor across analysis, editing and review."""

from bugfix_contracts.analysis_report import TicketSlice
from bugfix_contracts.defect_batch import BatchTicket, InputQuality


def acceptance_target(ticket: BatchTicket | TicketSlice) -> str:
    """An imported test step may describe setup only. Anchor review to the reported fault."""
    quality = ticket.inputQuality or InputQuality()
    imported = ticket.sourceDocument is not None and quality.expectedOrigin != "absent"
    unconfirmed = quality.expectedRelevance == "conflicting" or (
        imported and quality.expectedRelevance == "uncertain"
    )
    if unconfirmed:
        # Feedback appended by the platform is separate context, never part of a quote.
        defect = (ticket.observed or "").split("\nUser feedback:", 1)[0].strip()
        return defect or (ticket.title or "").strip()
    return next((part.strip() for part in (ticket.expected, ticket.observed, ticket.title)
                 if part and part.strip()), "")


def acceptance_guidance(ticket: BatchTicket) -> str:
    """Keep the quoted source distinct from the behavior the patch must restore."""
    imported = (
        " Check whether the imported expectation describes setup or a different step, "
        "even when marked consistent." if ticket.sourceDocument is not None else ""
    )
    return (
        "The acceptance target is the source for targetQuote. Resolve the intended behavior "
        "at the failing action using the title, symptom, project rules and code. "
        "Identify the core user-visible outcome(s). Check whether the reported action "
        "actually reaches the suspected branch. Fixing an adjacent issue or an intermediate "
        "symptom alone leaves the target incomplete."
        f"{imported} Preserve explicit user-confirmed requirements. Feedback adding facts alone "
        "does not replace them."
    )
