"""Select one verifiable, verbatim anchor across analysis, editing and review."""

from bugfix_contracts.defect_batch import BatchTicket


def acceptance_target(ticket: BatchTicket) -> str:
    """An imported test step may describe setup only. Anchor review to the reported fault."""
    quality = ticket.inputQuality
    imported = ticket.sourceDocument is not None and quality.expectedOrigin != "absent"
    unconfirmed = quality.expectedRelevance == "conflicting" or (
        imported and quality.expectedRelevance == "uncertain"
    )
    if unconfirmed:
        # Feedback appended by the platform is separate context, never part of a quote.
        defect = (ticket.observed or "").split("\nUser feedback:", 1)[0].strip()
        return defect or ticket.title.strip()
    return next((part.strip() for part in (ticket.expected, ticket.observed, ticket.title)
                 if part and part.strip()), "")
