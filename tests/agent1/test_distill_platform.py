from bugfix_contracts.defect_batch import RawDefect
from bugfix_agent1.defect_batch.distill import distill_defect, split_description
from bugfix_agent1.defect_batch.screen import screen_digest


def test_split_glued_single_line_template():
    desc = (
        "用例名称：上传消息详情展示设备信息与外观一致_室内PIR127"
        "前置条件：子设备实际外观参考交互https://pixso.example.com/x"
        "操作步骤：1.触发以下设备的任意事件，查看键盘消息"
        "测试数据：类型：PSU电源模块"
        "预期结果：1.上传消息详情会展示设备号等信息与实际保持一致"
        "实际结果：web的psu图标不带hikvision字样，7寸键盘上带有该字样，建议统一"
        "问题：1.2.初步定位：无"
    )
    observed, expected, steps = split_description(desc)
    assert "psu图标" in observed
    assert "设备号" in expected
    assert "触发以下设备" in steps


def test_empty_glued_template_needs_info():
    raw = RawDefect(
        defectId="1",
        title="[移动执法] gis地图配置，点击取消弹窗不会自动关闭",
        description="用例名称：前置条件：操作步骤：测试数据：预期结果：实际结果：问题：如其他项目或产品中存同样缺陷，请说明",
        status="Open",
        testModule="移动执法",
    )
    d = distill_defect(raw)
    assert d.emptyTemplate is True
    s = screen_digest(d, posture="alpha")
    assert s.pool == "needs_info"
    assert s.reasonCode == "C1a"


def test_code_review_title_lifts_observed_and_tag():
    raw = RawDefect(
        defectId="2",
        title="问题描述:`.capture-text` 样式块为死代码：模板中该元素已被替换为 `.capture-meta`",
        description="用例名称：前置条件：操作步骤：测试数据：预期结果：实际结果：问题：",
        status="Open",
        testModule="",
    )
    d = distill_defect(raw)
    assert d.titleTag == "_code_review"
    assert "capture-text" in d.observed
    assert d.emptyTemplate is False
    s = screen_digest(d, posture="alpha")
    assert s.pool in {"strict", "locatable_only"}


def test_image_links_in_description_become_attachments():
    """irdms-defect 导出的描述把截图原位替换成了链接，这些链接是定位证据。"""
    raw = RawDefect(
        defectId="3",
        title="[CC10_AI访客] 卡片中没有显示被访人",
        description=(
            "操作步骤：1.提交预约\n"
            "实际结果：卡片中没有显示被访人\n\n"
            "https://hiktest.hikvision.com.cn/fileHub/api/file/download-open/2130574098802151426"
        ),
        status="Open",
        testModule="CC10_AI访客",
    )
    d = distill_defect(raw)
    assert d.attachments == [
        "https://hiktest.hikvision.com.cn/fileHub/api/file/download-open/2130574098802151426"
    ]
    # 链接留在原位，描述本身不改写
    assert "file/download-open/2130574098802151426" in d.description
    # 但不混进「实际结果」的正文
    assert d.observed == "卡片中没有显示被访人"


def test_attachment_links_form_variants():
    """平台有三种图片链接，blob 引用取不到文件，不应当作可读附件。"""
    raw = RawDefect(
        defectId="4",
        title="t",
        description=(
            "https://irdmspro.hikvision.com.cn/webApi/irdms-basic-web/attachment/"
            "unauthorized/download?fileId=1d2cf037-74c2-df06-07e6-d9780b95a7eb&key=Ni1iNzEz\n"
            "blob:hik://./7248944b-af30-4b39-9fd3-ea1909eac407\n"
            "https://hiktest.hikvision.com.cn/fileHub/api/file/download-open/2127646072288317441"
        ),
        status="Open",
    )
    d = distill_defect(raw)
    assert [a.split("/")[2] for a in d.attachments] == ["irdmspro.hikvision.com.cn", "hiktest.hikvision.com.cn"]
    # 测试环境地址、接口地址不是图片
    raw2 = RawDefect(
        defectId="5",
        title="t",
        description="报错接口 https://10.66.75.113/ISAPI/Bumblebee/ACSPlugin/V1/AccessControl",
        status="Open",
    )
    assert distill_defect(raw2).attachments == []


def test_explicit_metadata_attachments_still_win():
    raw = RawDefect(
        defectId="6",
        title="t",
        description="正文",
        status="Open",
        metadata={"attachmentRefs": ["shots/fail.png"]},
    )
    assert distill_defect(raw).attachments == ["shots/fail.png"]


def test_status_duplicate_goes_to_duplicate_pool():
    """置重单只有状态列可判断：alpha 姿态下也必须进重复池，不能当成可修缺陷。"""
    raw = RawDefect(
        defectId="7",
        title="t",
        description="预期结果：A\n实际结果：B",
        status="Duplicate",
    )
    for posture in ("alpha", "beta"):
        s = screen_digest(distill_defect(raw), posture=posture)
        assert s.pool == "duplicate"
        assert s.reasonCode == "R1:dup"
