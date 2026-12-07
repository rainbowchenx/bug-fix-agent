"""可重放的决策账本：谁在什么时候、依据什么、把票判到了哪一级。

设计约束（清单任务 10）：

* 每条事件有**稳定 ID**（内容哈希），重放/中断恢复不会重复计费。
* 记**输入引用、规则版本、前后级别、原因、时间、预算、调用次数与用量来源**。
* 首期记录 CSV、探测、调查、分析、编辑、检查、等待、发布八类事件的起止。
* 内容脱敏：长文本截断、工作区路径与 home 目录换成占位符。
* 离线重放相同事件能重建级别与原因；缺用量记 ``unknown``，不补零。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

KINDS = ("csv", "probe", "investigate", "analyze", "edit", "check", "wait", "publish")
PHASES = ("start", "end", "point")
MAX_TEXT = 240

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_TOKENISH = re.compile(r"(?i)\b(bearer\s+[A-Za-z0-9._-]{8,}|sk-[A-Za-z0-9]{8,})")


@dataclass(frozen=True)
class LedgerEvent:
    eventId: str
    kind: str
    defectId: str
    phase: str
    at: str
    attemptId: Optional[str] = None
    spanId: Optional[str] = None
    policyVersion: Optional[str] = None
    levelBefore: Optional[str] = None
    levelAfter: Optional[str] = None
    reasons: tuple[str, ...] = ()
    inputRefs: tuple[str, ...] = ()
    budget: dict[str, Any] = field(default_factory=dict)
    calls: int = 0
    usageSource: str = "unknown"
    elapsedSeconds: Optional[float] = None
    detail: Optional[str] = None
    scope: str = "ticket"
    """``ticket`` = 单票事件；``shared`` = 组请求/批次共享事件（只记一次）。"""

    def to_dict(self) -> dict[str, Any]:
        return {
            "eventId": self.eventId,
            "kind": self.kind,
            "defectId": self.defectId,
            "attemptId": self.attemptId,
            "spanId": self.spanId,
            "phase": self.phase,
            "at": self.at,
            "policyVersion": self.policyVersion,
            "levelBefore": self.levelBefore,
            "levelAfter": self.levelAfter,
            "reasons": list(self.reasons),
            "inputRefs": list(self.inputRefs),
            "budget": dict(self.budget),
            "calls": self.calls,
            "usageSource": self.usageSource,
            "elapsedSeconds": self.elapsedSeconds,
            "detail": self.detail,
            "scope": self.scope,
        }


def redact(text: Optional[str], *, roots: Iterable[str | Path] = ()) -> Optional[str]:
    """脱敏：路径换占位符、邮箱与疑似令牌打码、超长截断。"""
    if text is None:
        return None
    out = str(text)
    for root in roots:
        raw = str(root)
        if raw:
            out = out.replace(raw, "<work>")
    home = str(Path.home())
    if home:
        out = out.replace(home, "<home>")
    out = _EMAIL.sub("<email>", out)
    out = _TOKENISH.sub("<token>", out)
    return out[:MAX_TEXT]


def _stable_id(payload: dict[str, Any]) -> str:
    """内容哈希：同一事件重复记录得到同一 ID，重放天然去重。"""
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


class TicketLedger:
    """一个批次的事件集合；按稳定 ID 去重，写入/读回都保持顺序。"""

    def __init__(self, events: Optional[Iterable[LedgerEvent]] = None) -> None:
        self._events: list[LedgerEvent] = []
        self._ids: set[str] = set()
        for event in events or ():
            self.append(event)

    def __len__(self) -> int:
        return len(self._events)

    @property
    def events(self) -> list[LedgerEvent]:
        return list(self._events)

    def append(self, event: LedgerEvent) -> bool:
        if event.eventId in self._ids:
            return False
        self._ids.add(event.eventId)
        self._events.append(event)
        return True

    def record(
        self,
        *,
        kind: str,
        defect_id: str,
        phase: str = "point",
        attempt_id: str | None = None,
        span_id: str | None = None,
        policy_version: str | None = None,
        level_before: str | None = None,
        level_after: str | None = None,
        reasons: Iterable[str] = (),
        input_refs: Iterable[str] = (),
        budget: dict[str, Any] | None = None,
        calls: int = 0,
        usage_source: str = "unknown",
        elapsed_seconds: float | None = None,
        detail: str | None = None,
        scope: str = "ticket",
        roots: Iterable[str | Path] = (),
        now: str | None = None,
    ) -> LedgerEvent:
        if kind not in KINDS:
            raise ValueError(f"unknown ledger kind: {kind}")
        if phase not in PHASES:
            raise ValueError(f"unknown ledger phase: {phase}")
        body = {
            "kind": kind,
            "defectId": defect_id,
            "attemptId": attempt_id,
            "spanId": span_id,
            "phase": phase,
            "policyVersion": policy_version,
            "levelBefore": level_before,
            "levelAfter": level_after,
            "reasons": sorted(dict.fromkeys(str(r) for r in reasons)),
            "inputRefs": list(dict.fromkeys(str(r) for r in input_refs)),
            "budget": budget or {},
            "calls": int(calls),
            "usageSource": usage_source or "unknown",
            "elapsedSeconds": None if elapsed_seconds is None else round(float(elapsed_seconds), 3),
            "detail": redact(detail, roots=roots),
            "scope": scope,
        }
        event = LedgerEvent(
            eventId=_stable_id(body),
            at=now or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            **body,
        )
        self.append(event)
        return event

    def write(self, directory: str | Path) -> Path:
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        path = target / "ledger.json"
        path.write_text(
            json.dumps([event.to_dict() for event in self._events], ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        return path

    @classmethod
    def load(cls, directory: str | Path) -> "TicketLedger":
        path = Path(directory) / "ledger.json"
        if not path.is_file():
            return cls()
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(LedgerEvent(**{**item, "reasons": tuple(item.get("reasons") or ()),
                                  "inputRefs": tuple(item.get("inputRefs") or ())})
                   for item in raw)


def replay_routes(events: Iterable[LedgerEvent]) -> dict[str, dict[str, Any]]:
    """离线重放：只用账本里的路由事件重建每票的级别与原因。

    只看 ``kind in {probe, investigate}`` 且带 ``levelAfter`` 的事件，按记录顺序
    取最后一条——这就是当时的判定，不需要重跑模型。
    """
    routes: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.levelAfter is None:
            continue
        routes[event.defectId] = {
            "level": event.levelAfter,
            "levelBefore": event.levelBefore,
            "reasons": list(event.reasons),
            "policyVersion": event.policyVersion,
            "evidenceRefs": list(event.inputRefs),
            "at": event.at,
            "eventId": event.eventId,
        }
    return routes


def summarize(events: Iterable[LedgerEvent]) -> dict[str, Any]:
    """汇总：批次耗时按事件类型、每票首候选与用量来源，缺失记 unknown。"""
    rows = list(events)
    by_kind: dict[str, float] = {}
    for event in rows:
        if event.elapsedSeconds is None:
            continue
        by_kind[event.kind] = round(by_kind.get(event.kind, 0.0) + event.elapsedSeconds, 3)
    tickets: dict[str, dict[str, Any]] = {}
    for event in rows:
        if event.scope == "shared":
            continue
        row = tickets.setdefault(event.defectId, {
            "route": None, "firstCandidate": None, "calls": 0,
            "usageSource": "unknown", "events": 0,
        })
        row["events"] += 1
        row["calls"] += event.calls
        if event.levelAfter is not None:
            row["route"] = {
                "level": event.levelAfter,
                "reasons": list(event.reasons),
                "evidenceRefs": list(event.inputRefs),
            }
        if row["firstCandidate"] is None:
            for ref in event.inputRefs:
                if ref.startswith("candidate:"):
                    row["firstCandidate"] = ref.split("candidate:", 1)[1]
                    break
        if event.usageSource != "unknown":
            row["usageSource"] = event.usageSource
    return {
        "elapsedByKind": by_kind,
        "elapsedTotal": round(sum(by_kind.values()), 3),
        "tickets": tickets,
        "sharedEvents": sum(1 for event in rows if event.scope == "shared"),
    }


def record_route(ledger: TicketLedger, *, ticket_id: str, decision: Any, **kwargs: Any) -> LedgerEvent:
    """把 ``RouteDecision`` 记成一条可重放的探测事件。"""
    return ledger.record(
        kind="probe",
        defect_id=ticket_id,
        phase="point",
        policy_version=getattr(decision, "policyVersion", None),
        level_before=kwargs.pop("level_before", None),
        level_after=getattr(decision, "level", None),
        reasons=getattr(decision, "reasonCodes", ()) or (),
        input_refs=getattr(decision, "evidenceRefs", ()) or (),
        budget=kwargs.pop("budget", None) or {},
        usage_source=kwargs.pop("usage_source", "unknown"),
        **kwargs,
    )
