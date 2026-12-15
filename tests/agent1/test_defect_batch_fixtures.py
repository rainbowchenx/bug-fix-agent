from pathlib import Path

from bugfix_agent1.defect_batch import run_defect_batch_prepare

ROOT = Path(__file__).resolve().parents[2]
FX = ROOT / "tests" / "fixtures" / "defect-batch"


def test_hc1_alpha_funnel():
    batch = run_defect_batch_prepare(
        product_line="hc",
        posture="alpha",
        source=FX / "hc1-raw.json",
    )
    assert batch.funnel["total"] == 50
    assert batch.funnel["excluded"] > 0
    assert len(batch.tickets) == 50
    for t in batch.tickets:
        assert (t.clusterId is not None) == (t.pool == "strict"), t.defectId


def test_hcp_xunjian_beta_functional_open():
    batch = run_defect_batch_prepare(
        product_line="hcp",
        posture="beta",
        source=FX / "hcp-xunjian-raw.json",
    )
    assert batch.funnel["total"] == 30
    assert batch.funnel["security"] > 0
    functional = [t for t in batch.tickets if t.pool not in ("excluded", "security")]
    assert functional
    assert all((t.status or "").lower() in {"open", "new"} for t in functional)


def test_hitools_sample():
    batch = run_defect_batch_prepare(
        product_line="hitools",
        posture="alpha",
        source=FX / "hitools-sample80-raw.json",
    )
    assert batch.funnel["total"] == 80
    assert batch.schemaVersion == "0.5.0"


def test_plugin_rule_keeps_actionable_web_prompts_and_custom_exclusions():
    import re

    from bugfix_agent1.defect_batch.distill import distill_defect
    from bugfix_agent1.defect_batch.rules import ScreenProfile, match_not_code
    from bugfix_contracts.defect_batch import RawDefect

    def digest(title, description=""):
        return distill_defect(RawDefect(defectId="D1", title=title, description=description))

    ui = digest("火狐浏览器无插件导出时，点击无效，实际不支持，建议增加提示启用控件")
    assert match_not_code(ui) is None
    assert match_not_code(digest("无插件导出按钮点击无效，页面未提示浏览器不支持")) is None
    assert match_not_code(digest("无插件导出，表格时间显示错误")) is None
    assert match_not_code(digest("无插件播放黑屏，启用控件后恢复")).id == "C3:plugin"
    assert match_not_code(digest("系统提示启用控件后仍不能播放")).id == "C3:plugin"
    assert match_not_code(digest("启用控件后闪退", "前置条件：浏览器应提示是否保存密码")).id == "C3:plugin"
    custom = ScreenProfile(notcode_extra=[re.compile("无插件导出")])
    assert match_not_code(ui, custom).id == "C3:extra"


def test_plugin_crash_without_a_message_stays_excluded():
    from bugfix_agent1.defect_batch.distill import distill_defect
    from bugfix_agent1.defect_batch.rules import match_not_code
    from bugfix_contracts.defect_batch import RawDefect

    ticket = RawDefect(defectId="D1", title="启用控件后闪退，没有提示，重装控件后正常")
    assert match_not_code(distill_defect(ticket)).id == "C3:plugin"


def test_plugin_compatibility_suggestion_can_be_its_own_section():
    from bugfix_agent1.defect_batch.distill import distill_defect
    from bugfix_agent1.defect_batch.rules import match_not_code
    from bugfix_contracts.defect_batch import RawDefect

    ticket = RawDefect(defectId="D1", title="无插件导出点击无效", description="实际结果：点击无效。建议：增加提示启用控件。")
    assert match_not_code(distill_defect(ticket)) is None
