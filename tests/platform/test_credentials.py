"""凭据判定：API key 与 bearer token 同等对待。

`.env.example` 自己推荐的网关配法用的是 `ANTHROPIC_AUTH_TOKEN`；只认
`ANTHROPIC_API_KEY` 会让这种部署静默退化成 heuristic，还对外说「heuristic mode」。
"""

from __future__ import annotations

import pytest

from bugfix_platform.sdk.analyze import analyze_mode_from_env
from bugfix_platform.sdk.cartography import cartography_mode_from_env
from bugfix_platform.sdk.credentials import credentials_env_name, has_credentials

_KEYS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "OPENAI_API_KEY",
    "BUGFIX_CARTOGRAPHY_MODE",
    "BUGFIX_ANALYZE_MODE",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize(
    "env, expected",
    [
        ({}, None),
        ({"ANTHROPIC_API_KEY": "sk-x"}, "ANTHROPIC_API_KEY"),
        ({"ANTHROPIC_AUTH_TOKEN": "bearer-x"}, "ANTHROPIC_AUTH_TOKEN"),
        ({"ANTHROPIC_API_KEY": "a", "ANTHROPIC_AUTH_TOKEN": "b"}, "ANTHROPIC_API_KEY"),
        # `.env` 里留 `KEY=` 的空占位不算凭据
        ({"ANTHROPIC_API_KEY": "   "}, None),
        # 平台注入的 OpenAI 变量同样算凭据（运行时会映射成 ANTHROPIC_AUTH_TOKEN）
        ({"OPENAI_API_KEY": "sk-platform"}, "OPENAI_API_KEY"),
        # 原生 Anthropic 优先于平台注入
        ({"OPENAI_API_KEY": "sk-p", "ANTHROPIC_AUTH_TOKEN": "bearer-n"}, "ANTHROPIC_AUTH_TOKEN"),
    ],
)
def test_credentials_env_name(monkeypatch, env, expected):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert credentials_env_name() == expected
    assert has_credentials() is (expected is not None)


@pytest.mark.parametrize(
    "name", ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY"]
)
def test_sdk_with_any_credential(monkeypatch, name):
    monkeypatch.setenv(name, "x")
    assert cartography_mode_from_env(None) == "sdk"
    assert analyze_mode_from_env(None) == "sdk"


def test_whitespace_is_not_a_credential(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "  ")
    assert not has_credentials()
    assert cartography_mode_from_env(None) == "sdk"
    assert analyze_mode_from_env(None) == "sdk"


def test_explicit_mode_beats_credentials(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
    assert cartography_mode_from_env("heuristic") == "heuristic"
    assert analyze_mode_from_env("heuristic") == "heuristic"


class SystemMessage:
    def __init__(self, subtype: str, data: dict) -> None:
        self.subtype = subtype
        self.data = data


def _retry(status: int) -> SystemMessage:
    return SystemMessage("api_retry", {"attempt": 1, "max_retries": 10, "error_status": status})


@pytest.fixture
def rejected(monkeypatch):
    from bugfix_platform.sdk import credentials

    monkeypatch.setattr(credentials, "_rejected", {})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-bad")


def _drain(stream) -> list:
    import anyio

    from bugfix_platform.sdk.credentials import guard_auth

    seen: list = []

    async def run() -> None:
        async for message in guard_auth(stream):
            seen.append(message)

    anyio.run(run)
    return seen


def test_rejected_credentials_stop_at_the_first_retry(rejected):
    from bugfix_platform.sdk.credentials import AuthenticationRejected

    pulled = []
    closed = []

    async def stream():
        try:
            for message in ("init", _retry(401), _retry(401), "never"):
                pulled.append(message)
                yield message
        finally:
            closed.append(True)

    with pytest.raises(AuthenticationRejected, match="HTTP 401"):
        _drain(stream())
    assert len(pulled) == 2
    assert closed == [True]


def test_later_sessions_with_the_same_credentials_do_not_start(rejected, monkeypatch):
    from bugfix_platform.sdk.credentials import AuthenticationRejected

    async def refused():
        yield _retry(403)

    started = []

    async def healthy():
        started.append(True)
        yield "ok"

    with pytest.raises(AuthenticationRejected):
        _drain(refused())
    with pytest.raises(AuthenticationRejected, match="HTTP 403.*not started"):
        _drain(healthy())
    assert started == []

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fixed")
    assert _drain(healthy()) == ["ok"]


def test_transient_retries_pass_through(rejected):
    async def stream():
        yield _retry(529)
        yield "done"

    assert len(_drain(stream())) == 2


def test_retired_mode_flags_cannot_disable_sdk(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
    monkeypatch.setenv("BUGFIX_CARTOGRAPHY_MODE", "heuristic")
    monkeypatch.setenv("BUGFIX_ANALYZE_MODE", "heuristic")
    assert cartography_mode_from_env(None) == "sdk"
    assert analyze_mode_from_env(None) == "sdk"
