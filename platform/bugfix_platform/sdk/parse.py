from __future__ import annotations

import json
import re
from typing import Any, Optional

_JSON_FENCE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)


def message_text(message: Any) -> str:
    result = getattr(message, "result", None)
    if isinstance(result, str) and result.strip():
        return result
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    bits: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            bits.append(text)
        elif isinstance(block, dict) and isinstance(block.get("text"), str):
            bits.append(block["text"])
    return "\n".join(bits)


def cost_exhausted(message: Any) -> bool:
    return (getattr(message, "subtype", "") == "error_max_budget_usd"
            or getattr(message, "terminal_reason", "") == "max_budget_usd")


def budget_exhausted(message: Any) -> bool:
    return (cost_exhausted(message) or getattr(message, "subtype", "") == "error_max_turns"
            or getattr(message, "terminal_reason", "") == "max_turns")


def unsupported_schema(error: Exception) -> bool:
    """CLI 不认 ``output_format`` / ``--json-schema`` 时的报错特征。

    Agent-3 分析与改码两条路径都要判断，判据必须一致 —— 否则同一次升级会让
    一条路径回退、另一条直接失败。
    """
    message = str(error).lower()
    return any(label in message for label in ("output_format", "json-schema", "json schema")) and any(
        word in message for word in ("unsupported", "not supported", "unknown", "unexpected keyword", "invalid")
    )


def parse_json_payload(raw: Any) -> Optional[dict[str, Any]]:
    """Extract a JSON object from SDK structured_output, raw dict, or fenced text."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    m = _JSON_FENCE.search(text)
    if m:
        try:
            data = json.loads(m.group(1).strip())
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None
    return None
