"""回归：政策统计表头/表尾表单字段不得被当成 OCR 软换行合并。"""

from __future__ import annotations

import re

from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import default_settings, segment_rule_for
from docclean.markdown_parser import parse_markdown
from docclean.markdown_preview import markdown_to_html
from docclean.utils import is_form_field_line, split_glued_form_fields
from docclean.validator import Validator


RAW = r"""## （三）农村居民住房受损情况统计表

\_\_\_\_省（自治区、直辖市）

表号：B01

制定机关：国家防灾减灾救灾委员会办公室、应急管理部

批准机关：国家统计局

行政区划代码：

批准文号：国统制〔2024〕82号    填报单位(盖章):

20 年 月    有效期至：2027 年 3 月

<table><caption>表1 农村居民住房受损情况统计表</caption>
<tr><td>指标名称</td><td>数量</td></tr>
<tr><td>倒塌住房</td><td>1</td></tr></table>

单位负责人：  
填表人：  
报出日期: 年 月 日

## 填报说明：

本表适用于农村居民住房受损情况统计。
"""


def _clean_policy(markdown: str):
    settings = default_settings()
    cleaner = Cleaner(
        doc_name="特别重大自然灾害损失统计调查制度", category="policy",
        rule=segment_rule_for("policy", settings), settings=settings,
        options=CleanOptions(rename_images=False),
    )
    return cleaner, settings, cleaner.clean(markdown)


def test_policy_form_header_footer_fields_stay_separate_and_complete():
    _, settings, result = _clean_policy(RAW)
    lines = result.markdown.splitlines()
    expected = [
        r"\_\_\_\_省（自治区、直辖市）",
        "表号：B01",
        "制定机关：国家防灾减灾救灾委员会办公室、应急管理部",
        "批准机关：国家统计局",
        "行政区划代码：",
        "批准文号：国统制〔2024〕82号",
        "填报单位(盖章):",
        "20 年 月",
        "有效期至：2027 年 3 月",
        "单位负责人：",
        "填表人：",
        "报出日期: 年 月 日",
    ]
    for field in expected:
        assert field + "  " in lines, f"表头/表尾字段应独占一行并保留硬换行: {field}"
        assert f"**{field}**" not in result.markdown
    assert "省（自治区、直辖市）表号" not in result.markdown
    assert "批准文号：国统制〔2024〕82号填报单位" not in result.markdown
    assert "20 年 月有效期至" not in result.markdown
    assert "单位负责人：填表人" not in result.markdown
    assert "<caption>表1 农村居民住房受损情况统计表</caption>" in result.markdown
    assert re.search(r"<th[^>]*>指标名称</th><th[^>]*>数量</th>", result.markdown)
    assert re.search(r"<td[^>]*>倒塌住房</td><td[^>]*>1</td>", result.markdown)
    # 表头、表尾字段是逐行硬换行，而不是预览时合成的同一段。
    html = markdown_to_html(result.markdown)
    assert "批准文号：国统制〔2024〕82号<br>填报单位(盖章):<br>20 年 月<br>有效期至：2027 年 3 月<br>" in html
    assert "单位负责人：<br>填表人：<br>报出日期: 年 月 日<br>" in html
    from docclean.web.preview import render_preview_markdown
    web_html = render_preview_markdown(result.markdown)
    assert "批准文号：国统制〔2024〕82号<br>填报单位(盖章):<br>" in web_html
    assert "单位负责人：<br>填表人：<br>报出日期: 年 月 日<br>" in web_html
    # 表单短字段不等同正文：不强制关键词，但质检必须标记为人工对照原表。
    validator = Validator(doc_name="特别重大自然灾害损失统计调查制度.md",
                          category="policy", rule=segment_rule_for("policy", settings))
    validator._meta_end = 0
    blocks = parse_markdown(result.markdown)
    validator._check_keywords(blocks, lines)
    assert not [f for f in validator.findings if f.title == "缺少关键词"]
    assert any("表格式表头/表尾字段" in note for note in validator.unverifiable)
    assert any(note.startswith("共 2 组") for note in validator.unverifiable)


def test_split_glued_form_fields_only_splits_short_form_labels():
    assert split_glued_form_fields("20 年 月    有效期至：2027 年 3 月") == [
        "20 年 月", "有效期至：2027 年 3 月"]
    assert split_glued_form_fields("批准文号：国统制〔2024〕82号 填报单位(盖章):") == [
        "批准文号：国统制〔2024〕82号", "填报单位(盖章):"]
    plain = "本表适用于农村居民住房受损情况统计，统计范围包括农村居民住房。"
    assert split_glued_form_fields(plain) == [plain]
    assert is_form_field_line("填报说明：")
    assert is_form_field_line("报出日期: 年 月 日")
    assert not is_form_field_line("批准文号：国统制〔2024〕82号 填报单位(盖章):")
    assert not is_form_field_line(plain)


def test_mixed_form_and_explanation_paragraph_checks_only_remaining_body():
    md = (
        "## 填报说明：\n\n"
        "报出日期：年 月 日  \n"
        "本表适用于农村居民住房受损情况统计，统计范围包括农村居民住房及其附属设施。\n"
    )
    settings = default_settings()
    validator = Validator(doc_name="制度.md", category="policy",
                          rule=segment_rule_for("policy", settings))
    validator._meta_end = 0
    blocks = parse_markdown(md)
    validator._check_keywords(blocks, md.splitlines())
    missing = [f for f in validator.findings if f.title == "缺少关键词"]
    assert len(missing) == 1
    assert "报出日期" not in (missing[0].snippet or "")
    assert missing[0].snippet.startswith("本表适用于农村居民住房受损情况统计")
    assert any("表格式表头/表尾字段" in note for note in validator.unverifiable)
