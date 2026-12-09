from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Optional

_JSON_FENCE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)
_BUDGET_SUBTYPES = frozenset({"error_max_turns", "error_max_budget_usd"})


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


def budget_exhausted(message: Any) -> bool:
    subtype = str(getattr(message, "subtype", "") or "")
    terminal = str(getattr(message, "terminal_reason", "") or "")
    return subtype in _BUDGET_SUBTYPES or terminal in {"max_turns", "max_budget_usd"}


@dataclass(frozen=True)
class ExtractedObject:
    """一次局部提取：完整对象或尾部截断后仍可归属的字段。"""

    value: dict[str, Any]
    raw_ref: str
    partial: bool = False
    trailing_clue: str | None = None


def parse_json_payload(raw: Any) -> Optional[dict[str, Any]]:
    """Extract a JSON object from SDK structured_output, raw dict, or fenced text."""
    if isinstance(raw, dict):
        return raw
    objects = extract_json_objects(raw)
    if objects:
        return objects[0].value
    return None


def extract_json_objects(raw: Any) -> list[ExtractedObject]:
    """枚举文本中全部完整 JSON 对象，并在末尾尝试一次局部恢复。

    工具 JSON、前缀散文、围栏与多对象并存时均保留可归属片段；尾部不完整
    对象只带走已闭合的顶层字段，并记下 trailing_clue。
    """
    if isinstance(raw, dict):
        return [ExtractedObject(raw, "dict")] if raw else []
    if not isinstance(raw, str) or not raw.strip():
        return []
    text = raw.strip()
    found: list[ExtractedObject] = []
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return [ExtractedObject(data, "root")]
        if isinstance(data, list):
            for index, item in enumerate(data):
                if isinstance(item, dict):
                    found.append(ExtractedObject(item, f"root[{index}]"))
            return found
    except json.JSONDecodeError:
        pass

    for fence_index, fence in enumerate(_JSON_FENCE.finditer(text)):
        body = fence.group(1).strip()
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            found.extend(_scan_text_objects(body, f"fence[{fence_index}]"))
            continue
        if isinstance(data, dict):
            found.append(ExtractedObject(data, f"fence[{fence_index}]"))
        elif isinstance(data, list):
            for index, item in enumerate(data):
                if isinstance(item, dict):
                    found.append(ExtractedObject(item, f"fence[{fence_index}][{index}]"))

    found.extend(_scan_text_objects(text, ""))
    # 去重：同一字节内容只留首次出现（保留出处）。
    deduped: list[ExtractedObject] = []
    seen: set[str] = set()
    for item in found:
        key = json.dumps(item.value, sort_keys=True, ensure_ascii=False)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)

    if not deduped:
        partial = recover_partial_object(text)
        if partial is not None:
            deduped.append(partial)
    else:
        # 完整对象之后若仍有半截尾巴，追加一次局部恢复。
        last_end = text.rfind("}")
        if last_end >= 0 and last_end + 1 < len(text):
            tail = text[last_end + 1 :]
            if "{" in tail:
                partial = recover_partial_object(tail)
                if partial is not None:
                    deduped.append(partial)
        elif text.rstrip()[-1:] != "}":
            # 全文未闭合：scanner 可能已跳过半截；再试局部恢复。
            if not any(not item.partial for item in deduped) or text.count("{") > text.count("}"):
                partial = recover_partial_object(text)
                if partial is not None and json.dumps(partial.value, sort_keys=True) not in seen:
                    deduped.append(partial)
    return deduped


def recover_partial_object(text: str) -> ExtractedObject | None:
    """从截断 JSON 中抢救已闭合的顶层字段；不伪造缺失值。"""
    if not isinstance(text, str):
        return None
    start = text.find("{")
    if start < 0:
        return None
    body = text[start:]
    fields, clue = _parse_complete_top_level_fields(body)
    if not fields:
        return None
    return ExtractedObject(fields, "partial", partial=True, trailing_clue=clue or None)


def _ref(prefix: str, tail: str) -> str:
    """出处前缀为空时不留裸点：``objects[1]`` 而不是 ``.objects[1]``。"""
    return f"{prefix}.{tail}" if prefix else tail


def _scan_text_objects(text: str, prefix: str) -> list[ExtractedObject]:
    found: list[ExtractedObject] = []
    start = 0
    n = len(text)
    ordinal = 0
    while start < n:
        i = text.find("{", start)
        if i < 0:
            break
        chunk, nxt = _scan_json_object(text, i)
        if chunk is None:
            # 未闭合对象：局部恢复后停止。继续扫描会把内部已闭合的
            # rootCause/localization 误当成独立顶层对象（T04）。
            partial = recover_partial_object(text[i:])
            if partial is not None:
                found.append(ExtractedObject(
                    partial.value,
                    _ref(prefix, f"partial[{ordinal}]"),
                    partial=True,
                    trailing_clue=partial.trailing_clue,
                ))
            break
        try:
            data = json.loads(chunk)
        except json.JSONDecodeError:
            start = i + 1
            continue
        if isinstance(data, dict):
            found.append(ExtractedObject(data, _ref(prefix, f"objects[{ordinal}]")))
            ordinal += 1
        start = nxt
    return found


def _scan_json_object(text: str, start: int) -> tuple[Optional[str], int]:
    """扫描一个 JSON 对象；字符串内花括号不计深度。失败时前进一格。"""
    if start >= len(text) or text[start] != "{":
        return None, start + 1
    depth = 0
    in_str = False
    escape = False
    i = start
    while i < len(text):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1], i + 1
        i += 1
    return None, start + 1


def _parse_complete_top_level_fields(body: str) -> tuple[dict[str, Any], str]:
    """解析 ``{ "a": ..., "b": ...`` 中已完整的顶层键；返回字段与未消费尾巴。"""
    if not body.startswith("{"):
        return {}, body
    i = 1
    n = len(body)
    out: dict[str, Any] = {}
    while i < n:
        while i < n and body[i] in " \t\r\n,":
            i += 1
        if i >= n:
            return out, ""
        if body[i] == "}":
            return out, body[i + 1 :]
        if body[i] != '"':
            return out, body[i:]
        key, i = _read_json_string(body, i)
        if key is None:
            return out, body[i:]
        while i < n and body[i] in " \t\r\n":
            i += 1
        if i >= n or body[i] != ":":
            return out, body[i:]
        i += 1
        while i < n and body[i] in " \t\r\n":
            i += 1
        if i >= n:
            return out, ""
        value, nxt, clue = _read_json_value(body, i)
        if value is _INCOMPLETE:
            return out, clue or body[i:]
        out[key] = value
        if clue:
            return out, clue
        i = nxt
    return out, ""


_INCOMPLETE = object()


def _read_json_string(text: str, start: int) -> tuple[str | None, int]:
    if start >= len(text) or text[start] != '"':
        return None, start
    i = start + 1
    escape = False
    while i < len(text):
        ch = text[i]
        if escape:
            escape = False
        elif ch == "\\":
            escape = True
        elif ch == '"':
            try:
                return json.loads(text[start : i + 1]), i + 1
            except json.JSONDecodeError:
                return None, start
        i += 1
    return None, start


def _read_json_value(text: str, start: int) -> tuple[Any, int, str]:
    """返回 ``(value, next_index, trailing_clue)``；不完整时 value 为 ``_INCOMPLETE``。"""
    if start >= len(text):
        return _INCOMPLETE, start, ""
    ch = text[start]
    if ch == '"':
        value, nxt = _read_json_string(text, start)
        if value is None:
            return _INCOMPLETE, start, text[start:]
        return value, nxt, ""
    if ch == "{":
        chunk, nxt = _scan_json_object(text, start)
        if chunk is not None:
            try:
                return json.loads(chunk), nxt, ""
            except json.JSONDecodeError:
                return _INCOMPLETE, start, text[start:]
        # 对象未闭合：抢救内部已完整字段，并把未闭合尾巴作为 clue。
        nested, clue = _parse_complete_top_level_fields(text[start:])
        if nested:
            return nested, len(text), clue
        return _INCOMPLETE, start, clue or text[start:]
    if ch == "[":
        chunk, nxt = _scan_json_array(text, start)
        if chunk is not None:
            try:
                return json.loads(chunk), nxt, ""
            except json.JSONDecodeError:
                return _INCOMPLETE, start, text[start:]
        elements, consumed, clue = _parse_complete_array_elements(text, start)
        if elements:
            return elements, consumed, clue
        return _INCOMPLETE, start, clue or text[start:]
    for literal, parsed in (("true", True), ("false", False), ("null", None)):
        if text.startswith(literal, start):
            end = start + len(literal)
            if end == len(text) or text[end] in " \t\r\n,}]":
                return parsed, end, ""
    if ch in "-0123456789":
        i = start + 1
        while i < len(text) and text[i] in "0123456789.eE+-":
            i += 1
        try:
            return json.loads(text[start:i]), i, ""
        except json.JSONDecodeError:
            return _INCOMPLETE, start, text[start:]
    return _INCOMPLETE, start, text[start:]


def _parse_complete_array_elements(text: str, start: int) -> tuple[list[Any], int, str]:
    """从未闭合数组中取出已完整的元素。"""
    if start >= len(text) or text[start] != "[":
        return [], start, ""
    i = start + 1
    n = len(text)
    out: list[Any] = []
    while i < n:
        while i < n and text[i] in " \t\r\n,":
            i += 1
        if i >= n or text[i] == "]":
            return out, i + 1 if i < n else i, ""
        value, nxt, clue = _read_json_value(text, i)
        if value is _INCOMPLETE:
            return out, i, clue or text[i:]
        out.append(value)
        if clue:
            return out, nxt, clue
        i = nxt
    return out, i, ""


def _scan_json_array(text: str, start: int) -> tuple[Optional[str], int]:
    if start >= len(text) or text[start] != "[":
        return None, start + 1
    depth = 0
    in_str = False
    escape = False
    i = start
    while i < len(text):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return text[start : i + 1], i + 1
        i += 1
    return None, start + 1
