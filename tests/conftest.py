"""全局测试守卫：测试永远不碰真实模型凭据，也不 spawn 真实 CodeGraph。

起因是一次真实事故：`load_env_file()` 不传参在仓根跑了一次，把 `.env` 里的
`ANTHROPIC_*` 灌进整个 pytest 进程；后面 `test_langgraph_e2e_invoke` 直接
`graph.invoke({...})`（state 里没有 mode 键）→ 节点回落到 `mode_from_env(None)`
→ 真的开了 SDK 会话。症状是整套测试从 7s 变成 631s，而且是花钱跑。

所以这里在**每个用例开始前**清掉凭据与模式开关。用例想要环境变量，自己用
`monkeypatch.setenv` 设——那发生在 fixture 之后，不受影响。

CodeGraph 同理：`ensure_codegraph()` 每次会串行 spawn
`codegraph init`（约 19s）+ `codegraph status`（约 11~25s）。测试用的
`tmp_path` 迷你仓索引出来是 `files=0`，本来就走 `index-truncated` 分支，
这些子进程对断言零价值，却把整套测试从分钟级拖到 40 分钟级。
默认按 `BUGFIX_CODEGRAPH=0` 短路；要跑真实 CLI 的用例自己
`monkeypatch.delenv` 打开，或整轮用 `BUGFIX_TEST_CODEGRAPH=1 pytest`。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# 本机仓根 .env 里可能有真实 LANGFUSE_*：CLI 用例会调 load_env_file()，若默认读 CWD/.env
# 就会在测试里真的往 Langfuse 上报。这里把默认 .env 指到一个不存在的文件；
# tests/contracts/test_env_file.py 自己会清掉它来测默认行为。
os.environ.setdefault("BUGFIX_ENV_FILE", str(Path(__file__).with_name("_no_such_dotenv")))

_FLAGS = ("1", "true", "yes", "on")
_KEEP_CODEGRAPH = (os.environ.get("BUGFIX_TEST_CODEGRAPH") or "").strip().lower() in _FLAGS

_LEAKY = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "BUGFIX_CARTOGRAPHY_MODE",
    "BUGFIX_ANALYZE_MODE",
    "BUGFIX_CARTOGRAPHY_MAX_TURNS",
    "BUGFIX_APPLY_FIX",
    "BUGFIX_ANALYZE_MAX_TURNS",
    "BUGFIX_MODEL_CONTEXT_WINDOW",
    "BUGFIX_MODEL_MODALITIES",
    "BUGFIX_SKILL_ALLOWLIST",
    "BUGFIX_INVESTIGATION_GROUP_SIZE",
    "BUGFIX_INVESTIGATION_MAX_GROUPS",
    "BUGFIX_INVESTIGATION_TIMEOUT_SECONDS",
    "BUGFIX_INVESTIGATION_CACHE_DIR",
    "LANGFUSE_BASE_URL",
    "LANGFUSE_HOST",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "BUGFIX_LANGFUSE",
    "BUGFIX_LANGFUSE_PRUNE",
    "BUGFIX_LANGFUSE_MEDIA",
    "BUGFIX_LANGFUSE_MEDIA_MAX_BYTES",
    "LANGFUSE_PROJECT_ID",
    "LANGFUSE_INGESTION_VERSION",
)

# Nested fixture ``.git`` markers cannot be committed; re-plant once per session.
_FIXTURE_GIT_ROOTS = (
    "micro-frontend",
    "micro-frontend-in-repo",
    "device-web",
    "device-web-host-mf",
    "electron",
    "electron-container/calibrationtool",
    "electron-container/calibration-subsystem",
)


@pytest.fixture(scope="session", autouse=True)
def _plant_fixture_git_markers() -> None:
    from tests.helpers import ensure_git_repo

    root = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "repos"
    for rel in _FIXTURE_GIT_ROOTS:
        ensure_git_repo(root / rel)


@pytest.fixture(autouse=True)
def _no_live_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _LEAKY:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def electron_git_repo(tmp_path: Path) -> Path:
    import shutil
    from tests.helpers import ensure_git_repo

    source = Path(__file__).resolve().parent / "fixtures" / "repos" / "electron"
    copy = shutil.copytree(source, tmp_path / "electron", ignore=shutil.ignore_patterns(".git"))
    return ensure_git_repo(copy)


@pytest.fixture
def offline_cartography(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use a local map in entrypoint tests focused on Agent-3."""
    from bugfix_platform.agents.cartographer.handoff import heuristic_cartography

    def investigate(request, runner, **kwargs):
        return heuristic_cartography(request)

    monkeypatch.setattr("bugfix_platform.agents.cartographer.investigation.investigate_groups", investigate)


@pytest.fixture(autouse=True)
def _fresh_model_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """进程级记忆（凭据被拒、模型不能看图）不能在测试之间串。"""
    from bugfix_platform.sdk import credentials, screenshots

    monkeypatch.setattr(credentials, "_rejected", {})
    monkeypatch.setattr(screenshots, "_text_only", set())


@pytest.fixture(autouse=True)
def _no_live_codegraph(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认关掉真实 CodeGraph；`BUGFIX_TEST_CODEGRAPH=1` 时保留环境原样。"""
    if _KEEP_CODEGRAPH:
        return
    monkeypatch.setenv("BUGFIX_CODEGRAPH", "0")
