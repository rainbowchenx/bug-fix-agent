"""凭据判定：Anthropic 原生变量与平台注入的 OpenAI 变量同等对待。

Agent-2/3 的 ``sdk`` 模式与「有没有凭据」绑在一起。之前只看
``ANTHROPIC_API_KEY``，而 ``.env.example`` 自己推荐的网关配法
（DeepSeek 等 Anthropic 兼容网关）用的是 ``ANTHROPIC_AUTH_TOKEN`` ——
那种部署会静默退化成 heuristic，产物里还写着「heuristic mode」。

现在又多一条路径：Nexas OS 的 LangGraph 执行器注入的是
``OPENAI_API_KEY``（见 :mod:`bugfix_platform.sdk.model_env`）。有它同样
算「有凭据」，因为运行时会映射成 ``ANTHROPIC_AUTH_TOKEN``。

判定口径：非空即算。空串（``.env`` 里留 ``KEY=`` 的占位）不算。
"""

from __future__ import annotations

import hashlib
import os
from typing import Any, AsyncIterator

__all__ = [
    "CREDENTIAL_ENV_NAMES",
    "PLATFORM_CREDENTIAL_ENV_NAME",
    "AuthenticationRejected",
    "credentials_env_name",
    "guard_auth",
    "has_credentials",
]

# 顺序即优先级：只有用来写诊断信息，不影响判定结果。
CREDENTIAL_ENV_NAMES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

# 平台注入的变量名。单独列出，好让诊断信息说清楚凭据是从哪来的。
PLATFORM_CREDENTIAL_ENV_NAME = "OPENAI_API_KEY"


def credentials_env_name() -> str | None:
    """返回第一个非空凭据变量名；都没有则 ``None``。"""
    for name in (*CREDENTIAL_ENV_NAMES, PLATFORM_CREDENTIAL_ENV_NAME):
        if (os.environ.get(name) or "").strip():
            return name
    return None


def has_credentials() -> bool:
    """有没有可用于 SDK 的凭据。"""
    return credentials_env_name() is not None


class AuthenticationRejected(RuntimeError):
    """模型网关拒绝了凭据（HTTP 401 / 403）。"""


# 被拒过的凭据指纹（凭据 + 网关地址）。换了凭据指纹就变，会重新尝试。
_rejected: dict[str, int] = {}


def _fingerprint() -> str:
    names = (*CREDENTIAL_ENV_NAMES, PLATFORM_CREDENTIAL_ENV_NAME, "ANTHROPIC_BASE_URL")
    return hashlib.sha256("\0".join(os.environ.get(n) or "" for n in names).encode()).hexdigest()


def _rejected_status(message: Any) -> int | None:
    if type(message).__name__ != "SystemMessage" or getattr(message, "subtype", None) != "api_retry":
        return None
    data = getattr(message, "data", None) or {}
    status = data.get("error_status")
    if status in (401, 403) or data.get("error") == "authentication_failed":
        return status if isinstance(status, int) else 401
    return None


def _rejection_text(status: int) -> str:
    return (
        f"model API rejected the credentials (HTTP {status}); "
        "check ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN and ANTHROPIC_BASE_URL"
    )


async def guard_auth(stream: Any) -> AsyncIterator[Any]:
    """转发 SDK 消息流；凭据被拒时立即中止。

    Claude Code CLI 把 401 / 403 当成可重试错误，退避重试 10 次（约 3 分钟）才报错，
    整批票会逐张空等。首次 ``api_retry`` 就带出状态码，在这里截断；同一进程里
    同一份凭据的后续会话直接失败，不再启动 CLI。
    """
    aclose = getattr(stream, "aclose", None)
    try:
        if (earlier := _rejected.get(_fingerprint())) is not None:
            raise AuthenticationRejected(
                _rejection_text(earlier) + "; rejected earlier in this run, session not started"
            )
        async for message in stream:
            status = _rejected_status(message)
            if status is not None:
                _rejected[_fingerprint()] = status
                raise AuthenticationRejected(_rejection_text(status))
            yield message
    finally:
        if aclose is not None:
            await aclose()