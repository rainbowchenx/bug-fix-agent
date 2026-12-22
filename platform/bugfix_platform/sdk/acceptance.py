"""Select one verifiable, verbatim anchor across analysis, editing and review."""

from bugfix_contracts.analysis_report import TicketSlice
from bugfix_contracts.defect_batch import BatchTicket, InputQuality


def required_targets(behavior: dict) -> dict[str, str]:
    """Assign IDs once per analysis revision, separately from the verbatim ticket anchor."""
    items = behavior.get("requiredOutcomes")
    if not isinstance(items, list):
        return {}
    unique = dict.fromkeys(item.strip() for item in items if isinstance(item, str) and item.strip())
    return {f"T{i}": text for i, text in enumerate(unique, 1)}


def target_verdict(targets: dict[str, str], report: dict) -> tuple[str, str]:
    """A reviewer may strengthen a veto but cannot remove, rename or downgrade a target."""
    overall = report.get("targetCoverage", "")
    results = report.get("targetResults")
    if overall == "missing_info":
        return overall, ""
    if not targets and not results:
        return overall, ""
    # Missing business facts take priority even if another item is malformed.
    for item in results if isinstance(results, list) else ():
        if isinstance(item, dict) and item.get("status") == "missing_info":
            return "missing_info", f"{item.get('id', '')} {item.get('evidence') or '缺少决定修复范围的业务信息'}"
    by_id = {}
    for item in results if isinstance(results, list) else ():
        if not isinstance(item, dict):
            return "partial", "验收目标回执格式错误"
        key = item.get("id")
        if (not isinstance(key, str) or (targets and key not in targets) or key in by_id
                or not isinstance(item.get("evidence"), str) or not item["evidence"].strip()
                or item.get("status") not in ("covered", "partial", "missing_info")):
            return "partial", "验收目标回执包含无效或重复的目标、状态或证据"
        by_id[key] = item
    gaps = [f"{key} {targets.get(key, '')} {item['evidence']}" for key, item in by_id.items()
            if item["status"] == "partial"]
    if gaps:
        return "partial", "；".join(gaps)
    if missing := targets.keys() - by_id.keys():
        return "partial", "缺少验收目标回执 " + ", ".join(sorted(missing))
    return ("covered" if overall == "covered" else "partial"), ""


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
