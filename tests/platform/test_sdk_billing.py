"""SDK 会话必须自带账单：`enrich=sdk; turns=17; reason=completed; cost=$0.42`。

`ResultMessage` 里本来就有 `num_turns` / `total_cost_usd` / `terminal_reason`，
之前一个都没接——于是「放开 max_turns」等于把钱交给一个不报账的进程。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bugfix_contracts.defect_batch import DefectBatch
from bugfix_platform.agents.cartographer import run_cartographer
from bugfix_platform.sdk.cartography import _billing

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "repos"


def _batch() -> DefectBatch:
    return DefectBatch.model_validate(
        {
            "schemaVersion": "0.5.0",
            "productLine": "hc",
            "posture": "alpha",
            "generatedAt": "2026-01-01T00:00:00Z",
            "funnel": {"total": 1, "strict": 1},
            "tickets": [
                {
                    "defectId": "D1",
                    "title": "盒子校准失败",
                    "pool": "strict",
                    "testModule": "boxCalibration",
                    "titleTag": "boxCalibration",
                    "intent": "logic",
                    "expectQuality": "explicit",
                    "fieldType": "缺陷",
                }
            ],
        }
    )


def _result(**kw: Any):
    from claude_agent_sdk.types import ResultMessage

    payload = {
        "subtype": "success",
        "duration_ms": 1000,
        "duration_api_ms": 900,
        "is_error": False,
        "num_turns": 3,
        "session_id": "s-1",
        "result": "",
        "structured_output": {"architecture": {"summary": "enriched by stub"}},
        "total_cost_usd": 0.4237,
        "terminal_reason": "completed",
    }
    payload.update(kw)
    return ResultMessage(**payload)


def _install_fake_query(
    monkeypatch: pytest.MonkeyPatch,
    messages: list[Any],
    *,
    raise_after: bool = False,
    salvage_messages: list[Any] | None = None,
) -> list[str]:
    """替换 SDK 的 query；import 在函数内部，所以改模块属性即可生效。"""
    import claude_agent_sdk

    prompts: list[str] = []

    async def fake_query(*, prompt: str, options: Any):
        prompts.append(prompt)
        batch = messages
        if salvage_messages is not None and getattr(options, "resume", None):
            batch = salvage_messages
        for message in batch:
            yield message
        if raise_after and getattr(options, "resume", None) is None:
            raise RuntimeError("Reached maximum number of turns (18)")

    monkeypatch.setattr(claude_agent_sdk, "query", fake_query)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    return prompts


def test_billing_formats_turns_reason_cost():
    assert _billing(17, 0.4237, "completed") == "turns=17; reason=completed; cost=$0.42"
    assert _billing(1, 0.0031, "max_turns") == "turns=1; reason=max_turns; cost=$0.0031"
    assert _billing(None, None, None) == ""


def test_success_records_billing_in_artifact(monkeypatch, tmp_path):
    prompts = _install_fake_query(monkeypatch, [_result(structured_output={
        "architecture": {"summary": "enriched by stub"},
        "defectCodeMatches": [{"defectId": "D1", "facts": ["examined calibration"]}],
    })])
    knowledge = run_cartographer(
        work_dir=FIXTURES / "electron",
        defect_batch=_batch(),
        cartography_mode="sdk",
        cartography_profile="electron_node",
        artifact_dir=tmp_path,
    )
    hints = [h for h in knowledge.secondaryHints if h.startswith("enrich=")]
    assert len(hints) == 1, knowledge.secondaryHints
    assert hints[0].startswith("enrich=sdk; turns=3; reason=completed; cost=$0.42"), hints[0]
    assert len(prompts) == 2
    assert "This request has zero tickets" in prompts[0]
    assert "enriched by stub" in prompts[1]
    assert knowledge.investigationProgress["repositoryMap"]["turns"] == 3


def test_max_turns_keeps_baseline_as_sdk_partial(monkeypatch, tmp_path):
    """触顶不是失败：保留启发式 baseline，标 reason=max_turns，不走 sdk_fallback。

    撞顶后会追加一轮 2 轮的补救会话；补救没出账单就挂掉时，首轮的 turns/cost 照常报账。
    """
    prompts = _install_fake_query(
        monkeypatch,
        [
            _result(
                is_error=True,
                subtype="error_max_turns",
                errors=["Reached maximum number of turns (18)"],
                result=None,
                structured_output=None,
                num_turns=18,
                total_cost_usd=1.5,
                terminal_reason="max_turns",
            )
        ],
        raise_after=True,
        salvage_messages=[],
    )
    knowledge = run_cartographer(
        work_dir=FIXTURES / "electron",
        defect_batch=_batch(),
        cartography_mode="sdk",
        cartography_profile="electron_node",
        artifact_dir=tmp_path,
    )
    hint = next(h for h in knowledge.secondaryHints if h.startswith("enrich="))
    assert hint.startswith("enrich=sdk; "), hint
    assert "sdk_fallback" not in hint
    assert "turns=18" in hint
    assert "reason=max_turns" in hint
    assert "cost=$1.50" in hint
    assert "billing=unknown" not in hint
    # 地图 + 调查两个会话各追加一次补救，不多发。
    assert sum("Stop exploring" in p for p in prompts) == 2
    assert knowledge.partial is True
    assert "heuristic mode" not in knowledge.architecture.summary
    assert knowledge.architecture.entryPoints


def test_max_turns_merges_json_from_assistant_stream(monkeypatch, tmp_path):
    class _Block:
        text = '{"architecture": {"summary": "salvaged from stream"}}'

    class _Assistant:
        content = [_Block()]

    _install_fake_query(
        monkeypatch,
        [
            _Assistant(),
            _result(
                is_error=True,
                subtype="error_max_turns",
                errors=["Reached maximum number of turns (18)"],
                result=None,
                structured_output=None,
                num_turns=18,
                total_cost_usd=0.4,
                terminal_reason="max_turns",
            ),
        ],
        raise_after=True,
    )
    knowledge = run_cartographer(
        work_dir=FIXTURES / "electron",
        defect_batch=_batch(),
        cartography_mode="sdk",
        cartography_profile="electron_node",
        artifact_dir=tmp_path,
    )
    hint = next(h for h in knowledge.secondaryHints if h.startswith("enrich="))
    assert hint.startswith("enrich=sdk; "), hint
    assert "reason=max_turns" in hint
    assert "salvaged from stream" in knowledge.architecture.summary


def test_max_turns_salvage_resume_merges_json(monkeypatch, tmp_path):
    # This case exercises the legacy session where one call builds the map and investigates tickets.
    monkeypatch.setenv("BUGFIX_INVESTIGATION_GROUPING", "fixed")
    monkeypatch.setenv("BUGFIX_CARTOGRAPHY_MAX_TURNS", "24")
    _install_fake_query(
        monkeypatch,
        [
            _result(
                is_error=True,
                subtype="error_max_turns",
                errors=["Reached maximum number of turns (18)"],
                result=None,
                structured_output=None,
                num_turns=16,
                total_cost_usd=0.9,
                terminal_reason="max_turns",
                session_id="s-resume",
            )
        ],
        raise_after=True,
        salvage_messages=[
            _result(
                structured_output={"architecture": {"summary": "emitted on salvage"}},
                num_turns=2,
                total_cost_usd=0.1,
                terminal_reason="completed",
            )
        ],
    )
    knowledge = run_cartographer(
        work_dir=FIXTURES / "electron",
        defect_batch=_batch(),
        cartography_mode="sdk",
        cartography_profile="electron_node",
        artifact_dir=tmp_path,
    )
    assert "emitted on salvage" in knowledge.architecture.summary
    hint = next(h for h in knowledge.secondaryHints if h.startswith("enrich="))
    assert hint.startswith("enrich=sdk; "), hint
