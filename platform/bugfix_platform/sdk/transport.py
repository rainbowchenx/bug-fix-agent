"""Claude Agent SDK 传输层的本地闸门：读端缓冲。

``claude_agent_sdk`` 逐行读 CLI stdout 的 NDJSON，单行上限默认 1 MB
（``_internal/transport/subprocess_cli.py`` 的 ``_DEFAULT_MAX_BUFFER_SIZE``）。
一条带 base64 截图的 ``tool_result`` 就能超：实测 Claude Code 2.1.332 读一张
4.88 MB 截图会吐出 1.17 MB 的一行，超限即抛 ``SDKJSONDecodeError``、整个会话作废
（见 ``docs/field-eval/company-pilot/2026-12-11-hitoolsdelivery-run-findings.md`` ①）。

老 SDK 不认 ``max_buffer_size`` 时必须**安静地不加**：``cartography.py`` /
``analyze.py`` 的 ``TypeError`` 兜底阶梯会先丢 ``resume`` / ``hooks``，再丢
``can_use_tool``，把保护一起降级掉 —— 比崩溃更糟。所以这里按签名判断，不靠异常。
"""

from __future__ import annotations

import os
import re
from inspect import signature
from typing import Any

__all__ = [
    "MAX_BUFFER_BYTES",
    "buffer_options",
    "classify_transport_error",
    "resolve_max_buffer_bytes",
    "transport_error_detail",
    "with_transport_options",
]

# 网关整体 body 硬上限实测 9.844 MB 通过 / 13.006 MB 413（同一份文档的附录 A）。
# 取 16 MB：给实测 1.17 MB 的行留 14 倍余量，同时不小于网关上限 —— 超限时表现为
# 可分类的 400/413，而不是本地 decode 崩溃这种无法归因的失败。
MAX_BUFFER_BYTES = 16 * 1024 * 1024
_ENV = "BUGFIX_SDK_MAX_BUFFER_BYTES"


def resolve_max_buffer_bytes() -> int:
    """``BUGFIX_SDK_MAX_BUFFER_BYTES`` 覆盖默认值；非正整数一律回落默认值。"""
    raw = (os.environ.get(_ENV) or "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            return MAX_BUFFER_BYTES
        if value > 0:
            return value
    return MAX_BUFFER_BYTES


def buffer_options(options_type: Any) -> dict[str, int]:
    """``options_type`` 认 ``max_buffer_size`` 才返回，否则 ``{}``。

    只认显式声明的字段：带 ``**kwargs`` 的类型会把未知项吞掉或转给 CLI，
    不能当作「支持」。
    """
    try:
        params = signature(options_type).parameters
    except (TypeError, ValueError):
        return {}
    if "max_buffer_size" not in params:
        return {}
    return {"max_buffer_size": resolve_max_buffer_bytes()}


def with_transport_options(kwargs: dict[str, Any], options_type: Any) -> dict[str, Any]:
    """给 ``ClaudeAgentOptions`` 的 kwargs 补传输层项；调用方显式写了的项不动。"""
    for key, value in buffer_options(options_type).items():
        kwargs.setdefault(key, value)
    return kwargs


# 四类失败签名的归属各不相同：前两类是平台自己的进程（读端缓冲 / 网关应用层的
# 文本限额），后两类是上游整体限额与模型上下文。归类只影响报告怎么写，不改控制流。
_SIGNATURES = (
    ("stdout_buffer", ("exceeded maximum buffer size",)),
    ("body_text", ("request body so large",)),
    ("body_total", ("payload too large",)),
    ("context_limit", ("exceeds the context limit",)),
)


def classify_transport_error(message: str) -> str | None:
    """把 SDK / 网关的失败文本归类；不是传输层问题就返回 ``None``。"""
    text = (message or "").lower()
    for kind, needles in _SIGNATURES:
        if any(needle in text for needle in needles):
            return kind
    # 413 裸数字容易误报（行号、错误码），只在同时提到 payload 时才认。
    if "payload" in text and re.search(r"\b413\b", text):
        return "body_total"
    return None


def transport_error_detail(message: str) -> str | None:
    """带稳定标签的 detail，供报告与重试策略使用；不是传输层问题返回 ``None``。"""
    kind = classify_transport_error(message)
    return f"transport[{kind}]: {message}" if kind else None
