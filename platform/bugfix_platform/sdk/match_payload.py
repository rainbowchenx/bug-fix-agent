"""Read the cartography response envelope and SDK tool observations."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

from bugfix_contracts.code_knowledge import CodeReference
from bugfix_platform.sdk.parse import ExtractedObject, extract_json_objects, recover_partial_object


def find_business_envelope(
    *,
    structured: Any,
    texts: list[str],
) -> tuple[Optional[dict[str, Any]], str]:
    """选业务信封：空对象/工具 JSON 不能挡住带调查字段的对象。

    多段均有业务对象时优先返回合并结果（S5）；仅一段时与旧行为一致。
    """
    envelopes = find_business_envelopes(structured=structured, texts=texts)
    if not envelopes:
        return None, "none"
    if len(envelopes) == 1:
        obj, ref = envelopes[0]
        return _strip_internal_keys(obj), ref
    merged, ref = merge_business_envelopes(envelopes)
    return merged, ref


def merged_matches_by_id(items: Any) -> dict[str, dict[str, Any]]:
    """同一信封内的重复票本地归并（保留原始顺序与下标由调用方记账）。"""
    out: dict[str, dict[str, Any]] = {}
    for item in items if isinstance(items, list) else []:
        defect_id = item.get("defectId") if isinstance(item, dict) else None
        if not isinstance(defect_id, str) or not defect_id:
            continue
        out[defect_id] = merge_match_items(out[defect_id], item) if defect_id in out else _strip_internal_keys(item)
    return out


def find_business_envelopes(
    *,
    structured: Any,
    texts: list[str],
) -> list[tuple[dict[str, Any], str]]:
    """枚举全部业务信封（完整 + 尾部局部），按出现顺序，跳过工具 JSON。"""
    scored: list[tuple[int, str, dict[str, Any]]] = []
    for obj, ref in _iter_candidate_objects(structured=structured, texts=texts):
        score = _envelope_score(obj)
        if score > 0:
            scored.append((score, ref, obj))
    return [(obj, ref) for _, ref, obj in scored]


def merge_business_envelopes(
    envelopes: list[tuple[dict[str, Any], str]],
) -> tuple[dict[str, Any], str]:
    """按票合并多段调查对象；同票后段字段逐项并入，不整段丢弃。

    共享顶层字段取首个非空；同票列表字段按元素并集（元素级校验留给领域归一化），
    类型错误的字段不挡住另一段的同名有效字段；处置冲突写成待定问题。
    """
    if not envelopes:
        return {}, "none"
    if len(envelopes) == 1:
        return envelopes[0]

    merged: dict[str, Any] = {}
    refs: list[str] = []
    matches_by_id: dict[str, dict[str, Any]] = {}
    match_order: list[str] = []

    for obj, ref in envelopes:
        refs.append(ref)
        clean_obj = _strip_internal_keys(obj)
        for key in ("architecture", "techStack", "conventions", "boundSkills", "secondaryHints", "partial"):
            if key in clean_obj and key not in merged and clean_obj.get(key) not in (None, {}, []):
                merged[key] = clean_obj[key]
        raw_matches = clean_obj.get("defectCodeMatches")
        if not isinstance(raw_matches, list):
            continue
        for item in raw_matches:
            if not isinstance(item, dict):
                continue
            defect_id = item.get("defectId")
            if not isinstance(defect_id, str) or not defect_id.strip():
                continue
            if defect_id not in matches_by_id:
                matches_by_id[defect_id] = _strip_internal_keys(item)
                match_order.append(defect_id)
            else:
                matches_by_id[defect_id] = merge_match_items(matches_by_id[defect_id], item)

    merged["defectCodeMatches"] = [matches_by_id[did] for did in match_order]
    return merged, "+".join(refs)


_CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}


def merge_match_items(first: dict[str, Any], later: dict[str, Any]) -> dict[str, Any]:
    """同票两段合并：列表求并集，置信取低，处置冲突转待定问题，其余标量先到先得。"""
    out = dict(first)
    for key, value in _strip_internal_keys(later).items():
        current = out.get(key)
        if key == "defectId" or value is None:
            continue
        if key != "confidence" and isinstance(value, list):
            out[key] = _union_list(current, value) if isinstance(current, list) else list(value)
        elif key == "confidence":
            # 非法类型（列表、对象）只作废这一个字段，不中断整票归并。
            new_rank, old_rank = _confidence_rank(value), _confidence_rank(current)
            if new_rank is None:
                continue
            if old_rank is None or new_rank < old_rank:
                out[key] = value
        elif key == "investigationDisposition":
            if current is None:
                out[key] = value
            elif current != value:
                out[key] = None
                questions = out.get("openQuestions") if isinstance(out.get("openQuestions"), list) else []
                out["openQuestions"] = _union_list(questions, [
                    f"Conflicting investigationDisposition across response segments: {current} vs {value}",
                ])
        elif current is None:
            out[key] = value
    return out


def _confidence_rank(value: Any) -> int | None:
    return _CONFIDENCE_RANK.get(value) if isinstance(value, str) else None


def _union_list(left: list[Any], right: list[Any]) -> list[Any]:
    """按键并集；同键对象互补缺失字段，同键但字段冲突（如同文件不同范围）两条都留。"""
    out = list(left)
    for item in right:
        key = _list_key(item)
        for index, existing in enumerate(out):
            if _list_key(existing) != key:
                continue
            if not (isinstance(existing, dict) and isinstance(item, dict)):
                break
            combined = fill_compatible(existing, item)
            if combined is not None:
                out[index] = combined
                break
        else:
            out.append(item)
    return out


def fill_compatible(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any] | None:
    """同键记录互补缺失字段；代码位置（行号、片段）矛盾时返回 None，两条都留。

    说明类文本不一致时保留先到的，不拆成两条。
    """
    out = dict(left)
    for key, value in right.items():
        current = out.get(key)
        if value is None or value == "" or value == [] or value == {}:
            continue
        if current is None or current == "" or current == [] or current == {}:
            out[key] = value
        elif isinstance(current, list) and isinstance(value, list):
            out[key] = _union_list(current, value)
        elif key in _LOCATION_KEYS and current != value:
            return None
    return out


_LOCATION_KEYS = frozenset({"startLine", "endLine", "line", "snippet", "excerpt", "contentDigest"})


def _list_key(item: Any) -> str:
    if isinstance(item, dict):
        if isinstance(item.get("path"), str):
            return "path:" + "|".join(str(item.get(k) or "") for k in ("repoPath", "path", "symbol"))
        if isinstance(item.get("claim"), str):
            return "claim:" + item["claim"].strip()
    if isinstance(item, str):
        return "str:" + item.strip()
    return json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)


def _strip_internal_keys(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if not str(key).startswith("_")}


def _iter_candidate_objects(
    *,
    structured: Any,
    texts: list[str],
) -> list[tuple[dict[str, Any], str]]:
    out: list[tuple[dict[str, Any], str]] = []
    if isinstance(structured, dict) and structured:
        out.append((structured, "structured_output"))
    elif structured is not None:
        for item in extract_json_objects(structured):
            out.append((_annotate_extracted(item), f"structured_output.{item.raw_ref}"))
    for index, text in enumerate(texts):
        extracted = extract_json_objects(text)
        if not extracted:
            partial = recover_partial_object(text)
            if partial is not None:
                extracted = [partial]
        for item in extracted:
            out.append((_annotate_extracted(item), f"texts[{index}].{item.raw_ref}"))
    return out


def _annotate_extracted(item: ExtractedObject) -> dict[str, Any]:
    payload = dict(item.value)
    if item.partial:
        payload["_partial"] = True
        if item.trailing_clue:
            payload["_trailingClue"] = item.trailing_clue
    return payload


def _envelope_score(obj: dict[str, Any]) -> int:
    if not isinstance(obj, dict) or not obj:
        return 0
    public = _strip_internal_keys(obj)
    if not public:
        return 0
    if public.get("type") == "tool_result" or set(public) <= {"ok", "content", "type"}:
        return 0
    score = 0
    matches = public.get("defectCodeMatches")
    if isinstance(matches, list):
        score += 10 + sum(1 for item in matches if isinstance(item, dict) and item.get("defectId"))
    elif "defectCodeMatches" in public:
        score += 1
    for key in ("architecture", "techStack", "conventions", "boundSkills", "partial"):
        if key in public:
            score += 2
    # Agent3 分析信封：有 rootCause / localization 也算业务对象。
    for key in ("rootCause", "localization", "proposedFix", "outcome"):
        if key in public:
            score += 2
    return score


def apply_tool_observation(
    pending: dict[str, str],
    observed: list[str],
    block: Any,
    work_dir: str,
) -> None:
    """仅在成功 ToolResult 后记录规范化观察范围。"""
    name = getattr(block, "name", None) or (block.get("name") if isinstance(block, dict) else None)
    params = getattr(block, "input", None) or (block.get("input") if isinstance(block, dict) else {}) or {}
    tool_id = getattr(block, "id", None) or (block.get("id") if isinstance(block, dict) else None)
    use_id = getattr(block, "tool_use_id", None) or (block.get("tool_use_id") if isinstance(block, dict) else None)
    if name in {"Read", "Grep", "Glob"} and tool_id:
        ref = params.get("file_path") or params.get("path")
        if isinstance(ref, str) and ref.strip():
            pending[str(tool_id)] = repo_relative_path(work_dir, ref) or ""
        return
    if not use_id:
        return
    key = str(use_id)
    if key not in pending:
        return
    is_error = bool(getattr(block, "is_error", False) or (block.get("is_error") if isinstance(block, dict) else False))
    content = getattr(block, "content", None) if not isinstance(block, dict) else block.get("content")
    rel = pending.pop(key)
    if not is_error and content and rel:
        observed.append(rel)


def repo_relative_path(work_dir: str, raw: str) -> str | None:
    """返回仓内相对路径；越界路径返回 None，不得折叠成仓内同名路径。"""
    root = Path(work_dir).resolve()
    path = Path(raw)
    if not path.is_absolute():
        path = root / path
    try:
        rel = path.resolve().relative_to(root)
    except ValueError:
        return None
    return normalize_observed_path(str(rel))


def normalize_observed_path(path: str) -> str:
    return str(path or "").replace("\\", "/").lstrip("./")


def verify_code_reference(
    root: Path, ref: CodeReference, *, heads: dict[str, str] | None = None,
) -> CodeReference | None:
    """Return the quotation with its actual file digest after checking live source."""
    if not ref.snippet:
        return None
    path = _safe_repo_file(root, ref.repoId, ref.path)
    if path is None:
        return None
    try:
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if _quoted(ref.snippet, content) and _version_matches(ref, digest, heads or {}, root=root):
            start, end = _quote_lines(ref, content)
            return ref.model_copy(update={"contentDigest": digest, "startLine": start, "endLine": end})
    except OSError:
        pass
    return None


def reference_evidence_id(defect_id: str, ref: CodeReference) -> str:
    parts = [defect_id, ref.repoId, ref.path, ref.contentDigest, ref.startLine,
             (ref.snippet or "").replace("\r\n", "\n")]
    digest = hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()
    return f"a2:{digest[:24]}"


def _quote_lines(ref: CodeReference, content: bytes) -> tuple[int | None, int | None]:
    """Only deduplicate Read when the actual full source lines are known."""
    lines = content.decode("utf-8", errors="replace").splitlines()
    quote = (ref.snippet or "").splitlines()
    if not quote:
        return None, None
    starts = (idx + 1 for idx, line in enumerate(lines)
              if line == quote[0] and lines[idx:idx + len(quote)] == quote)
    first = next(starts, None)
    if first is None:
        return None, None
    if first != ref.startLine:
        second = next(starts, None)
        if second is not None:
            if ref.startLine == second or ref.startLine in starts:
                first = ref.startLine
            else:
                return None, None
    return first, first + len(quote) - 1


def _quoted(snippet: str, content: bytes) -> bool:
    """多行引文按换行归一化比对。

    模型抄的是 ``\\n``，而 Windows 仓里的文件是 ``\\r\\n``，逐字比对会让所有
    多行引用失败（单行 snippet 不受影响）。摘要仍然按原始字节算，只放宽比对。
    """
    text = content.decode("utf-8", errors="replace")
    if snippet in text:
        return True
    return snippet.replace("\r\n", "\n") in text.replace("\r\n", "\n")


def _safe_repo_file(root: Path, repo_id: str, rel: str) -> Path | None:
    base = root if repo_id in {".", ""} else (root / str(repo_id)).resolve()
    if repo_id not in {".", ""}:
        try:
            base.relative_to(root)
        except ValueError:
            return None
    try:
        candidate = (base / rel).resolve()
        candidate.relative_to(base)
    except (OSError, ValueError):
        return None
    if not candidate.is_file():
        return None
    return candidate


def _version_matches(
    ref: CodeReference,
    digest: str,
    heads: dict[str, str],
    *,
    root: Path,
) -> bool:
    if ref.revision:
        repo_key = "." if ref.repoId in {".", ""} else normalize_observed_path(ref.repoId)
        expected = heads.get(repo_key)
        if expected is None:
            repo_base = root if repo_key == "." else (root / repo_key)
            expected = git_head(repo_base)
        if expected is None or ref.revision != expected:
            return False
    if ref.contentDigest:
        declared = str(ref.contentDigest)
        if declared not in {digest, digest[: len(declared)]}:
            return False
    return True


def git_head(start: Path) -> str | None:
    cur = start
    for _ in range(8):
        git = cur / ".git" / "HEAD"
        if git.is_file():
            text = git.read_text(encoding="utf-8").strip()
            if text.startswith("ref:"):
                ref = cur / ".git" / text.split(":", 1)[1].strip()
                if ref.is_file():
                    return ref.read_text(encoding="utf-8").strip()[:40]
                return text
            return text[:40]
        if cur.parent == cur:
            break
        cur = cur.parent
    return None
