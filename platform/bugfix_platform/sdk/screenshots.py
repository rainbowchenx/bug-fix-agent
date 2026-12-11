"""票面截图交给 Agent-2 / Agent-3 的模型读。

截图由 Agent-1 ``fetch-attachments`` 落在 ``work_dir/.bugfix-runs/attachments/``，
``attachmentRefs`` 是 work_dir 相对路径。界面文字、菜单路径、报错文案往往是工单里
最直接的搜索线索，所以两段都把截图交给模型。

模型能不能看图事先不知道（``BUGFIX_MODEL_MODALITIES`` 只是声明）：没声明就先给图，
网关报「不支持图像」时去图重跑，并按模型 + 网关指纹记住，本次运行内后续会话不再给图。
Agent-2 一组票共用一个会话，图像报错会让整组回退，所以只能浪费这一次。
"""

from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from typing import Any, Iterable, Mapping

__all__ = [
    "MAX_SCREENSHOTS_PER_TICKET",
    "drop_unread_clues",
    "images_allowed",
    "mark_text_only",
    "screenshot_ref",
    "ticket_screenshots",
]

MAX_SCREENSHOTS_PER_TICKET = 3
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
_MODEL_ENV = ("ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL", "OPENAI_MODEL", "OPENAI_BASE_URL")

_text_only: set[str] = set()
_lock = threading.Lock()


def _fingerprint() -> str:
    return hashlib.sha256("\0".join(os.environ.get(n) or "" for n in _MODEL_ENV).encode()).hexdigest()


def images_allowed() -> bool:
    declared = os.environ.get("BUGFIX_MODEL_MODALITIES")
    if declared is not None and declared.strip():
        if "image" not in {part.strip().lower() for part in declared.split(",")}:
            return False
    return _fingerprint() not in _text_only


def mark_text_only() -> bool:
    """记住当前模型不能看图；第一次标记返回 ``True``，调用方据此决定是否去图重跑。"""
    with _lock:
        key = _fingerprint()
        if key in _text_only:
            return False
        _text_only.add(key)
        return True


def ticket_screenshots(work_dir: str | Path, refs: Iterable[str] | None) -> list[str]:
    """本地确实存在的图片引用，最多 ``MAX_SCREENSHOTS_PER_TICKET`` 张；URL 和缺失文件不给。"""
    root = Path(work_dir)
    out: list[str] = []
    for ref in refs or ():
        if len(out) >= MAX_SCREENSHOTS_PER_TICKET:
            break
        if "://" in ref or Path(ref).suffix.lower() not in _IMAGE_SUFFIXES:
            continue
        if (root / ref).is_file():
            out.append(ref)
    return out


def screenshot_ref(work_dir: str | Path, file_path: str) -> str:
    """把 Read 的 ``file_path`` 归一成 work_dir 相对 POSIX 路径，和 ``attachmentRefs`` 可比。"""
    root = Path(work_dir).resolve()
    path = Path(file_path)
    if not path.is_absolute():
        path = root / path
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def drop_unread_clues(matches: list[Any], offered: Mapping[str, list[str]], read: set[str]) -> list[Any]:
    """一张截图都没读的票，模型报的截图线索不可信，清空。"""
    out = []
    for match in matches:
        clues = getattr(match, "screenshotClues", None)
        if clues and not read.intersection(offered.get(match.defectId, ())):
            match = match.model_copy(update={"screenshotClues": []})
        out.append(match)
    return out
