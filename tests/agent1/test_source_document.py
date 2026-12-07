import hashlib
from bugfix_contracts.defect_batch import RawDefect
from bugfix_agent1.defect_batch.source_quality import build_source_document, assess_input_quality

def test_original_unicode_and_business_fields():
    raw = RawDefect(defectId='D', title='界面', description='前置条件：中文\n测试数据：90°\n问题：https://example.test/replay', metadata={'测试环境':'Windows','当前处理人':'secret'})
    source = build_source_document(raw)
    assert source.description == raw.description
    assert source.sha256 == hashlib.sha256(raw.description.encode()).hexdigest()
    assert source.fields == {'测试环境':'Windows'}
    for section in source.sections:
        assert source.description[section.start:section.end] == section.text

def test_missing_expectation_is_uncertain():
    quality = assess_input_quality(build_source_document(RawDefect(defectId='D',title='T')), 'broken', '')
    assert quality.expectedOrigin == 'absent'
    assert quality.expectedRelevance == 'uncertain'


def test_csv_business_columns_and_original_whitespace_survive_pipeline(tmp_path):
    import csv
    from bugfix_agent1.defect_batch.run import run_defect_batch_prepare
    source=tmp_path/'input.csv'
    original='  前置条件：在线\n实际结果：没有错误提示\n预期结果：显示错误原因  '
    with source.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=['defectId','title','describle','DESCRIPTION','测试环境','产品型号'])
        writer.writeheader()
        writer.writerow({'defectId':'D','title':'保存失败但没有错误提示','describle':'',
                         'DESCRIPTION':original,'测试环境':'  Windows  ','产品型号':'M'})
    batch=run_defect_batch_prepare(product_line='p',posture='alpha',source=source)
    doc=batch.tickets[0].sourceDocument
    assert doc.description==original
    assert doc.fields['测试环境']=='  Windows  ' and doc.fields['产品型号']=='M'
    assert doc.sha256==hashlib.sha256(original.encode('utf-8')).hexdigest()


def test_acceptance_criteria_trace_back_to_the_original_description():
    """任务 01：拆出的每条目标必须是原文的逐字子串，保留出处与可信度。"""
    from bugfix_agent1.defect_batch.run import run_defect_batch_prepare
    description = '操作步骤：点击保存\n预期结果：1. 提示保存成功\n2. 刷新后仍保留\n实际结果：没有提示'
    batch = run_defect_batch_prepare(product_line='p', posture='alpha', source=[{
        'defectId': 'D', 'title': '保存无提示', 'description': description,
    }])
    ticket = batch.tickets[0]
    assert [c.expected for c in ticket.acceptanceCriteria] == ['提示保存成功', '刷新后仍保留']
    for criterion in ticket.acceptanceCriteria:
        assert criterion.expected in description
        assert criterion.source == 'expected'
        assert criterion.criterionId


def test_only_phenomenon_yields_no_fabricated_expectation():
    """任务 01：只有现象时不虚构预期。"""
    from bugfix_agent1.defect_batch.run import run_defect_batch_prepare
    batch = run_defect_batch_prepare(product_line='p', posture='alpha', source=[{
        'defectId': 'D', 'title': '页面异常', 'description': '实际结果：页面空白',
    }])
    ticket = batch.tickets[0]
    assert ticket.acceptanceCriteria == []
    assert 'missing_expected' in ticket.hintReasons


def test_conflicting_title_and_body_are_not_silently_resolved():
    """任务 01：标题与正文冲突时不静默选边——原文两侧都保留。"""
    from bugfix_agent1.defect_batch.run import run_defect_batch_prepare
    description = '实际结果：控件存在\n预期结果：控件应移除'
    batch = run_defect_batch_prepare(product_line='p', posture='alpha', source=[{
        'defectId': 'D', 'title': '控件应保留', 'description': description,
    }])
    ticket = batch.tickets[0]
    assert ticket.title == '控件应保留'
    assert ticket.sourceDocument.description == description
    assert [c.expected for c in ticket.acceptanceCriteria] == ['控件应移除']
    assert ticket.acceptanceCriteria[0].certainty in ('explicit', 'inferred', 'conflicting')


def test_repeated_import_of_same_input_is_stable():
    """任务 01：重复导入相同输入，目标 ID 与线索稳定。"""
    from bugfix_agent1.defect_batch.run import run_defect_batch_prepare
    source = [{
        'defectId': 'D', 'title': '打开 /a/b 失败',
        'description': '操作步骤：打开 /a/b\n预期结果：页面正常\n实际结果：报错 E203',
    }]
    first = run_defect_batch_prepare(product_line='p', posture='alpha', source=source)
    second = run_defect_batch_prepare(product_line='p', posture='alpha', source=source)
    assert first.tickets[0].acceptanceCriteria == second.tickets[0].acceptanceCriteria
    assert first.tickets[0].searchHints == second.tickets[0].searchHints


def test_unreadable_attachments_are_recorded_as_references_only():
    """任务 02：不可读附件只记录引用，不产出线索，也不编造路径。"""
    from bugfix_agent1.defect_batch.run import run_defect_batch_prepare
    batch = run_defect_batch_prepare(product_line='p', posture='alpha', source=[{
        'defectId': 'D', 'title': '界面错位', 'description': '实际结果：按钮重叠',
        'metadata': {'attachments': ['shot.png', 'https://example.test/video/1']},
    }])
    ticket = batch.tickets[0]
    assert ticket.attachmentRefs == ['shot.png', 'https://example.test/video/1']
    texts = [hint.text for hint in ticket.searchHints]
    assert 'shot.png' not in texts
    assert not any(text.startswith('/') for text in texts)
