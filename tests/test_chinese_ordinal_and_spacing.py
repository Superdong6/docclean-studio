"""政策公文中文章序号标题与空白清理的回归测试（确认清单 #5/#6）。"""

from __future__ import annotations

import re

from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import default_settings, segment_rule_for


def _result(markdown: str, category: str = "policy"):
    settings = default_settings()
    cleaner = Cleaner(
        doc_name="政策落实工作方案", category=category,
        rule=segment_rule_for(category, settings), settings=settings,
        options=CleanOptions(rename_images=False))
    return cleaner, cleaner.clean(markdown)


def test_policy_chinese_ordinal_headings_get_real_levels_and_keywords():
    raw = (
        "# 一、 指导思想\n\n"
        "以习近平新时代中国特色社会主义思想为指导，坚持人民至上，推动高质量发展。\n\n"
        "（一） 调查目的\n\n"
        "摸清现状，发现问题，提出对策措施，形成可复制可推广的经验。\n\n"
        "（二） 调查范围\n\n"
        "范围包括重点区域及其周边地区。\n"
    )
    cleaner, result = _result(raw)
    md = result.markdown
    assert "## 一、指导思想" in md
    assert "### （一）调查目的" in md
    assert "### （二）调查范围" in md
    # 关键词紧跟标题另起一行，标题行本身保持普通 Markdown 标题（不加粗）。
    assert "## 一、指导思想\n**指导思想**  \n以习近平新时代" in md
    assert "### （一）调查目的\n**调查目的**  \n摸清现状" in md
    assert "### **" not in md and "## **" not in md
    assert md.count("**指导思想**") == 1
    assert md.count("**调查目的**") == 1
    # 标题之间的原始顺序、编号和正文文字未改。
    assert md.index("## 一、指导思想") < md.index("### （一）调查目的") < md.index("### （二）调查范围")
    assert "以习近平新时代中国特色社会主义思想为指导，坚持人民至上，推动高质量发展。" in md
    assert "摸清现状，发现问题，提出对策措施，形成可复制可推广的经验。" in md
    heading_repairs = [r for r in result.repairs if r.action == "中文序号标题化"]
    assert len(heading_repairs) == 3
    # 编号后的空格会先按中文标点空白规则规整；报错定位仍能对应清洗后 Markdown。
    assert any("一、指导思想" in r.before and "## 一、指导思想" in r.after for r in heading_repairs)
    assert any("调查目的" in r.before and "### （一）调查目的" in r.after for r in heading_repairs)


def test_sentence_like_enumerated_text_is_not_turned_into_a_heading():
    raw = (
        "（一）加强组织领导，落实各方责任。\n\n"
        "（二）坚持问题导向，确保工作实效；\n\n"
        "一、坚持人民至上，是做好新时代各项工作的根本要求。\n\n"
        "## 二、工作保障\n\n"
        "加强经费保障和人员培训。\n"
    )
    cleaner, result = _result(raw)
    md = result.markdown
    # 带句末标点的序号句仍是正文，不新增标题，也不丢字。
    assert "### （一）加强组织领导" not in md
    assert "### （二）坚持问题导向" not in md
    assert "## 一、坚持人民至上" not in md
    assert "（一）加强组织领导，落实各方责任。" in md
    assert "（二）坚持问题导向，确保工作实效" in md
    assert "一、坚持人民至上，是做好新时代各项工作的根本要求。" in md
    # 已经正确的二级标题保留。
    assert "## 二、工作保障" in md
    assert not any(r.before.startswith("（一）加强组织领导，") and r.action == "中文序号标题化"
                   for r in result.repairs)


def test_chinese_ordinal_heading_rule_is_policy_only():
    raw = "（一）加强组织领导\n\n（二）强化监督考核\n"
    _, law_result = _result(raw, "law")
    assert "### （一）" not in law_result.markdown
    assert "### （二）" not in law_result.markdown
    assert not any(r.action == "中文序号标题化" for r in law_result.repairs)


def test_whitespace_cleanup_repairs_and_structure_preservation():
    raw = (
        "第一段文字。\n"
        "   \n"
        "\n"
        "\n"
        "  第二段  文字。\n\n"
        "   - 嵌套一\n"
        "     - 嵌套二\n\n"
        "$$\n"
        "  a + b\n"
        "$$\n\n"
        "|列一|列二|\n"
        "|---|---|\n"
        "|甲  乙|丙|\n"
    )
    _, result = _result(raw, "general")
    md = result.markdown
    actions = [r.action for r in result.repairs]
    assert "清理空行空白" in actions
    assert "清理多余空行" in actions
    assert "空白规范化" in actions
    # 中文之间多余空格被删；正文开头缩进清掉，但列表层次缩进保留。
    assert "第二段文字。" in md
    assert "\n  第二段" not in md
    assert "   - 嵌套一\n     - 嵌套二" in md
    # 没有连续三个换行或只含空格的空行。
    assert "\n\n\n" not in md
    assert not re.search(r"\n[ \t]+\n", md)
    # 公式和表格结构仍完整。
    assert "$$\na + b\n$$" in md
    assert re.search(r'<table\b[^>]*>', md) and re.search(r'<td[^>]*>甲乙</td>', md) and "</table>" in md

def test_standard_name_single_space_is_preserved_but_double_cjk_space_is_removed():
    raw = ("HJ 2.1 建设项目环境影响评价技术导则 总纲\n\n"
           "本标准  引用了下列文件， 中文  标题。\n")
    _, result = _result(raw, "standard")
    assert "环境影响评价技术导则 总纲" in result.markdown
    assert "本标准引用了下列文件，中文标题。" in result.markdown
