"""Cluster-based investigation groups with explicit coverage and snapshot-bound reuse."""
from dataclasses import replace
from collections.abc import Generator, Iterable, Mapping
from typing import Any, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
import hashlib
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from bugfix_contracts import is_match_pool
from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.code_knowledge import CodeKnowledge, DefectCodeMatch
from bugfix_contracts.repair import AnalysisSearchRecord
from bugfix_platform.workspace_fingerprint import workspace_digest
from bugfix_platform.sdk.cartography import (
    CartographyRequest, CartographyResult, CartographyRunner,
    resolve_cartography_max_turns,
)
from bugfix_platform.agents.cartographer.investigation_store import (
    load_group_progress,
    save_group_progress,
)

INVESTIGATION_PROTOCOL = "investigation-v8"


def plan_groups(ticket_ids: list[str], group_size: int = 8) -> list[list[str]]:
    if not 1 <= group_size <= 16:
        raise ValueError("group_size must be between 1 and 16")
    ids = list(dict.fromkeys(ticket_ids))
    return [ids[i:i + group_size] for i in range(0, len(ids), group_size)]



def plan_cluster_groups(tickets: list[BatchTicket], group_size: int) -> list[list[str]]:
    """Preserve cluster boundaries, splitting oversized clusters in ticket order."""
    buckets: dict[tuple[str, str], list[str]] = {}
    for ticket in tickets:
        # Unclassified tickets share a group within their module when available.
        key = ("cluster", ticket.clusterId) if ticket.clusterId else ("unclustered", ticket.testModule or "")
        buckets.setdefault(key, []).append(ticket.defectId)
    return [group for ids in buckets.values() for group in plan_groups(ids, group_size)]

def _complete(knowledge: CodeKnowledge, ids: list[str]) -> bool:
    matches = knowledge.defectCodeMatches
    return (
        not knowledge.partial
        and {m.defectId for m in matches} == set(ids)
        and all(m.investigationStatus == "complete" and m.storageStatus != "artifact_error" for m in matches)
    )


def _settled(match: DefectCodeMatch) -> bool:
    return match.storageStatus != "artifact_error" and (
        match.investigationStatus == "complete" or match.investigationRetryable is False
    )


def _identity(req: CartographyRequest, *, exclude_dirs: frozenset[Path] = frozenset()) -> dict:
    from bugfix_platform.sdk.model_env import sdk_env_overrides

    # 平台注入的 OPENAI_* 会映射成 ANTHROPIC_*，缓存 key 必须算上映射结果，
    # 否则换了模型/网关仍会命中旧缓存。
    effective = {**os.environ, **sdk_env_overrides()}
    return {
        "workspace": workspace_digest(Path(req.work_dir).resolve(), exclude_dirs=exclude_dirs),
        "model": req.model or effective.get("ANTHROPIC_MODEL"),
        "skills": [(s.repoId, s.name, hashlib.sha256(s.skill_md.read_bytes()).hexdigest())
                   for s in req.injected_skills],
        "turns": req.max_turns,
        "profile": req.baseline.cartographyProfile,
        "protocol": INVESTIGATION_PROTOCOL,
        **({"projectIntegrations": True} if req.project_mcp.full_access else {}),
        "navigation": {
            "architecture": req.baseline.architecture.model_dump(),
            "conventions": req.baseline.conventions.model_dump(),
            "specAtlas": req.baseline.specAtlas.model_dump(),
        },
        "config": {k: effective.get(k) for k in (
            "ANTHROPIC_BASE_URL", "BUGFIX_CARTOGRAPHY_MAX_TURNS",
            "BUGFIX_CARTOGRAPHY_BASE_TURNS", "BUGFIX_CARTOGRAPHY_TURNS_PER_TICKET",
            "BUGFIX_MODEL_CONTEXT_WINDOW", "BUGFIX_MODEL_MODALITIES",
        )},
    }


def _integration_digest(req: CartographyRequest) -> str:
    project = req.project_mcp
    config_root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    files = [config_root / "settings.json", config_root / "plugins" / "installed_plugins.json"]
    files.extend(path / ".claude-plugin" / "plugin.json" for path in project.plugin_dirs)
    content = [(str(path), hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None)
               for path in files]
    return hashlib.sha256(json.dumps(
        {"servers": project.servers, "files": content}, sort_keys=True, default=str,
    ).encode()).hexdigest()


def _aggregate_billing(records: list[dict]) -> dict:
    sdk_rows = [row for row in records if row.get("sdkLaunched")]
    costs = [r.get("cost") for r in sdk_rows]
    turns = [r.get("turns") for r in sdk_rows]
    if sdk_rows and any(c is None for c in costs):
        return {"aggregate": "unknown"}
    payload = {"aggregate": "sum" if sdk_rows else "none"}
    if sdk_rows and all(isinstance(c, (int, float)) for c in costs):
        payload["cost"] = float(sum(costs))
    if sdk_rows and all(isinstance(t, int) for t in turns):
        payload["turns"] = int(sum(turns))
    return payload


def mark_handoff(
    knowledge: Any, *, delegated: Sequence[str], evidence: Mapping[str, Any] | None = None,
) -> Any:
    """把"不发模型、直接交接"的票记成 ``not_investigated`` + ``handoff``。

    SDK 调查路径与 heuristic 路径都要经过这里，否则同一条分级结论在两种模式
    下的产物长得不一样（heuristic 下 L1 只留下候选，看不出"没调查"）。
    """
    from bugfix_platform.agents.cartographer.localize import handoff_fields_from_evidence

    evidence_map = (evidence or {}).get("evidence") or {}
    matches = []
    for match in getattr(knowledge, "defectCodeMatches", ()):
        if match.defectId not in set(delegated):
            matches.append(match)
            continue
        update: dict[str, Any] = {
            "investigationStatus": "not_investigated",
            "investigationDisposition": "handoff",
            **handoff_fields_from_evidence(evidence_map.get(match.defectId)),
        }
        matches.append(match.model_copy(update=update))
    return knowledge.model_copy(update={"defectCodeMatches": matches})


_FOLLOWUP_LISTS = ("questions", "scopes", "focusPaths", "triggerRefs", "ruledOut", "constraints", "openQuestions")


def followup_requests_by_ticket(
    probe_evidence: Mapping[str, Any] | None, ticket_ids: Iterable[str],
) -> dict[str, dict[str, Any]]:
    """把补查请求按票合并：同票、同父轮、同目标版本、同问题只算一条。"""
    wanted = set(ticket_ids)
    merged: dict[str, dict[str, Any]] = {}
    seen: set[tuple[str, str, str, str]] = set()
    for raw in (probe_evidence or {}).get("requests") or ():
        if not isinstance(raw, Mapping):
            continue
        defect_id = str(raw.get("defectId") or "")
        if defect_id not in wanted:
            continue
        question = " ".join(str(raw.get("question") or "").split())
        signature = (
            defect_id, str(raw.get("parentAttemptId") or ""),
            str(raw.get("targetVersion") or ""), question.lower(),
        )
        if signature in seen:
            continue
        seen.add(signature)
        item = merged.setdefault(defect_id, {key: [] for key in _FOLLOWUP_LISTS})
        if question:
            item["questions"].append(question)
        for key in _FOLLOWUP_LISTS[1:]:
            for value in raw.get(key) or ():
                text = str(value).strip()
                if text and text not in item[key]:
                    item[key].append(text)
        target = str(raw.get("target") or "").strip()
        if target:
            # 后到的请求代表更新的目标版本。
            item["target"] = target
            item["targetVersion"] = str(raw.get("targetVersion") or "")
        budget = raw.get("budget") if isinstance(raw.get("budget"), Mapping) else {}
        for key in ("maxTurns", "maxReads"):
            value = budget.get(key)
            if isinstance(value, int) and value > 0:
                current = item.setdefault("budget", {}).get(key)
                item["budget"][key] = value if current is None else min(current, value)
    return {
        defect_id: {key: value for key, value in item.items() if value not in ([], {}, "")}
        for defect_id, item in merged.items()
    }


def investigate_groups(
    req: CartographyRequest,
    runner: CartographyRunner,
    *,
    group_size: int = 8,
    max_groups: int | None = None,
    cache_dir: str | Path | None = None,
    artifact_dir: str | Path | None = None,
    resume_dir: str | Path | None = None,
    ticket_ids: list[str] | None = None,
    grouping: str = "fixed",
    concurrency: int = 1,
    route_by_id: Mapping[str, str] | None = None,
    probe_evidence: Mapping[str, Any] | None = None,
    needs_agent2: Mapping[str, bool] | None = None,
) -> CartographyResult:
    """按调查等级分流：L1 不发给模型，L2 仅在需补查时发，L3 带跨边界引用发。

    ``route_by_id`` 是 ``defectId -> L1/L2/L3``；缺省表示全部按老行为发调查
    （兼容旧调用）。L1 的探测证据通过 ``probe_evidence`` 原样写进交接记录，
    既满足"零模型调用"，也让 Agent-3 拿到可核实的入口。
    """
    tickets = {t.defectId: t for t in req.defect_batch.tickets if is_match_pool(t.pool)}
    selected = list(dict.fromkeys(ticket_ids)) if ticket_ids is not None else list(tickets)
    selected = [i for i in selected if i in tickets]
    if grouping not in {"fixed", "cluster"} or concurrency not in {1, 2}:
        raise ValueError("Expected fixed or cluster grouping and concurrency of 1 or 2")
    clustered = grouping == "cluster"
    if not clustered and concurrency != 1:
        raise ValueError("Fixed investigation grouping requires concurrency of 1")
    routes = dict(route_by_id or {})
    needs = dict(needs_agent2 or {})
    # 实际动作以 needs_agent2 为准：shadow 会对 L1 置 True，禁止无条件跳过。
    # 未声明 needs 时保持旧兼容——仅按等级直交 L1。
    located = {
        defect_id: bool((evidence or {}).get("located"))
        for defect_id, evidence in ((probe_evidence or {}).get("evidence") or {}).items()
    }
    delegated: list[str] = []
    for defect_id in selected:
        if needs.get(defect_id) is True:
            continue
        level = routes.get(defect_id)
        if level == "L1":
            delegated.append(defect_id)
        elif level == "L2" and needs.get(defect_id) is False and located.get(defect_id, False):
            delegated.append(defect_id)
    investigate_ids = [i for i in selected if i not in set(delegated)]
    groups = plan_groups(investigate_ids, group_size)
    if clustered:
        groups = plan_cluster_groups([tickets[i] for i in investigate_ids], group_size)
    cache = Path(cache_dir) if cache_dir else None
    if cache:
        cache.mkdir(parents=True, exist_ok=True)
    artifacts = Path(artifact_dir) if artifact_dir else (Path(resume_dir) if resume_dir else None)
    merged = {m.defectId: m for m in req.baseline.defectCodeMatches}
    reset_ids = set(selected) if ticket_ids is not None else set(tickets)
    from bugfix_platform.agents.cartographer.localize import handoff_fields_from_evidence

    for defect_id in delegated:
        current = merged.get(defect_id)
        evidence = (probe_evidence or {}).get("evidence", {}).get(defect_id)
        update: dict[str, Any] = {
            "investigationStatus": "not_investigated",
            "investigationDisposition": "handoff",
            **handoff_fields_from_evidence(evidence),
        }
        merged[defect_id] = (
            current.model_copy(update=update) if current is not None
            else DefectCodeMatch(defectId=defect_id, **update)
        )
    for defect_id in reset_ids:
        if defect_id in set(delegated):
            continue
        current = merged.get(defect_id)
        if current is None:
            merged[defect_id] = DefectCodeMatch(
                defectId=defect_id, investigationStatus="not_investigated",
            )
        else:
            merged[defect_id] = current.model_copy(update={"investigationStatus": "not_investigated"})
    for defect_id in tickets:
        merged.setdefault(defect_id, DefectCodeMatch(
            defectId=defect_id, investigationStatus="not_investigated",
        ))
    knowledge = req.baseline
    records: list[dict] = []
    skill_reads: set[str] = set()
    incomplete = False
    started = time.monotonic()
    seconds = float(os.environ.get("BUGFIX_INVESTIGATION_TIMEOUT_SECONDS", "1800"))
    # A run's logs and checkpoints can live under the workspace on first run or resume.
    excluded = frozenset(Path(path).resolve() for path in (artifacts, resume_dir, cache) if path is not None)
    identity = _identity(req, exclude_dirs=excluded if clustered else frozenset())
    if routes:
        # 分级会改变调查范围：同一批票在不同分级下不能复用彼此的调查结论。
        identity["routes"] = {i: routes.get(i, "unknown") for i in selected}
        identity["policyVersion"] = str(
            (probe_evidence or {}).get("policyVersion") or "adaptive-route/1"
        )
        identity["depth"] = sorted({routes.get(i, "unknown") for i in selected})
    """源码版本已在 ``_identity`` 的 workspace 摘要里；这里补分级与策略版本。"""
    followups = followup_requests_by_ticket(probe_evidence, selected)
    if followups:
        identity["followups"] = followups
    if clustered:
        identity["grouping"] = "cluster-v1"
        if req.project_mcp.full_access:
            try:
                identity["integrationDigest"] = _integration_digest(req)
            except OSError:
                # Continue investigation without reusing a snapshot whose integrations cannot be identified.
                identity["integrationDigest"] = uuid4().hex
    journal = load_group_progress(resume_dir) if resume_dir else None
    journal_by_key: dict[str, dict] = {}
    ticket_progress = {defect_id: {"state": "pending", "launched": False, "accepted": False}
                       for defect_id in tickets}
    launched_this_run: set[str] = set()
    reused_this_run: set[str] = set()
    searches: dict[tuple[str, str], AnalysisSearchRecord] = {}
    recovered: dict[str, tuple[DefectCodeMatch, dict]] = {}
    repository_map: dict | None = None
    unselected_partial_ids: set[str] = set()
    identity_json = json.dumps(identity, sort_keys=True, default=str)
    ticket_digests = {defect_id: hashlib.sha256(ticket.model_dump_json().encode()).hexdigest()
                      for defect_id, ticket in tickets.items()}

    def restore_searches(record: dict, target: dict[tuple[str, str], AnalysisSearchRecord]) -> None:
        for raw in record.get("searches") or []:
            try:
                search = AnalysisSearchRecord.model_validate(raw)
            except (ValueError, TypeError):
                continue
            target[search.identity] = search

    identity_ok = isinstance(journal, dict) and json.dumps(journal.get("identity") or {}, sort_keys=True, default=str) == identity_json
    if identity_ok:
        for item in list(journal.get("groups") or []):
            if not isinstance(item, dict):
                continue
            cache_key = item.get("cacheKey")
            if isinstance(cache_key, str) and cache_key:
                journal_by_key[cache_key] = item
        for item in journal_by_key.values():
            ids = [str(x) for x in (item.get("ids") or [])]
            if not ids or any(i not in tickets for i in ids):
                continue
            current_tickets = [tickets[i] for i in ids]
            expected_key = hashlib.sha256(json.dumps({
                "identity": identity, "tickets": [t.model_dump() for t in current_tickets],
            }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            valid_ids = (set(ids) if expected_key == item.get("cacheKey") else {
                i for i in ids if (item.get("ticketDigests") or {}).get(i) == ticket_digests[i]
            })
            if not valid_ids:
                continue
            restore_searches(item, searches)
            for defect_id, row in (item.get("ticketProgress") or {}).items():
                if defect_id in valid_ids and isinstance(row, dict):
                    state = row.get("state")
                    if state in {"running", "interrupted", "complete", "partial", "failed", "pending"}:
                        ticket_progress[defect_id] = {
                            "state": "interrupted" if state == "running" else state,
                            "launched": row.get("launched") is True,
                            "accepted": row.get("accepted") is True,
                        }
            for raw in item.get("matches") or []:
                try:
                    restored_match = DefectCodeMatch.model_validate(raw)
                except (ValueError, TypeError):
                    continue
                if restored_match.defectId in valid_ids and (clustered or restored_match.investigationRetryable is not None):
                    previous = recovered.get(restored_match.defectId)
                    saved = restored_match.storageStatus == "saved"
                    complete = item.get("status") == "complete" and restored_match.storageStatus != "artifact_error"
                    if (saved or complete or _settled(restored_match)) and (
                        previous is None or restored_match.investigationStatus == "complete"
                        or previous[0].investigationStatus != "complete"
                    ):
                        recovered[restored_match.defectId] = (restored_match, item)
                if restored_match.defectId in reset_ids:
                    continue
                if restored_match.defectId in valid_ids:
                    merged[restored_match.defectId] = restored_match
                    ticket_saved = (clustered and restored_match.investigationStatus == "complete"
                                    and restored_match.storageStatus == "saved")
                    if (item.get("partial") or item.get("status") != "complete") and not ticket_saved:
                        unselected_partial_ids.add(restored_match.defectId)
                    else:
                        unselected_partial_ids.discard(restored_match.defectId)
    launched = 0
    stop_reason = "completed"
    journal_error: str | None = None

    def _counts(ids: Iterable[str]) -> dict[str, int]:
        rows = [ticket_progress[defect_id] for defect_id in ids]
        return {
            "planned": len(rows),
            "launched": sum(row["launched"] for row in rows),
            "accepted": sum(row["accepted"] for row in rows),
            **{state: sum(row["state"] == state for row in rows)
               for state in ("pending", "running", "interrupted", "complete", "partial", "failed")},
        }

    def _group_payload(record: dict) -> dict:
        ids = list(record.get("ids") or [])
        return {
            "ids": ids,
            "ticketDigests": {i: ticket_digests[i] for i in ids},
            "counts": _counts(ids),
            "ticketProgress": {defect_id: ticket_progress[defect_id] for defect_id in ids},
            "callId": record.get("callId"),
            "groupId": record.get("groupId"),
            "sdkLaunched": record.get("sdkLaunched", False),
            "cacheKey": record.get("cacheKey"),
            "status": record.get("status"),
            "partial": bool(record.get("partial") or record.get("status") != "complete"),
            "stopReason": record.get("stopReason"),
            "source": record.get("source"),
            "detail": record.get("detail"),
            "turns": record.get("turns"),
            "cost": record.get("cost"),
            "elapsedSeconds": record.get("elapsedSeconds"),
            "matches": [merged[i].model_dump() for i in ids if i in merged],
            "searches": record.get("searches", []),
        }

    active: dict[str, dict] = {}

    def _flush_journal() -> bool:
        nonlocal journal_error
        if artifacts is None:
            return True
        by_key: dict[str, dict] = {}
        order: list[str] = []
        if identity_ok:
            for item in list((journal or {}).get("groups") or []):
                cache_key = item.get("cacheKey") if isinstance(item, dict) else None
                if isinstance(cache_key, str) and cache_key:
                    if item.get("status") == "running":
                        counts = dict(item.get("counts") or {})
                        counts["interrupted"] = counts.get("interrupted", 0) + counts.get("running", 0)
                        counts["running"] = 0
                        per_ticket = {i: {**row, "state": "interrupted"} if row.get("state") == "running" else row
                                      for i, row in (item.get("ticketProgress") or {}).items() if isinstance(row, dict)}
                        item = {**item, "status": "interrupted", "stopReason": "interrupted",
                                "counts": counts, "ticketProgress": per_ticket}
                    by_key[cache_key] = item
                    order.append(cache_key)
        indexed = [*records, *active.values()]
        for record in indexed:
            cache_key = record.get("cacheKey")
            payload = _group_payload(record)
            if isinstance(cache_key, str) and cache_key:
                if cache_key in by_key:
                    order.remove(cache_key)
                order.append(cache_key)
                by_key[cache_key] = payload
            else:
                order.append(f"anon-{len(order)}")
                by_key[order[-1]] = payload
        try:
            save_group_progress(artifacts, {
                "identity": identity,
                "stopReason": "running" if active else stop_reason,
                **({"repositoryMap": repository_map} if clustered else {}),
                "counts": _counts(tickets),
                "ticketProgress": ticket_progress,
                "launchedThisRun": len(launched_this_run),
                "reusedThisRun": len(reused_this_run),
                "billing": _aggregate_billing(list(by_key.values())),
                "groups": [by_key[key] for key in order if key in by_key],
            })
        except OSError as err:
            journal_error = str(err)
            return False
        return True
    if clustered and groups:
        cached_map = journal.get("repositoryMap") if identity_ok else None
        if isinstance(cached_map, dict) and cached_map.get("status") in {"complete", "partial"}:
            try:
                knowledge = CodeKnowledge.model_validate(cached_map["knowledge"])
                repository_map = cached_map
            except (KeyError, ValueError, TypeError):
                pass
        if repository_map is None and max_groups != 0 and time.monotonic() - started < seconds:
            map_started = time.monotonic()
            map_result = None
            map_call_id = uuid4().hex[:12]
            try:
                map_result = runner(replace(
                    req,
                    defect_batch=req.defect_batch.model_copy(update={"tickets": [], "clusters": []}),
                    baseline=req.baseline.model_copy(deep=True, update={"defectCodeMatches": []}),
                    map_only=True,
                    artifact_dir=artifacts,
                    group_id="repository-map",
                    call_id=map_call_id,
                    deadline=started + seconds,
                    input_digest=hashlib.sha256(identity_json.encode()).hexdigest(),
                ))
                if (map_result.ok and map_result.source == "sdk"
                        and map_result.stop_reason in {None, "completed", "partial"}):
                    knowledge = map_result.knowledge
                    skill_reads.update(map_result.skill_reads)
                    repository_map = {
                        "status": "partial" if knowledge.partial else "complete",
                        "knowledge": knowledge.model_dump(),
                    }
                else:
                    repository_map = {"status": "fallback", "detail": map_result.detail}
            except Exception as err:
                repository_map = {"status": "fallback", "detail": str(err)}
            repository_map.update(callId=map_call_id, elapsedSeconds=round(time.monotonic() - map_started, 3),
                                  turns=map_result.turns if map_result else None, cost=map_result.cost if map_result else None)
            _flush_journal()

    def investigate_group(n: int, ids: list[str]) -> Generator[CartographyRequest, CartographyResult, None]:
        nonlocal incomplete, knowledge, launched, stop_reason
        group_started: float | None = None
        key = hashlib.sha256(json.dumps({
            "identity": identity, "tickets": [tickets[i].model_dump() for i in ids],
        }, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        dest = cache / f"{key}.json" if cache else None
        result = None
        if dest and dest.is_file():
            try:
                cached = CodeKnowledge.model_validate_json(dest.read_text(encoding="utf-8"))
                if _complete(cached, ids):
                    result = CartographyResult(True, cached, "sdk", "cached group")
            except (ValueError, OSError):
                pass  # Invalid cache entries are re-investigated, never promoted.
        restored_by_id: dict[str, DefectCodeMatch] = {}
        group_searches: dict[tuple[str, str], AnalysisSearchRecord] = {}
        journal_hit = journal_by_key.get(key)
        if result is None and journal_hit and journal_hit.get("matches"):
            for item in journal_hit["matches"]:
                try:
                    match = DefectCodeMatch.model_validate(item)
                except (ValueError, TypeError):
                    continue
                if match.defectId in ids:
                    restored_by_id[match.defectId] = match
            merged.update(restored_by_id)
            restore_searches(journal_hit, group_searches)
            cached_k = knowledge.model_copy(update={
                "defectCodeMatches": list(restored_by_id.values()),
                "partial": bool(journal_hit.get("partial")) or journal_hit.get("status") != "complete",
                "investigationSearches": list(group_searches.values()),
            })
            if _complete(cached_k, ids):
                result = CartographyResult(True, cached_k, "sdk", "resumed complete group")
        if recovered and result is None:
            for defect_id in ids:
                if defect_id not in recovered:
                    continue
                restored, record = recovered[defect_id]
                restored_by_id[defect_id] = restored
                merged[defect_id] = restored
                restore_searches(record, group_searches)
            if set(restored_by_id) == set(ids) and _complete(
                knowledge.model_copy(update={"partial": False, "defectCodeMatches": list(restored_by_id.values())}), ids,
            ):
                cached_group = knowledge.model_copy(update={
                    "partial": False, "defectCodeMatches": list(restored_by_id.values()),
                    "investigationSearches": list(group_searches.values()),
                })
                result = CartographyResult(True, cached_group, "sdk", "resumed completed tickets")
        run_ids = ids
        if result is None and restored_by_id:
            unfinished = [
                i for i in ids
                if i not in restored_by_id or not _settled(restored_by_id[i])
                or (restored_by_id[i].investigationRetryable is None and restored_by_id[i].storageStatus != "saved")
            ]
            if unfinished:
                run_ids = unfinished
                reused_this_run.update(set(ids) - set(run_ids))
            elif all(m.investigationRetryable is not None for m in restored_by_id.values()):
                result = CartographyResult(True, knowledge.model_copy(update={
                    "defectCodeMatches": list(restored_by_id.values()),
                    "partial": not all(m.investigationStatus == "complete" for m in restored_by_id.values()),
                }), "sdk", "resumed settled tickets")
        call_id = None
        group_id = None
        reused = result is not None
        previous_progress = {defect_id: ticket_progress[defect_id] for defect_id in ids}
        try:
            if result is None:
                exhausted = max_groups is not None and launched >= max_groups
                timed_out = time.monotonic() - started >= seconds
                if exhausted or timed_out:
                    stop_reason = "time_budget" if timed_out else "group_budget"
                    incomplete = True
                    # Other groups may still have reusable records without spending budget.
                    return
                launched += 1
                group_id = f"g{n:03d}-{key[:8]}"
                call_id = uuid4().hex[:12]
                launched_this_run.update(run_ids)
                for defect_id in run_ids:
                    ticket_progress[defect_id] = {
                        **previous_progress[defect_id], "state": "running", "launched": True,
                    }
                active[key] = {"ids": ids, "cacheKey": key, "callId": call_id,
                                "groupId": group_id, "sdkLaunched": True,
                                "status": "running", "stopReason": "running",
                                "searches": [item.model_dump() for item in group_searches.values()]}
                _flush_journal()
                group_started = time.monotonic()
                result = yield replace(
                    req,
                    defect_batch=req.defect_batch.model_copy(update={"tickets": [tickets[i] for i in run_ids]}),
                    baseline=knowledge.model_copy(update={"defectCodeMatches": [merged[i] for i in run_ids]}),
                    investigation_only=clustered or n > 0,
                    artifact_dir=artifacts,
                    group_id=group_id,
                    call_id=call_id,
                    deadline=started + seconds,
                    input_digest=key,
                    followup_requests={i: followups[i] for i in run_ids if i in followups},
                )
                active.pop(key, None)
                if result.launched_ids is not None:
                    launched_this_run.difference_update(set(run_ids) - set(result.launched_ids))
            else:
                reused_this_run.update(ids)
                if journal_hit:
                    call_id = journal_hit.get("callId")
                    group_id = journal_hit.get("groupId")
            skill_reads.update(result.skill_reads)
            returned = result.knowledge.defectCodeMatches
            artifact_failed = any(match.storageStatus == "artifact_error" for match in returned)
            if (len({m.defectId for m in returned}) != len(returned)
                    or any(m.defectId not in run_ids for m in returned)):
                raise ValueError("investigation returned duplicate or out-of-group ticket")
            for match in returned:
                prior = restored_by_id.get(match.defectId)
                if prior is not None and result.source == "sdk":
                    # Matching input and workspace identity make these observations reusable.
                    facts = list(match.facts)
                    facts.extend(fact for fact in prior.facts if fact not in facts)
                    match = match.model_copy(update={"facts": facts})
                merged[match.defectId] = match
            if result.source == "sdk":
                if not clustered:
                    knowledge = result.knowledge
                group_searches.update((item.identity, item) for item in result.knowledge.investigationSearches)
                searches.update(group_searches)
            group_partial = artifact_failed or result.knowledge.partial or not result.ok or result.source != "sdk"
            incomplete |= group_partial
            if artifact_failed and stop_reason == "completed":
                stop_reason = "artifact_error"
            group_status = "complete" if _complete(
                knowledge.model_copy(update={
                    "defectCodeMatches": [merged[i] for i in ids],
                    "partial": group_partial,
                }),
                ids,
            ) else "partial"
            accepted = (set(result.accepted_ids) if result.accepted_ids is not None else
                        {match.defectId for match in returned
                         if result.source == "sdk" and match.investigationStatus in {"complete", "partial"}})
            for defect_id in ids:
                state = merged[defect_id].investigationStatus
                ticket_progress[defect_id] = {
                    "state": state if state in {"complete", "partial"} else "failed",
                    "launched": (previous_progress[defect_id]["launched"] or defect_id in launched_this_run
                                 or defect_id in reused_this_run),
                    "accepted": defect_id in accepted or previous_progress[defect_id]["accepted"],
                }
            group_reason = ("artifact_error" if artifact_failed else "completed" if group_status == "complete"
                            else result.stop_reason or "partial")
            if stop_reason == "completed" and group_reason not in {"completed", "partial"}:
                stop_reason = group_reason
            record = {
                "ids": ids, "counts": _counts(ids), "callId": call_id, "groupId": group_id,
                "source": result.source, "detail": result.detail, "cacheKey": key,
                "sdkLaunched": bool(set(ids) & launched_this_run) or bool(
                    reused and journal_hit and journal_hit.get("sdkLaunched")),
                "stage": "map_and_investigation" if n == 0 and not clustered else "investigation",
                "elapsedSeconds": round(time.monotonic() - group_started, 3) if group_started is not None else 0,
                "maxTurns": resolve_cartography_max_turns(req.max_turns, ticket_count=len(run_ids)),
                "stopReason": group_reason,
                "status": group_status,
                "partial": group_partial or group_status != "complete",
                "turns": journal_hit.get("turns") if reused and journal_hit else result.turns,
                "cost": journal_hit.get("cost") if reused and journal_hit else result.cost,
                "searches": [item.model_dump() for item in group_searches.values()],
            }
            records.append(record)
            if not _flush_journal():
                stop_reason = "artifact_error"
                record.update(status="partial", partial=True, stopReason="artifact_error")
            elif dest and group_status == "complete" and result.ok:
                temporary = dest.with_suffix(".tmp")
                try:
                    temporary.write_text(
                        knowledge.model_copy(update={
                            "defectCodeMatches": [merged[i] for i in ids],
                            "investigationSearches": list(group_searches.values()),
                        }).model_dump_json(),
                        encoding="utf-8",
                    )
                    temporary.replace(dest)
                except OSError as err:
                    record["detail"] = "; ".join(x for x in (record["detail"], f"cache write failed: {err}") if x)
        except Exception as err:
            active.pop(key, None)
            incomplete = True
            stop_reason = "internal_error"
            for defect_id in run_ids:
                match = merged[defect_id]
                merged[defect_id] = match.model_copy(update={"investigationStatus": "failed",
                    "investigationRetryable": isinstance(err, TimeoutError),
                })
                ticket_progress[defect_id] = {**ticket_progress[defect_id], "state": "failed"}
            records.append({
                "ids": ids, "source": "failed", "detail": str(err), "cacheKey": key,
                "counts": _counts(ids), "callId": call_id, "groupId": group_id,
                "sdkLaunched": bool(set(ids) & launched_this_run),
                "stopReason": "internal_error", "status": "failed",
                "elapsedSeconds": round(time.monotonic() - group_started, 3) if group_started is not None else 0,
                "turns": None, "cost": None,
                "searches": [item.model_dump() for item in group_searches.values()],
            })
            _flush_journal()
    def finish_group(group: Generator[CartographyRequest, CartographyResult, None],
                     result: CartographyResult | None, error: Exception | None) -> None:
        try:
            if error is not None:
                group.throw(error)
            else:
                group.send(result)
        except StopIteration:
            pass

    queue = (investigate_group(n, ids) for n, ids in enumerate(groups))
    if concurrency == 1:
        for group in queue:
            job = next(group, None)
            if job is None:
                continue
            try:
                result = runner(job)
            except Exception as err:
                finish_group(group, None, err)
            else:
                finish_group(group, result, None)
    else:
        with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="agent2") as executor:
            pending = {}
            for group in queue:
                job = next(group, None)
                if job is None:
                    continue
                future = executor.submit(copy_context().run, runner, job)
                pending[future] = group
                if len(pending) == concurrency:
                    completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in completed:
                        error = future.exception()
                        finish_group(pending.pop(future), None if error else future.result(), error)
            for future, group in pending.items():
                error = future.exception()
                finish_group(group, None if error else future.result(), error)

    partial = incomplete or bool(unselected_partial_ids) or any(
        m.investigationStatus in {"not_investigated", "failed", "partial"}
        for m in merged.values()
    )
    if stop_reason == "completed" and partial:
        stop_reason = "partial"
    _flush_journal()
    if journal_error:
        partial = True
        stop_reason = "artifact_error"
    knowledge = knowledge.model_copy(update={
        "defectCodeMatches": list(merged.values()), "partial": partial,
        "investigationRuns": [
            {key: value for key, value in record.items() if key != "searches"} for record in records
        ],
        "investigationSearches": list(searches.values()),
        "investigationProgress": {
            **({"grouping": grouping, "concurrency": concurrency, "repositoryMap": {
                k: v for k, v in (repository_map or {}).items() if k != "knowledge"
            }} if clustered else {}),
            "counts": _counts(tickets), "stopReason": stop_reason,
            "launchedThisRun": len(launched_this_run), "reusedThisRun": len(reused_this_run),
            **({"routes": {i: routes.get(i, "unknown") for i in selected},
                "delegatedToAgent3": sorted(delegated)} if routes else {}),
        },
    })
    sources = {r["source"] for r in records}
    source = "sdk" if "sdk" in sources else "sdk_fallback" if sources else "heuristic"
    billing = _aggregate_billing(records)
    detail = "; ".join(str(r["detail"]) for r in records if r.get("detail"))
    if journal_error:
        detail += f"; progress write failed: {journal_error}"
    if stop_reason == "group_budget":
        detail += "; budget_exhausted"
    detail += (
        f"; groups={len(records)}/{len(groups)}; elapsed={time.monotonic()-started:.2f}s; "
        f"partial={partial}; stopReason={stop_reason}; billing={billing.get('aggregate')}"
    )
    return CartographyResult(True, knowledge, source, detail, sorted(skill_reads))
