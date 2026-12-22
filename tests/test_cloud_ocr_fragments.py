from __future__ import annotations

from docclean.cleaner import Cleaner
from docclean.config.defaults import default_settings, segment_rule_for
from docclean.analysis.metadata import extract_metadata


SETTINGS = default_settings()


def _clean(raw: str, category: str = 'law'):
    cleaner = Cleaner(doc_name='测试条例', category=category,
                      rule=segment_rule_for(category, SETTINGS), settings=SETTINGS)
    return cleaner, cleaner.clean(raw)


def test_three_or_more_visual_line_fragments_become_one_paragraph_and_full_keyword_request():
    raw = ("# 测试条例\n\n## 第一条\n\n"
           "各级人民政府应当\n\n"
           "加强森林资源保护，科学做好\n\n"
           "森林防火和林业有害生物防控工作。\n")
    cleaner, result = _clean(raw)
    full = '各级人民政府应当加强森林资源保护，科学做好森林防火和林业有害生物防控工作。'
    assert full in result.markdown
    # 旧实现只能合并相邻两块，且拼合后保留换行；这里的后两块必须继续合并。
    assert '各级人民政府应当\n' not in result.markdown
    assert any(q['text'] == full for q in cleaner.keyword_requests), cleaner.keyword_requests
    assert any(r.action == '合并段落碎片' for r in result.repairs)


def test_truncated_article_heading_restores_sentence_and_splits_title():
    raw = ("# 湖南省自然灾害调查评估办法\n\n"
           "## 第一章 总则\n\n"
           "## 第十二条 调查评估组由调查评估牵头部门、涉灾部门、应急\n\n"
           "处置相关部门、灾害发生地人民政府有关人员组成，必要时可以聘请相关领域专家参与。调查评估组实行组长负责制。\n\n"
           "## 第十三条\n\n第十三条独立的小标题正文完整。\n")
    cleaner, result = _clean(raw)
    md = result.markdown
    assert '## 第十二条 调查评估组由' not in md
    assert '## 第十二条\n' in md
    full = ('调查评估组由调查评估牵头部门、涉灾部门、应急处置相关部门、灾害发生地人民政府有关人员组成，'
            '必要时可以聘请相关领域专家参与。调查评估组实行组长负责制。')
    assert full in md
    assert any(r.action == '条文断行标题恢复' for r in result.repairs)
    assert any(q.get('heading', '') == '第十二条' and q['text'] == full for q in cleaner.keyword_requests)


def test_ocr_title_heading_fragments_merge_for_cleaner_and_metadata():
    raw = ("# 东营市黄河三角洲生态保护与修\n\n"
           "## 复条例\n\n"
           "（2024年5月30日通过）\n\n"
           "## 第一章 总则\n\n"
           "## 第一条\n\n为了加强生态保护，制定本条例。\n")
    cleaner, result = _clean(raw)
    assert '# 东营市黄河三角洲生态保护与修复条例' in result.markdown
    assert '## 复条例' not in result.markdown
    assert any(r.action == '标题断行合并' for r in result.repairs)
    meta = extract_metadata(raw, 'law')
    title = meta.get('中文名称')
    assert title is not None and title.value == '东营市黄河三角洲生态保护与修复条例'
    assert '复条例' in title.evidence
