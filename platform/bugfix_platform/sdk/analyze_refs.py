"""Agent-3 分析输出里引用 ID 的无歧义归一化。

只处理 ``relatedClaimIds`` / ``evidenceRefs`` / ``newEvidenceRefs``：
完整值先与已有 ID 精确匹配；单值转列表；标签串、逗号串仅在各段都能唯一匹配时拆开。
不碰 ``assumptions`` 等自然语言，也不静默删除未知引用。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from copy import deepcopy
from typing import Any

_TAGGED_IDS = re.compile(r"(?:<item>[^<>]+</item>\s*)+")


def normalize_id_list(value: Any, *, available: Collection[str]) -> list[str]:
    """把模型偶发的裸字符串 / 逗号串归一成 ID 列表。

    规则（按顺序）：
    1. 已是列表 → 逐项保留字符串（不再二次拆分列表元素里的逗号，除非该项整体不在
       available 且拆开后每段都唯一匹配）。
    2. 空串 / 空白 → ``[]``。
    3. 完整值精确命中 available → ``[完整值]``（路径里的逗号/空格因此得以保留）。
    4. 完整的 ``<item>`` 序列或逗号串仅在每项都能命中 available 时拆开。
    5. 否则原样包成单元素列表（交给后续契约报未知引用，禁止猜测）。
    """
    known = {str(item) for item in available}
    if isinstance(value, list):
        if not all(isinstance(item, str) for item in value):
            raise ValueError("expected a flat array of string references")
        out: list[str] = []
        for item in value:
            out.extend(normalize_id_list(item, available=known))
        return out
    if not isinstance(value, str):
        raise ValueError("expected string or array of string references")
    text = value.strip()
    if not text:
        return []
    if text in known:
        return [text]
    # Some structured responses wrap an entire array in a single string.
    # A malformed or partly unknown sequence must remain visible to validation.
    if _TAGGED_IDS.fullmatch(text):
        ids = [part.strip() for part in re.findall(r"<item>([^<>]+)</item>", text)]
        return ids if all(part and part in known for part in ids) else [text]
    parts = [part.strip() for part in text.split(",")]
    if len(parts) > 1 and all(part and part in known for part in parts):
        return parts
    return [text]


def _claim_ids(root: Mapping[str, Any]) -> set[str]:
    return {
        str(claim.get("claimId"))
        for claim in (root.get("claims") or [])
        if isinstance(claim, Mapping) and claim.get("claimId")
    }


def _evidence_aliases(data: Mapping[str, Any], upstream_ids: Collection[str] = ()) -> set[str]:
    candidates = (data.get("localization") or {}).get("candidates") or []
    if not isinstance(candidates, list):
        candidates = []
    aliases = {f"candidate:{i}" for i in range(1, len(candidates) + 1)}
    aliases.update(str(item) for item in upstream_ids)
    for candidate in candidates:
        if isinstance(candidate, Mapping) and candidate.get("path"):
            aliases.add(str(candidate["path"]))
        if isinstance(candidate, Mapping) and candidate.get("evidenceId"):
            aliases.add(str(candidate["evidenceId"]))
    return aliases


def normalize_analysis_refs(
    data: dict[str, Any],
    *,
    upstream_ids: Collection[str] = (),
) -> dict[str, Any]:
    """Normalize a copy so feedback and archives retain the original response."""
    data = deepcopy(data)
    root = data.get("rootCause")
    if not isinstance(root, dict):
        return data
    for name in ("claims", "questions"):
        if root.get(name) is not None and not isinstance(root[name], list):
            raise ValueError(f"rootCause.{name}: expected array")
    claim_ids = _claim_ids(root)
    evidence_ids = _evidence_aliases(data, upstream_ids)
    for group, fields in (("claims", ("evidenceRefs",)), ("questions", ("relatedClaimIds", "newEvidenceRefs"))):
        for index, item in enumerate(root.get(group) or []):
            if not isinstance(item, dict):
                raise ValueError(f"rootCause.{group}[{index}]: expected object")
            for name in fields:
                if name not in item:
                    continue
                available = claim_ids if name == "relatedClaimIds" else evidence_ids
                try:
                    item[name] = normalize_id_list(item[name], available=available)
                except ValueError as err:
                    raise ValueError(f"rootCause.{group}[{index}].{name}: {err}") from err
    return data
