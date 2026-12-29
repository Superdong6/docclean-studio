from __future__ import annotations

from docclean.analysis.metadata import (
    _find_refs, extract_metadata, metadata_markdown_lines, render_metadata_block,
)
from docclean.config.defaults import CATEGORY_BY_KEY, METADATA_TEMPLATES

CATEGORY_TEMPLATE_FIELDS = {
    "policy": ("中文名称", "英文名称", "发布日期", "实施日期", "发布单位",
               "抄送单位", "适用范围", "引用标准", "密级", "文号"),
    "law": ("中文名称", "英文名称", "发布日期", "实施日期", "发布单位",
            "修订状态", "适用范围", "引用标准", "密级"),
    "standard": ("标准号", "中文名称", "英文名称", "发布日期", "实施日期",
                 "发布单位", "提出单位", "归口单位", "起草单位", "主要起草人",
                 "替代标准", "标准状态", "适用范围", "引用标准"),
    "popular_science": ("标题", "作者/编写单位", "发布日期", "来源", "适用范围"),
    "plan": ("标题", "编制单位", "发布日期", "实施日期", "适用范围", "密级"),
    "emergency": ("标题", "编制单位", "发布日期", "实施日期", "适用范围",
                  "密级", "修订状态"),
    "case": ("标题", "作者/编写单位", "日期", "来源", "适用范围"),
    "tech_design": ("标题", "编制单位", "日期", "版本", "适用范围"),
    "summary": ("标题", "作者/编写单位", "日期", "来源"),
    "theory": ("标题", "作者/编写单位", "发布日期", "来源"),
    "manual": ("标题", "编制单位", "发布日期", "版本", "适用范围"),
    "generic": ("标题", "作者/编写单位", "日期", "来源"),
}


def test_every_category_has_its_own_metadata_template():
    assert set(CATEGORY_TEMPLATE_FIELDS) == set(METADATA_TEMPLATES)
    for category, template in CATEGORY_TEMPLATE_FIELDS.items():
        assert METADATA_TEMPLATES[category] == template
        if category != "generic":
            assert CATEGORY_BY_KEY[category].template == category


def test_non_regulated_category_metadata_rendering():
    raw = (
        "# 某市2025年度地质灾害防治实施方案\n\n"
        "编制单位：某市自然资源局\n"
        "发布日期：2025年5月29日\n"
        "实施日期：2025年6月1日\n"
        "密级：公开\n\n"
        "# 一、工作目标\n\n"
        "完成全市地质灾害隐患点排查。\n"
    )
    block = extract_metadata(raw, "plan", security_default=1)
    assert [f.name for f in block.fields] == list(METADATA_TEMPLATES["plan"])
    assert block.get("标题").value == "某市2025年度地质灾害防治实施方案"
    assert block.get("编制单位").value == "某市自然资源局"
    assert block.get("发布日期").value == "2025-05-29"
    assert block.get("实施日期").value == "2025-06-01"
    assert block.get("密级").value == "公开"
    lines = metadata_markdown_lines(block)
    assert lines[0] == "标题：某市2025年度地质灾害防治实施方案"
    assert lines[1] == "编制单位：某市自然资源局"
    assert lines[2] == "发布日期：2025-05-29"


def test_template_fields_and_order():
    assert METADATA_TEMPLATES["policy"] == (
        "中文名称", "英文名称", "发布日期", "实施日期", "发布单位",
        "抄送单位", "适用范围", "引用标准", "密级", "文号")
    assert METADATA_TEMPLATES["law"] == (
        "中文名称", "英文名称", "发布日期", "实施日期", "发布单位",
        "修订状态", "适用范围", "引用标准", "密级")
    assert METADATA_TEMPLATES["standard"][:3] == ("标准号", "中文名称", "英文名称")
    assert list(METADATA_TEMPLATES["standard"]).index("替代标准") < list(
        METADATA_TEMPLATES["standard"]).index("标准状态")


def test_law_metadata_extraction(sample_law_markdown: str):
    block = extract_metadata(sample_law_markdown, "law", security_default=1)
    names = [f.name for f in block.fields]
    assert names == list(METADATA_TEMPLATES["law"])
    assert block.get("中文名称").value == "中华人民共和国测绘法"
    assert block.get("发布日期").value == "2017-04-27"
    assert block.get("修订状态").value
    assert block.get("英文名称").value == "", "法规英文名原文没有时必须留空"
    lines = metadata_markdown_lines(block)
    assert lines[0].startswith("中文名称：")
    text = render_metadata_block(block)
    assert "**" not in text, "元数据字段不得加粗"
    assert text.endswith("\n\n")


def test_law_dates_from_adoption_and_final_article():
    raw = (
        "# 青海省气象灾害防御条例\n\n"
        "（2015年3月27日青海省第十二届人民代表大会常务委员会第十八次会议通过）\n\n"
        "# 第一章　总则\n\n"
        "# 第一条　为了加强气象灾害防御，制定本条例。\n\n"
        "# 第四十八条　本条例自2015年6月1日起施行。\n\n"
        "《青海省气象灾害防御条例》已由青海省第十二届人民代表大会常务委员会"
        "第十八次会议于2015年3月27日审议通过，现予公布，自2015年6月1日起施行。\n"
    )
    block = extract_metadata(raw, "law", security_default=1)
    published = block.get("发布日期")
    effective = block.get("实施日期")
    assert published.value == "2015-03-27"
    assert published.evidence.startswith("第3行：")
    assert effective.value == "2015-06-01"
    assert effective.evidence.startswith("第9行：")
    publisher = block.get("发布单位")
    assert publisher.value == "青海省第十二届人民代表大会常务委员会"
    assert publisher.evidence.startswith("第3行：")
    assert "待核实" not in (published.value, effective.value)


def test_law_scope_and_named_reference():
    raw = (
        "# 青海省气象灾害防御条例\n\n"
        "（2015年3月27日青海省第十二届人民代表大会常务委员会第十八次会议通过）\n\n"
        "# 第一章　总则\n\n"
        "# 第二条　本省行政区域内的气象灾害防御活动，适用本条例。\n\n"
        "# 第二十六条　防雷装置应当符合《建筑物防雷设计规范》的要求。\n"
    )
    block = extract_metadata(raw, "law", security_default=1)
    scope = block.get("适用范围")
    assert scope.value == "本省行政区域内的气象灾害防御活动"
    assert scope.evidence.startswith("第7行：")
    refs = block.get("引用标准")
    assert refs.value == "《建筑物防雷设计规范》"
    assert refs.evidence.startswith("第9行：")


def test_reference_standard_strips_boilerplate_and_keeps_entries():
    raw = (
        "引用标准：本标准内容引用了下列文件或其中的条款。凡是不注日期的引用文件，"
        "其有效版本适用于本标准。HJ 2.1 建设项目环境影响评价技术导则 总纲；"
        "HJ 19 环境影响评价技术导则 生态影响；"
        "LY/T 1721 森林生态系统服务功能评估规范"
    )
    value, evidence, confidence = _find_refs(raw.splitlines())
    assert "本标准内容引用了下列文件" not in value
    assert "凡是不注日期的引用文件" not in value
    assert value.startswith("HJ 2.1 建设项目")
    assert "HJ 19 环境影响评价技术导则 生态影响" in value
    assert "LY/T 1721" in value
    assert evidence.line == 1 and confidence == 0.9


def test_reference_section_keeps_complete_named_entries():
    raw = (
        "# 某标准\n\n"
        "## 2 规范性引用文件\n\n"
        "本标准内容引用了下列文件或其中的条款。凡是不注日期的引用文件，"
        "其有效版本适用于本标准。\n\n"
        "HJ 2.1 建设项目环境影响评价技术导则 总纲\n"
        "HJ 19 环境影响评价技术导则 生态影响\n"
        "生态环境损害鉴定评估技术指南 总纲（环办政法〔2016〕67号）\n"
        "生态保护红线划定指南（环办生态〔2017〕48号）\n\n"
        "## 3 术语和定义\n"
    )
    value, evidence, confidence = _find_refs(raw.splitlines())
    assert "HJ 2.1" in value and "HJ 19" in value
    assert "生态环境损害鉴定评估技术指南 总纲" in value
    assert "生态保护红线划定指南" in value
    assert "本标准内容引用了" not in value
    assert evidence.line == 3 and confidence == 0.85


def test_law_english_name_is_not_machine_translated_when_missing():
    markdown = (
        "# 青海省气象灾害防御条例\n\n"
        "发布日期：2015年3月27日\n发布单位：青海省第十二届人民代表大会常务委员会\n"
    )
    calls = []
    block = extract_metadata(
        markdown, "law",
        translator=lambda text: calls.append(text) or "Regulations on Meteorological Disaster Prevention of Qinghai Province")
    english = block.get("英文名称")
    assert english.value == ""
    assert not english.machine_translated
    assert calls == []
    assert english.needs_review
    assert english.evidence == ""


def test_policy_translation_is_marked_machine():
    markdown = "某某政策\n发布日期：2020年1月2日\n发布单位：某某部\n"
    block = extract_metadata(markdown, "policy", translator=lambda text: "Some Policy")
    english = block.get("英文名称")
    assert english.value == "Some Policy"
    assert english.machine_translated
    assert english.needs_review


def test_missing_fields_not_fabricated():
    block = extract_metadata("普通文档正文，没有任何元数据信息。", "standard")
    for field in block.fields:
        if not field.filled:
            assert field.value in ("", "待核实")





def test_generic_section_heading_is_not_the_document_title():
    raw = (
        "## 政策动态\n\n"
        "## 中共中央 国务院 关于建立国土空间规划体系并监督实施的若干意见\n\n"
        "国土空间规划是国家空间发展的指南。\n\n"
        "## 一、重大意义\n\n"
        "各级各类空间规划在支撑城镇化快速发展方面发挥了积极作用。\n\n"
        "# 国务院办公厅 关于建立以国家公园为主体的自然保护地体系的指导意见 2019年06月26日\n"
    )
    block = extract_metadata(raw, "policy", security_default=1)
    title = block.get("中文名称")
    assert title.value == "关于建立国土空间规划体系并监督实施的若干意见"
    assert title.evidence.startswith("第3行：")
    assert "政策动态" not in title.value


def test_source_filename_supplies_publish_date_but_requires_review():
    raw = (
        "## 政策动态\n\n"
        "## 中共中央 国务院 关于建立国土空间规划体系并监督实施的若干意见\n\n"
        "正文没有写发布日期，也没有实施日期。\n"
    )
    block = extract_metadata(
        raw, "policy", security_default=1,
        source_name="TD111-1-20190523-国土空间规划体系建立与监督实施若干意见.pdf")
    published = block.get("发布日期")
    assert published.value == "2019-05-23"
    assert published.source == "filename"
    assert published.needs_review
    assert published.evidence.startswith("来源文件名：")
    # 实施日期不能从发布日/文件名推测。
    assert block.get("实施日期").value in ("", "待核实")


def test_source_filename_date_does_not_override_body_date():
    raw = (
        "# 中华人民共和国测绘法\n\n"
        "发布日期：2017年4月27日\n"
    )
    block = extract_metadata(
        raw, "law", security_default=1,
        source_name="TD112-1-19990101-中华人民共和国测绘法.pdf")
    assert block.get("发布日期").value == "2017-04-27"
    assert block.get("发布日期").source == "rule"



def test_empty_metadata_fields_counted_as_review(tmp_path):
    from docclean.config.defaults import segment_rule_for
    from docclean.models import LEVEL_REVIEW
    from docclean.validator import Validator

    raw = (
        "中华人民共和国测绘法\n"
        "发布日期：2017年4月27日\n"
        "发布单位：全国人民代表大会常务委员会\n\n"
        "# 第一章 总则\n\n## 第一条\n**立法目的**\n"
        "为了加强测绘管理，制定本法。\n"
    )
    block = extract_metadata(raw, "law", security_default=1)
    cleaned = render_metadata_block(block) + (
        "# 第一章 总则\n\n## 第一条\n**立法目的**\n为了加强测绘管理，制定本法。\n")
    validator = Validator(doc_name="中华人民共和国测绘法.docx", category="law",
                          rule=segment_rule_for("law", {}))
    summary = validator.run(
        cleaned=cleaned, raw=raw, metadata=block,
        images_dir=tmp_path / "images",
        base_name="TD112-1-20170427-中华人民共和国测绘法",
        code="TD112", security=1, title="中华人民共和国测绘法",
        source_ext=".docx")
    levels = [f.level for f in validator.findings if f.title == "元数据需复核"]
    assert levels and all(level == LEVEL_REVIEW for level in levels)
    assert summary.counts[LEVEL_REVIEW] >= 3
