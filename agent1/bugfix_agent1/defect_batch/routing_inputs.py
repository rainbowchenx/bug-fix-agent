"""Extract routing inputs during existing ticket assembly."""

from hashlib import sha256
import re

from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.routing import AcceptanceCriterion, SearchHint


_NUMBERED_ITEM = re.compile(r"^\s*\d+[.)、]\s*(.+)$")


def populate_routing_inputs(ticket: BatchTicket) -> BatchTicket:
    expected = (ticket.expected or "").strip()
    criteria = []
    reasons = []
    if expected:
        entries = [_NUMBERED_ITEM.fullmatch(line) for line in expected.splitlines() if line.strip()]
        outcomes = [entry[1].strip() for entry in entries if entry] if all(entries) else [expected]
        if len(outcomes) == 1 and re.search(r"\n|且|并且", expected):
            reasons.append("compound_expected")
        certainty = "inferred"
        if ticket.inputQuality.expectedRelevance == "conflicting":
            certainty = "conflicting"
        elif ticket.expectQuality == "explicit":
            certainty = "explicit"
        for outcome in dict.fromkeys(outcomes):
            digest = sha256(f"{ticket.defectId}\0{outcome}".encode()).hexdigest()
            criteria.append(AcceptanceCriterion(
                criterionId=digest, expected=outcome, source="expected", certainty=certainty,
            ))
    else:
        reasons.append("missing_expected")

    hints = []
    for source in ("testModule", "title", "steps", "observed", "expected"):
        text = (getattr(ticket, source) or "").strip()
        if text:
            hints.append(SearchHint(
                text=text[:240], source=source,
                inferred=source == "expected" and ticket.expectQuality != "explicit",
            ))
    return ticket.model_copy(update={
        "acceptanceCriteria": criteria,
        "searchHints": hints,
        "hintReasons": reasons,
    })
