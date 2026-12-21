"""读回 ``system_prompt`` 选项的正文。

``bugfix_platform.sdk.transport.system_prompt_option`` 默认把 prompt 落盘成
``--system-prompt-file``（Windows ``CreateProcess`` 命令行上限 32,767 码元，超限
报 WinError 206 却被 SDK 误报成「找不到 CLI」），所以断言前要先把文件读回来。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__all__ = ["prompt_text"]


def prompt_text(value: Any) -> str:
    """``ClaudeAgentOptions.system_prompt`` 的正文，不论内联还是走文件。"""
    if isinstance(value, dict):
        return Path(value["path"]).read_text(encoding="utf-8")
    return value or ""
