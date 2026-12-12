"""Agent-3 分析输出里引用 ID 的无歧义归一化。

只处理 ``relatedClaimIds`` / ``evidenceRefs`` / ``newEvidenceRefs``：
完整值先与已有 ID 精确匹配；单值转列表；逗号串仅在各段都能唯一匹配时拆开。
不碰 ``assumptions`` 等自然语言，也不静默删除未知引用。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

_REF_FIELDS = ("relatedClaimIds", "evidenceRefs", "newEvidenceRefs")


def normalize_id_list(value: Any, *, available: Collection[str]) -> list[str]:
    """把模型偶发的裸字符串 / 逗号串归一成 ID 列表。

    规则（按顺序）：
    1. 已是列表 → 逐项保留字符串（不再二次拆分列表元素里的逗号，除非该项整体不在
       available 且拆开后每段都唯一匹配）。
    2. 空串 / 空白 → ``[]``。
    3. 完整值精确命中 available → ``[完整值]``（路径里的逗号/空格因此得以保留）。
    4. 按 ``,`` 拆开后每段去空白都能唯一命中 available → 拆开。
    5. 否则原样包成单元素列表（交给后续契约报未知引用，禁止猜测）。
    """
    known = {str(item) for item in available}
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            out.extend(normalize_id_list(item, available=known))
        return out
    if not isinstance(value, str):
        return []
    text = value.strip()
    if not text:
        return []
    if text in known:
        return [text]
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
    """就地归一化引用字段，返回同一份 dict。"""
    root = data.get("rootCause")
    if not isinstance(root, dict):
        return data
    claim_ids = _claim_ids(root)
    evidence_ids = _evidence_aliases(data, upstream_ids)
    for claim in root.get("claims") or []:
        if not isinstance(claim, dict):
            continue
        if "evidenceRefs" in claim:
            claim["evidenceRefs"] = normalize_id_list(claim.get("evidenceRefs"), available=evidence_ids)
    for question in root.get("questions") or []:
        if not isinstance(question, dict):
            continue
        if "relatedClaimIds" in question:
            question["relatedClaimIds"] = normalize_id_list(
                question.get("relatedClaimIds"), available=claim_ids,
            )
        if "newEvidenceRefs" in question:
            question["newEvidenceRefs"] = normalize_id_list(
                question.get("newEvidenceRefs"), available=evidence_ids,
            )
    return data


def coerce_string_lists(node: Any, fields: Collection[str] = _REF_FIELDS) -> Any:
    """在 pydantic / 迭代之前，把指定字段的裸字符串收成单元素列表。"""
    if isinstance(node, list):
        return [coerce_string_lists(item, fields) for item in node]
    if not isinstance(node, dict):
        return node
    out = dict(node)
    for key, value in list(out.items()):
        if key in fields and isinstance(value, str):
            out[key] = [value] if value.strip() else []
        else:
            out[key] = coerce_string_lists(value, fields)
    return out
