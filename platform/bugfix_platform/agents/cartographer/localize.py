"""轻量定位：不调模型、不建索引，用已就绪的文件表给出有限候选。

设计约束（清单任务 13）：

* **无模型调用**：整条路径只读文件，不 import SDK。
* **不同步建图**：代码图只做"已就绪且适用当前基线"的判定；缺索引就降级本地
  搜索，绝不在这里 init。
* **先精确键与入口，再消费者与有限相邻引用**：分阶段，命中即停。
* **只有路径词匹配不算已定位**：候选可以只凭文件名进来，但 ``located`` 必须
  有源码片段或入口证据支撑。
* 超时保留部分结果，Reproducible：``stop_reason`` 明确写出为什么停。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Union

from bugfix_contracts import BatchTicket
from bugfix_contracts.code_knowledge import Architecture, MatchCandidate, RepoRoot
from bugfix_platform.agents.cartographer.boundaries import repo_of
from bugfix_platform.agents.cartographer.match import _is_test_path, _tokens
from bugfix_platform.sdk.codegraph import has_codegraph_index

# 历史别名 → 契约允许的定位来源；真实来源仍写 localize。
_LOCALIZE_SOURCE_ALIASES = {
    "localize": "localize",
    "localization": "localize",
    "local": "localize",
}

# 试点默认值：30 秒、最多 3 个主候选（清单任务 13）。
DEFAULT_SECONDS = 30.0
DEFAULT_MAX_CANDIDATES = 3
DEFAULT_MAX_READS = 40
DEFAULT_MAX_FILE_BYTES = 400_000

_GENERATED = re.compile(
    r"(^|/)(dist|build|out|node_modules|vendor|coverage|\.git|\.codegraph|\.bugfix-runs)/"
    r"|\.min\.(js|css)$|\.map$|\.lock$",
    re.I,
)
_WORD = re.compile(r"[A-Za-z_$][\w$]*")
_COMMENT = re.compile(r"^(//|/\*|\*|#|<!--)")


@dataclass(frozen=True)
class LocalizeBudget:
    """可配置的定位预算：时间、候选数、读取量。"""

    seconds: float = DEFAULT_SECONDS
    max_candidates: int = DEFAULT_MAX_CANDIDATES
    max_reads: int = DEFAULT_MAX_READS
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES


@dataclass(frozen=True)
class LocalizationHit:
    """一个候选：归属仓 + 仓内路径 + 命中原因 + 可定位证据。"""

    repo: str
    path: str
    why: str
    snippet: Optional[str] = None
    line: Optional[int] = None
    weak: bool = False
    """弱证据：命中的是注释行/纯路径词。弱证据不算"已定位"。"""

    @property
    def rel(self) -> str:
        base = self.repo.strip("/")
        if base in ("", "."):
            return self.path
        return f"{base}/{self.path}"

    def as_candidate(self) -> dict[str, object]:
        """产出可直接 ``MatchCandidate`` 校验的字典，供 probe / 交接共用。"""
        return to_match_candidate(self).model_dump(exclude_none=True)


@dataclass(frozen=True)
class LocalizationResult:
    candidates: list[LocalizationHit] = field(default_factory=list)
    scopes: list[str] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)
    elapsed: float = 0.0
    stop_reason: str = "empty"
    index_state: str = "missing"
    reads: int = 0

    @property
    def located(self) -> bool:
        """只有路径词或注释命中不算已定位：必须有一行代码级证据。"""
        return any(hit.snippet and not hit.weak for hit in self.candidates)

    def as_dict(self) -> dict[str, object]:
        return {
            "candidates": [hit.as_candidate() for hit in self.candidates],
            "scopes": self.scopes,
            "alternatives": self.alternatives,
            "elapsedSeconds": round(self.elapsed, 3),
            "stopReason": self.stop_reason,
            "indexState": self.index_state,
            "reads": self.reads,
            "located": self.located,
        }


def to_match_candidate(
    raw: Union["LocalizationHit", MatchCandidate, Mapping[str, Any]],
) -> MatchCandidate:
    """localize / investigation / mark_handoff 共用的候选转换。

    保留物理仓、路径、真实来源、片段与行号。未验证线索不得当作已核实事实。
    """
    if isinstance(raw, MatchCandidate):
        return raw
    if isinstance(raw, LocalizationHit):
        payload: dict[str, Any] = {
            "repoPath": raw.repo or ".",
            "path": raw.path,
            "why": raw.why,
            "source": "localize",
        }
        if raw.snippet:
            payload["snippet"] = raw.snippet
        if raw.line is not None:
            payload["startLine"] = raw.line
            payload["endLine"] = raw.line
        return MatchCandidate.model_validate(payload)

    data = dict(raw)
    source = data.get("source")
    if isinstance(source, str) and source in _LOCALIZE_SOURCE_ALIASES:
        data["source"] = _LOCALIZE_SOURCE_ALIASES[source]
    elif source in (None, ""):
        # 缺省来源的定位字典按轻量定位处理，避免落到 heuristic 后丢失出处。
        data["source"] = "localize"
    if "line" in data and data.get("startLine") is None:
        line = data.pop("line")
        if line is not None:
            data["startLine"] = line
            data.setdefault("endLine", line)
    else:
        data.pop("line", None)
    return MatchCandidate.model_validate(data)


def handoff_fields_from_evidence(item: Mapping[str, Any] | None) -> dict[str, Any]:
    """把探测证据转成 DefectCodeMatch 可接受的交接字段。

    搜索范围进 ``searchedScopes``，不再塞进 ``openQuestions``。
    """
    evidence = item or {}
    update: dict[str, Any] = {}
    raw_candidates = evidence.get("candidates") or []
    if raw_candidates:
        update["candidates"] = [to_match_candidate(candidate) for candidate in raw_candidates]
    scopes = evidence.get("scopes")
    if scopes:
        update["searchedScopes"] = list(scopes)
    return update


def index_state(work_dir: str | Path, repo_roots: Sequence[RepoRoot]) -> str:
    """代码图索引是否可用：``ready`` / ``missing``。

    只读判定，不 init、不升级。索引是否**适用当前基线**由调用方在需要更严格的
    校验时用 ``repo_fingerprint`` 比对；这里保守地只看"有没有"。
    """
    bases = [Path(work_dir)] + [
        Path(work_dir) / (root.path or ".") for root in repo_roots if (root.path or ".") != "."
    ]
    return "ready" if any(has_codegraph_index(base) for base in bases) else "missing"


def localize_ticket(
    ticket: BatchTicket,
    *,
    work_dir: str | Path,
    repo_roots: Sequence[RepoRoot] = (),
    files_by_root: Optional[dict[str, list[str]]] = None,
    architecture: Optional[Architecture] = None,
    budget: LocalizeBudget = LocalizeBudget(),
    clock: Callable[[], float] = time.monotonic,
) -> LocalizationResult:
    """为单票给出有限候选。

    Args:
        files_by_root: 复用共享基线的文件表（任务 11）。缺省时现走一趟盘，
            但仍不建索引、不调模型。
        clock: 替身时钟，测试超时用。
    """
    started = clock()
    root = Path(work_dir)
    roots = list(repo_roots)
    table = files_by_root if files_by_root is not None else _walk(root, roots)
    index = index_state(root, roots)
    toks = _tokens(ticket)
    # 任务 02 的检索线索有出处，是"精确键"的首选来源；只在有来源时并进来。
    hinted = [str(hint.text) for hint in (getattr(ticket, "searchHints", None) or ())
              if getattr(hint, "text", None)]
    for hint in hinted:
        for piece in re.split(r"[\s,，、/|;；()（）:：]+", hint):
            piece = piece.strip()
            if len(piece) >= 2 and piece not in toks:
                toks.append(piece)
    scopes: list[str] = []
    alternatives: list[str] = []
    hits: dict[str, LocalizationHit] = {}
    reads = 0

    def expired() -> bool:
        return clock() - started >= budget.seconds

    def add(
        rel: str, why: str, *, snippet: Optional[str] = None,
        line: Optional[int] = None, weak: bool = False,
    ) -> None:
        existing = hits.get(rel)
        if existing is not None:
            # 文件名先命中、正文后命中：升级成代码级证据，别停在 path_only。
            stronger = bool(snippet) and (not existing.snippet or (existing.weak and not weak))
            if stronger:
                hits[rel] = replace(
                    existing,
                    snippet=snippet, line=line, weak=weak,
                    why="content" if why == "filename" else why,
                )
            return
        if len(hits) >= budget.max_candidates * 4:
            return
        repo = repo_of(rel, roots) or "."
        inner = rel[len(repo.strip("/")) + 1:] if repo not in ("", ".") and rel.startswith(repo + "/") else rel
        hits[rel] = LocalizationHit(
            repo=repo, path=inner, why=why, snippet=snippet, line=line, weak=weak,
        )

    def strong_count(target: dict[str, LocalizationHit]) -> int:
        return sum(1 for hit in target.values() if hit.snippet and not hit.weak)

    # 阶段一：精确键（文件名 / 目录名）——最便宜，先做。
    for rel in _iter_files(table):
        if expired():
            return _result(hits, scopes, alternatives, started, clock(), "timeout", index, reads)
        if _basename_hits(rel, toks):
            add(rel, "filename")
    scopes.append("filename")

    # 阶段二：入口（架构给出的 entryPoints）+ 精确键内容匹配。
    entries = {p.replace("\\", "/") for p in (architecture.entryPoints if architecture else [])}
    for rel in entries:
        if _basename_hits(rel, toks) or _dir_hits(rel, toks):
            add(rel, "entry")
    if entries:
        scopes.append("entry")

    read_budget_hit = False
    # 先读**文件名已命中**的那些：它们最可能给出代码级证据。否则在大仓里，
    # 40 次读预算会先被无关文件吃掉，明明有入口却停在 read_budget（L1 永远进不去）。
    ordered = list(hits) + [rel for rel in _iter_files(table) if rel not in hits]
    for rel in ordered:
        # 路径词命中不算数：继续找代码级证据，直到够数（多收几个留作竞争解释）
        # 或读完预算。
        if strong_count(hits) >= budget.max_candidates * 2:
            break
        if reads >= budget.max_reads:
            read_budget_hit = True
            break
        # 文件名已命中也要读正文：把 weak/path_only 升级成代码级证据。

        if expired():
            return _result(hits, scopes, alternatives, started, clock(), "timeout", index, reads)
        if _GENERATED.search(rel):
            continue
        snippet, line, weak = _content_hit(root, rel, toks, budget.max_file_bytes)
        reads += 1
        if snippet:
            add(rel, "content" if rel not in entries else "entry+content",
                snippet=snippet, line=line, weak=weak)
    scopes.append("content")

    # 阶段三：消费者与有限相邻引用——同目录、同名前缀，最多补 2 个。
    for rel in list(hits):
        if expired():
            return _result(hits, scopes, alternatives, started, clock(), "timeout", index, reads)
        for neighbour in _neighbours(rel, table, limit=2):
            if _basename_hits(neighbour, toks):
                add(neighbour, "neighbour")
    if hits:
        scopes.append("neighbour")

    ranked, overflow = _rank_business_first(hits, budget.max_candidates, entries=entries)
    strong = [hit for hit in ranked if hit.snippet and not hit.weak]
    stop = "found" if strong else "weak_only" if ranked else "empty"
    if stop != "found" and read_budget_hit:
        stop = "read_budget"
    # 被挤出的入口/低优先级命中进 alternatives，便于人工复核。
    rest = list(dict.fromkeys(
        [hit.rel for hit in overflow]
        + [hit.rel for hit in _rank(hits, budget.max_candidates * 2) if hit not in ranked]
    ))
    return LocalizationResult(
        candidates=ranked, scopes=list(scopes), alternatives=rest,
        elapsed=clock() - started, stop_reason=stop,
        index_state=index, reads=reads,
    )


def _result(
    hits: dict[str, LocalizationHit] | list[LocalizationHit],
    scopes: list[str],
    alternatives: list[str],
    started: float,
    stopped: float,
    stop_reason: str,
    index_state_value: str,
    reads: int,
) -> LocalizationResult:
    candidates = list(hits) if isinstance(hits, list) else _rank(hits, DEFAULT_MAX_CANDIDATES)
    return LocalizationResult(
        candidates=candidates,
        scopes=list(scopes),
        alternatives=list(alternatives),
        elapsed=stopped - started,
        stop_reason=stop_reason,
        index_state=index_state_value,
        reads=reads,
    )


def _rank(hits: dict[str, LocalizationHit], limit: int) -> list[LocalizationHit]:
    """排序：有片段 > 入口 > 文件名 > 相邻；同档按路径稳定排序。"""
    ranked, _overflow = _rank_business_first(hits, limit, entries=set())
    return ranked


def _is_entry_hit(hit: LocalizationHit, entries: set[str]) -> bool:
    if hit.why in {"entry", "entry+content"}:
        return True
    path = hit.path.replace("\\", "/").lstrip("./")
    rel = hit.rel.replace("\\", "/").lstrip("./")
    return path in entries or rel in entries


def _rank_business_first(
    hits: dict[str, LocalizationHit],
    limit: int,
    *,
    entries: set[str],
) -> tuple[list[LocalizationHit], list[LocalizationHit]]:
    """业务正文优先占满候选位；入口只作核实线索，有业务强证据时不占槽。

    返回 ``(主候选, 被挤出的入口/其余)``。无业务强证据时仍可回退到入口命中，
    避免把唯一线索整段丢掉。
    """
    weight = {"entry+content": 0, "content": 1, "entry": 2, "filename": 3, "neighbour": 4}

    def sort_key(hit: LocalizationHit) -> tuple:
        return (1 if hit.weak else 0, weight.get(hit.why, 9), hit.rel)

    business = sorted(
        (hit for hit in hits.values() if not _is_entry_hit(hit, entries)),
        key=sort_key,
    )
    entry_hits = sorted(
        (hit for hit in hits.values() if _is_entry_hit(hit, entries)),
        key=sort_key,
    )
    strong_business = [hit for hit in business if hit.snippet and not hit.weak]
    cap = max(0, limit)
    if strong_business:
        ranked = business[:cap]
        overflow = entry_hits + business[cap:]
    else:
        ranked = (business + entry_hits)[:cap]
        overflow = (business + entry_hits)[cap:]
    return ranked, overflow


def _iter_files(table: dict[str, list[str]]) -> Iterable[str]:
    for root_path, files in table.items():
        base = "" if (root_path or ".") in ("", ".") else root_path.strip("/") + "/"
        for rel in files:
            yield f"{base}{rel}".lstrip("/")


def _walk(root: Path, roots: Sequence[RepoRoot]) -> dict[str, list[str]]:
    from bugfix_platform.agents.cartographer.match import _walk_files

    if not roots:
        return {".": _walk_files(root)}
    return {
        (rr.path or "."): _walk_files(root / (rr.path or ".")) for rr in roots
    }


def _basename_hits(rel: str, toks: Sequence[str]) -> bool:
    """文件名命中。CJK 词也可能出现在目录名里，所以匹配整段相对路径。"""
    lowered = rel.lower()
    stem = Path(rel).stem.lower()
    for tok in toks:
        if not tok:
            continue
        needle = tok.lower()
        if _is_cjk(needle):
            if needle in lowered:
                return True
        elif needle in stem:
            return True
    return False


def _specific(needle: str, *, cjk: bool = False) -> bool:
    """够不够具体到能当定位证据。

    "加载"（两字）在几十个文件里都有，命中它不能声称找到位置；四字中文短语或
    四个字符以上的标识符才算。阈值是保守的——宁可判"没定位到"。
    """
    if cjk:
        return len(needle) >= 4
    return len(needle) >= 4 and not needle.isdigit()


def _is_cjk(text: str) -> bool:
    return any(ord(ch) > 0x2E80 for ch in text)


def _dir_hits(rel: str, toks: Sequence[str]) -> bool:
    parents = [p.lower() for p in Path(rel).parts[:-1]]
    return any(tok and tok.lower() in parent for tok in toks for parent in parents)


def _content_hit(
    root: Path, rel: str, toks: Sequence[str], max_bytes: int
) -> tuple[Optional[str], Optional[int], bool]:
    """内容命中：整词或标识符片段，返回 (单行片段, 行号, 是否弱证据)。"""
    path = root / rel
    try:
        if not path.is_file() or path.stat().st_size > max_bytes:
            return None, None, False
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, None, False
    words_needles = {tok.lower() for tok in toks if len(tok) >= 3 and not _is_cjk(tok)}
    cjk_needles = {tok for tok in toks if len(tok) >= 2 and _is_cjk(tok)}
    if not words_needles and not cjk_needles:
        return None, None, False
    for number, line in enumerate(text.splitlines(), start=1):
        lowered_line = line.lower()
        comment = _COMMENT.match(line.strip())
        for needle in cjk_needles:
            if needle in lowered_line:
                # 注释命中是弱证据；"加载""配置"这类泛词即使出现在代码里也不算定位。
                return line.strip()[:200], number, bool(comment) or not _specific(needle, cjk=True)
        if not any(needle in lowered_line for needle in words_needles):
            continue
        words = {w.lower() for w in _WORD.findall(line)}
        # 逐字符子串命中容易偶然（"route" 撞 "router" 的反向），至少要有整词或
        # 明显的标识符片段才算内容证据。
        for needle in words_needles:
            if needle in words or any(needle in word for word in words):
                return line.strip()[:200], number, bool(comment) or not _specific(needle)
    return None, None, False


def _neighbours(rel: str, table: dict[str, list[str]], *, limit: int) -> list[str]:
    directory = str(Path(rel).parent)
    siblings = [
        other for other in _iter_files(table)
        if other != rel and str(Path(other).parent) == directory
        and not _is_test_path(other) and not _GENERATED.search(other)
    ]
    return siblings[:limit]
