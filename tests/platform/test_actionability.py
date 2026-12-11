"""报告里的 actionability：真实阻塞原因优先于证据门槛的通用抱怨。

SDK 崩溃 / 契约拒收这类「分析根本没跑完」的情况，证据门槛必然报
``open questions unresolved`` / ``missing evidenceRefs`` —— 那是症状不是原因，
会把基础设施故障伪装成证据不足（见 2026-12-11 hitoolsdelivery 运行分析 ⑦）。
"""

from __future__ import annotations

from types import SimpleNamespace


def _decision(reason: str, allowed: bool = True):
    return SimpleNamespace(reason=reason, allowed=allowed)


def test_blocker_detail_leads_the_reason():
    from bugfix_platform.agents.analyst.attempt import _actionability

    entry = {
        "outcome": "other_blocked",
        "blockers": {"kind": "other_blocked", "detail": "sdk analyze failed: transport[stdout_buffer]: ..."},
    }
    out = _actionability(entry, _decision("open questions unresolved; missing evidenceRefs"))

    assert out["reason"].startswith("sdk analyze failed: transport[stdout_buffer]")
    # 症状仍保留在后面，不丢信息。
    assert "missing evidenceRefs" in out["reason"]
    # other_blocked 不可能「允许进入编辑」。
    assert out["allowed"] is False


def test_evidence_reason_is_kept_without_blockers():
    from bugfix_platform.agents.analyst.attempt import _actionability

    out = _actionability({"outcome": "plan_only"}, _decision("missing evidenceRefs"))
    assert out == {"allowed": True, "reason": "missing evidenceRefs"}


def test_missing_decision_uses_the_blocker_detail_alone():
    from bugfix_platform.agents.analyst.attempt import _actionability

    out = _actionability({"outcome": "other_blocked", "blockers": {"detail": "contract rejected"}}, None)
    assert out == {"allowed": False, "reason": "contract rejected"}


def test_blank_or_non_mapping_blockers_are_ignored():
    from bugfix_platform.agents.analyst.attempt import _actionability

    assert _actionability({"outcome": "plan_only", "blockers": None}, _decision("ok"))["reason"] == "ok"
    assert _actionability({"outcome": "plan_only", "blockers": {"detail": "   "}}, _decision("ok"))["reason"] == "ok"
    assert _actionability({"outcome": "plan_only", "blockers": "oops"}, _decision("ok"))["reason"] == "ok"


def test_allowed_stays_true_for_non_blocked_outcomes():
    from bugfix_platform.agents.analyst.attempt import _actionability

    out = _actionability({"outcome": "patch_ready"}, _decision("ok", allowed=True))
    assert out["allowed"] is True
    assert _actionability({"outcome": "patch_ready"}, _decision("ok", allowed=False))["allowed"] is False
