"""Select the ticket-specific Agent-2 evidence shown to Agent-3."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from bugfix_platform.component_libraries import LibraryEvidence
    from bugfix_platform.sdk.analyze_tools import AnalysisTools

from pydantic import ValidationError

from bugfix_contracts.code_knowledge import InvestigationFact
from bugfix_platform.sdk.match_payload import reference_evidence_id, verify_code_reference

_LIMIT = 3
_VERIFIED = "reference_verified"
_INLINE_QUOTE_CHARS = 6000


def select_investigation(
    work_dir: str, investigation: dict[str, Any], routed: dict[str, Any], *, defect_id: str = "",
) -> dict[str, Any]:
    candidates = investigation.get("candidates") or (routed.get("localization") or {}).get("candidates") or []
    facts = [item for item in investigation.get("facts", []) if isinstance(item, dict) and item.get("claim")]
    root = Path(work_dir).resolve()
    verified: dict[str, dict[str, Any]] = {}
    verified_claims = set()
    for item in facts:
        reference = item.get("reference") or {}
        if item.get("validity") != _VERIFIED or not isinstance(reference, dict) or not reference.get("contentDigest"):
            continue
        try:
            fact = InvestigationFact.model_validate(item)
        except ValidationError:
            continue
        if fact.reference is None or len(fact.reference.contentDigest or "") != 64:
            continue
        # A batch worktree can advance in unrelated files after the preceding ticket.
        # The verified file digest still identifies the exact source being cited.
        checked = verify_code_reference(root, fact.reference.model_copy(update={"revision": None}), relocate=True)
        if checked is not None:
            evidence_id = reference_evidence_id(defect_id, checked)
            moved = checked.contentDigest != fact.reference.contentDigest
            claim = "Recheck current context. Prior hypothesis: " + fact.claim if moved else fact.claim
            verified_claims.add(fact.claim)
            if evidence_id in verified:
                prior = verified[evidence_id]
                if claim != prior["claim"] and claim not in prior.get("relatedClaims", []):
                    prior.setdefault("relatedClaims", []).append(claim)
                continue
            verified[evidence_id] = {
                "evidenceId": evidence_id, "claim": claim,
                "repoPath": checked.repoId, "path": checked.path, "snippet": checked.snippet,
                "startLine": checked.startLine, "endLine": checked.endLine,
                "contentDigest": checked.contentDigest, "revision": None if moved else fact.reference.revision,
                **({"relocated": True} if moved else {}),
            }

    matched_paths = {(ref["repoPath"], ref["path"]) for ref in verified.values()}
    def candidate_rank(item: dict[str, Any]) -> tuple[bool, bool, bool]:
        matching = (item.get("repoPath", "."), item.get("path")) in matched_paths
        return (not matching, item.get("source") in {None, "heuristic"}, not item.get("symbol"))

    ranked = sorted((item for item in candidates if isinstance(item, dict) and item.get("path")), key=candidate_rank)
    packet: dict[str, Any] = {
        key: investigation[key] for key in ("investigationStatus", "investigationDisposition", "confidence", "gap")
        if investigation.get(key)
    }
    if ranked:
        keys = ("repoPath", "path", "symbol", "source", "why")
        packet["candidates"] = [
            {key: str(item[key])[:400 if key == "why" else 1024] for key in keys if item.get(key)}
            for item in ranked[:_LIMIT]
        ]
    if verified:
        packet["verifiedReferences"] = list(verified.values())
    hypotheses = [item["claim"] for item in facts
                  if item["claim"] not in verified_claims and item.get("validity") != "rejected"]
    if hypotheses:
        packet["unverifiedClaims"] = [str(claim)[:400] for claim in hypotheses[:_LIMIT]]
    for key in ("ruledOut", "nextChecks", "openQuestions", "hypotheses"):
        if values := investigation.get(key):
            packet[key] = [str(value)[:400] for value in values[:_LIMIT]]
    if values := investigation.get("screenshotClues"):
        packet["screenshotClues"] = [str(value)[:400] for value in values[:6]]
    for key in ("searchedScopes", "observedScopes"):
        if values := investigation.get(key):
            packet[key] = list(dict.fromkeys(values))
    return packet


def prompt_investigation(packet: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Keep the complete citation index in the prompt and page larger quotations by ID."""
    refs = packet.get("verifiedReferences") or []
    if not refs:
        return packet, False
    remaining = _INLINE_QUOTE_CHARS
    compact = []
    inline: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    deferred = False
    for ref in refs:
        item = {key: value for key, value in ref.items()
                if key not in {"contentDigest", "revision", "snippet"} and value is not None}
        snippet = ref.get("snippet") or ""
        source = (ref.get("repoPath", "."), ref["path"], ref.get("contentDigest"))
        start = ref.get("startLine")
        if snippet and source[2] and isinstance(start, int):
            for prior in inline.get(source, []):
                offset = start - prior["startLine"]
                lines = snippet.splitlines()
                if offset >= 0 and prior["snippet"].splitlines()[offset:offset + len(lines)] == lines:
                    item["quotedIn"] = prior["evidenceId"]
                    break
        if "quotedIn" in item:
            compact.append(item)
            continue
        if len(snippet) <= remaining:
            if snippet and source[2] and isinstance(start, int):
                inline.setdefault(source, []).append(ref)
            item["snippet"] = snippet
            remaining -= len(snippet)
        else:
            item["quotationAvailableById"] = True
            deferred = True
        compact.append(item)
    result = {**packet, "verifiedReferences": compact}
    # Keep distinct symbols and reasons, including same-named files in other repos.
    described = {
        (ref.get("repoPath", "."), ref["path"], why)
        for ref in refs for why in (None, ref.get("claim"), *ref.get("relatedClaims", []))
    }
    if packet.get("candidates"):
        result["candidates"] = [
            item for item in packet["candidates"]
            if item.get("symbol") or (item.get("repoPath", "."), item["path"], item.get("why")) not in described
        ]
    return result, deferred


def evidence_server(
    name: str, references: dict[str, dict[str, Any]], tools: AnalysisTools, *, deferred: bool,
    library_evidence: LibraryEvidence | None = None,
) -> Any:
    from claude_agent_sdk import create_sdk_mcp_server, tool

    @tool("get", "Return an Agent2 verified quotation by its evidence ID.", {"evidence_id": str})
    async def get(args: dict[str, Any]) -> dict[str, Any]:
        evidence_id = args.get("evidence_id")
        reference = references.get(evidence_id) if isinstance(evidence_id, str) else None
        if reference is None:
            return {"content": [{"type": "text", "text": "Choose an evidence ID from this ticket."}], "is_error": True}
        return {"content": [{"type": "text", "text": json.dumps(reference, ensure_ascii=False)}]}

    @tool("ranges", "Read up to four source windows by verified ID or previously observed path and 1-based offset.", {
        "type": "object", "required": ["ranges"],
        "properties": {"ranges": {
            "type": "array", "minItems": 1, "maxItems": 4,
            "items": {
                "type": "object", "required": ["offset"],
                "oneOf": [{"required": ["evidence_id"]}, {"required": ["path"]}],
                "properties": {
                    "path": {"type": "string"},
                    "evidence_id": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 80},
                },
            },
        }},
    })
    async def ranges(args: dict[str, Any]) -> dict[str, Any]:
        items = tools.read_batch(references, args.get("ranges", []))
        return {"content": [{"type": "text", "text": json.dumps(items, ensure_ascii=False)}],
                "is_error": all("error" in item for item in items)}

    enabled = [get] if deferred else []
    enabled.append(ranges)
    if library_evidence and library_evidence.libraries:
        @tool("library", "Read a configured npm or UMD source excerpt by path and literal search text.",
              {"path": str, "find": str})
        async def library(args: dict[str, Any]) -> dict[str, Any]:
            result = library_evidence.read(args.get("path"), args.get("find", ""))
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "is_error": "error" in result}

        enabled.append(library)
    return create_sdk_mcp_server(name=name, tools=enabled)


def upstream_reference_ids(payload: dict[str, Any]) -> set[str]:
    """Collect the upstream IDs actually cited in the result."""
    root = payload.get("rootCause") or {}
    referenced = {
        ref
        for field, key in (("claims", "evidenceRefs"), ("questions", "newEvidenceRefs"))
        for item in root.get(field) or []
        if isinstance(item, dict)
        for ref in item.get(key) or []
        if isinstance(ref, str)
    }
    referenced.update(candidate["evidenceId"] for candidate in
                      (payload.get("localization") or {}).get("candidates") or []
                      if isinstance(candidate, dict) and isinstance(candidate.get("evidenceId"), str))
    return referenced


def bind_upstream_locations(
    payload: dict[str, Any], references: dict[str, dict[str, Any]],
) -> None:
    """Materialize stable citations without relying on model-copied source text."""
    if not references and not payload.get("localization"):
        return
    loc = dict(payload.get("localization") or {})
    candidates = []
    used = upstream_reference_ids({"rootCause": payload.get("rootCause")})
    present: set[str] = set()
    for raw in loc.get("candidates") or []:
        if not isinstance(raw, dict):
            candidates.append(raw)
            continue
        candidate = dict(raw)
        evidence_id = candidate.pop("evidenceId", None)
        if candidate.get("snippetSource") == "verified_agent2":
            candidate.pop("snippetSource")
        if candidate.get("source") == "agent2":
            candidate.pop("source")
        reference = references.get(evidence_id) if isinstance(evidence_id, str) else None
        snippet = candidate.get("snippet") or candidate.get("excerpt")
        if reference and (
            candidate.get("path") in (None, "", reference["path"])
            and candidate.get("repoPath") in (None, "", reference["repoPath"])
        ):
            # File identity survives a rewritten quote. Only an exact quote (or
            # no copy) inherits verified status; otherwise verify it live.
            if not snippet or str(snippet).replace("\r\n", "\n").strip("\n") == (
                reference["snippet"].replace("\r\n", "\n").strip("\n")
            ):
                candidate.update(_upstream_location(reference))
                present.add(reference["evidenceId"])
            elif reference["repoPath"] != "." and candidate.get("path"):
                candidate["repoPath"] = reference["repoPath"]
        candidates.append(candidate)
    if payload.get("outcome") in {"plan_only", "patch_ready"}:
        for evidence_id, reference in references.items():
            if evidence_id in used and evidence_id not in present:
                candidates.append(_upstream_location(reference))
    loc["candidates"] = candidates
    payload["localization"] = loc


def _upstream_location(reference: dict[str, Any]) -> dict[str, Any]:
    return {
        "repoPath": reference["repoPath"], "path": reference["path"],
        "snippet": reference["snippet"], "snippetSource": "verified_agent2",
        "source": "agent2", "why": reference["claim"], "evidenceId": reference["evidenceId"],
    }
