"""提交信息归一：模型只给内容，格式与票号由程序决定。

2026-12-03 hct 一批 4 票的提交出现四种排版，其中一票把
``BGCM2026091602514`` 写成 ``BGCM2026092514``。这里锁死归一后的形态。
"""

from bugfix_platform.agents.analyst.commit_message import (
    TITLE_MAX,
    normalize_commit_message as normalize,
)

DEFECT = "BGCM2026091602514"


def test_subject_always_ends_with_the_real_ticket_id():
    # 模型把票号放标题括号里，且写错了一位
    out = normalize("fix(HCBVideo): 修复时间轴刻度重复 (BGCM2026092514)", DEFECT)
    assert out == f"fix(HCBVideo): 修复时间轴刻度重复 ({DEFECT})"


def test_ticket_id_on_its_own_body_line_is_moved_to_the_subject():
    out = normalize(
        "fix(HCBVideo): 未开通ANPR时不展示入口\n\n图例 popover 原仅按 isKnow 判断。\n\nBGCM2026091602681",
        "BGCM2026091602681",
    )
    head, _, body = out.partition("\n\n")
    assert head == "fix(HCBVideo): 未开通ANPR时不展示入口 (BGCM2026091602681)"
    assert body == "图例 popover 原仅按 isKnow 判断。"


def test_ticket_id_appended_without_brackets_is_normalized():
    out = normalize(
        "fix(HCBVideo): 补齐 deviceSerial/encrypt BGCM2026091604698",
        "BGCM2026091604698",
    )
    assert out == "fix(HCBVideo): 补齐 deviceSerial/encrypt (BGCM2026091604698)"


def test_missing_conventional_prefix_gets_fix():
    assert normalize("修复登录按钮", "BGCM1") == "fix: 修复登录按钮 (BGCM1)"


def test_ticket_id_used_as_scope_does_not_duplicate_the_prefix():
    """模型把票号当 scope 时，抹掉票号不能让前缀失配后再补一个 ``fix:``。"""
    assert normalize("fix(MF1): show enabled persons", "MF1") == "fix: show enabled persons (MF1)"
    assert normalize(f"fix({DEFECT}): 修复时间轴", DEFECT) == f"fix: 修复时间轴 ({DEFECT})"
    # 写错一位的票号当 scope 同样去掉，不留空括号
    assert normalize("feat(BGCM2026092514): x", DEFECT) == f"feat: x ({DEFECT})"
    assert normalize("fix(app): x", "MF1") == "fix(app): x (MF1)"


def test_empty_message_falls_back_to_a_readable_subject():
    assert normalize("", "BGCM1") == "fix: repair defect (BGCM1)"
    assert normalize(None, "BGCM1") == "fix: repair defect (BGCM1)"
    assert normalize("fix:", "BGCM1") == "fix: repair defect (BGCM1)"


def test_duplicate_ticket_in_body_is_removed_but_other_text_kept():
    out = normalize(
        "fix(a): 修复 X (BGCM2026091602416)\n\n关联 BGCM2026091602416 的回归",
        "BGCM2026091602416",
    )
    assert out == "fix(a): 修复 X (BGCM2026091602416)\n\n关联 的回归"


def test_long_subject_is_truncated_without_losing_the_ticket_id():
    out = normalize("fix(x): " + "很长的描述" * 40, DEFECT)
    head = out.splitlines()[0]
    assert len(head) <= TITLE_MAX
    assert head.endswith(f"({DEFECT})")


def test_newlines_in_subject_are_flattened():
    out = normalize("fix(HCBVideo): 第一行\n第二行", DEFECT)
    assert out.splitlines()[0] == f"fix(HCBVideo): 第一行 第二行 ({DEFECT})"


def test_short_ticket_id_already_in_message_is_not_duplicated():
    """测试和短票号（D1）不符合通用单号形态，也不能拼出 (D1) (D1)。"""
    assert normalize("fix: repair both files (D1)", "D1") == "fix: repair both files (D1)"
    assert normalize("fix: repair both files", "D1") == "fix: repair both files (D1)"


def test_ticket_id_matching_is_deliberately_loose():
    """票号匹配宁可宽松：漏一个，标题末尾就会出现两个编号。

    2026-12-03 收窄过一版正则，结果中文紧邻/小写/带连字符三种全漏。
    """
    from bugfix_platform.agents.analyst.commit_message import _strip_ticket_ids as strip

    defect = "BGCM2026091602416"
    # 中文紧邻没有词边界
    assert strip("关联BGCM2026091602416的回归", defect) == "关联 的回归"
    # 小写、连字符、下划线分段都要认
    assert strip("bgcm2026091602416", defect) == ""
    assert strip("BGCM-20260916-02416", defect) == ""
    assert strip("BGCM_20260916_02416", defect) == ""
    # 全角括号 / 方头括号 / 书名号
    assert strip("修复 (BGCM2026091602416)", defect) == "修复"
    assert strip("修复 【BGCM2026091602416】", defect) == "修复"
    # 写错的票号同样要抹掉（宽松原则），剩末尾程序写入的真值
    assert strip("BGCM2026092514", defect) == ""


def test_loose_matching_does_not_eat_ordinary_words():
    """放宽不等于乱抹：普通英文词和纯数字不能当票号。"""
    from bugfix_platform.agents.analyst.commit_message import _strip_ticket_ids as strip

    for text in (
        "fix: 修复 deviceSerial/encrypt 联动",
        "fix: 20260916 之后的变化",
        "deviceSerial encrypt",
        "fix: 补充 utcTime 参数",
    ):
        assert strip(text, "BGCM2026091602416") == text
