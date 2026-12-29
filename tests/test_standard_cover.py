"""标准 PDF 封面字段与标题抽取回归。"""

from __future__ import annotations

from docclean.analysis.metadata import (
    _find_english,
    _find_refs,
    _find_title,
    extract_metadata,
)
from docclean.analysis.preflight import run_preflight
from docclean.naming import build_base_name
from docclean.parsers.pdf_cover import parse_standard_cover


COVER_TEXT = """ ICS   13.200
CCS   A 90
 12
天津市 地方标准
DB12/T 1451—2025

 乡镇（街道）应急预案编制导则

Guidelines for enterprises to develop emergency response plan for township (street)

2025 - 07 - 22 发布 2025 - 09 - 01 实施
天津市市场监督管理委员会  发 布
"""

BODY = """# 天 津 市 地

方 标 准

DB12/T 1451—2025

# 乡镇（街道）应急预案编制导则

# Guidelines for enterprises to develop emergency response plan for township (street)

2025-07-22 发布

2025-09-01 实施

## 目次

前言....II
1 范围....1
2 规范性引用文件....1

## 前言

本文件按照GB/T 1.1—2020《标准化工作导则 第1部分：标准化文件的结构和起草规则》的规定起草。

本文件由天津市应急管理局提出并归口。

本文件起草单位：天津市应急管理局、天津师范大学。

本文件主要起草人：张三、李四。

# 乡镇（街道）应急预案编制导则

## 1 范围

本文件规定了乡镇（街道）突发事件应急预案编制的原则。

本文件适用于本市乡镇（街道）突发事件应急预案的制修订工作。

## 2 规范性引用文件

本文件没有规范性引用文件。
"""


def test_cover_parser_extracts_standard_fields():
    fields = parse_standard_cover(COVER_TEXT)
    assert fields["标准号"]["value"] == "DB12/T 1451—2025"
    assert fields["中文名称"]["value"] == "乡镇（街道）应急预案编制导则"
    assert fields["英文名称"]["value"].startswith("Guidelines for enterprises")
    assert fields["发布日期"]["value"] == "2025-07-22"
    assert fields["实施日期"]["value"] == "2025-09-01"
    assert fields["发布单位"]["value"] == "天津市市场监督管理委员会"


def test_fragmented_cover_heading_is_skipped_without_cover_text():
    title, ev, confidence = _find_title(BODY)
    assert title == "乡镇（街道）应急预案编制导则"
    assert confidence >= 0.9
    assert ev.line == 7


def test_standard_metadata_uses_cover_and_keeps_evidence():
    fields = parse_standard_cover(COVER_TEXT)
    block = extract_metadata(BODY, "standard", security_default=1, cover_fields=fields)
    assert block.get("中文名称").value == "乡镇（街道）应急预案编制导则"
    assert block.get("标准号").value == "DB12/T 1451—2025"
    assert block.get("发布日期").value == "2025-07-22"
    assert block.get("实施日期").value == "2025-09-01"
    assert block.get("发布单位").value == "天津市市场监督管理委员会"
    assert "PDF首页" in block.get("中文名称").evidence
    # 原文没有的字段不能凭空生成
    assert block.get("替代标准").value in ("", "待核实")
    assert block.get("标准状态").value in ("", "待核实")
    # 明确写“没有规范性引用文件”时，不能把封面自身标准号当引用标准
    assert block.get("引用标准").value in ("", "待核实")




def test_preflight_uses_metadata_cover_title():
    name = "TD811-1-20250722-乡镇（街道）应急预案编制导则.pdf"
    result = run_preflight(
        BODY, original_name=name, category="standard", security=1,
        title_hint="乡镇（街道）应急预案编制导则",
        standard_no_hint="DB12/T 1451—2025")
    assert result.title_guess == "乡镇（街道）应急预案编制导则"
    ids = {f.check_id for f in result.findings}
    assert "NAME-TITLE" not in ids
    assert "STD-NO" not in ids


def test_standard_naming_uses_cover_title_and_publish_date():
    result = build_base_name(code="TD811", security=1, publish_date="2025-07-22",
                             title="乡镇（街道）应急预案编制导则")
    assert result.base_name == "TD811-1-20250722-乡镇（街道）应急预案编制导则"


def test_title_choice_ignores_post_toc_running_header():
    raw = ("# 全国生态状况调查评估技术规范\n\n# 目次\n\n1 范围........1\n\n"
           "# 全国生态状况调查评估技术规范——项目尺度生态影响评估\n\n## 前言\n\n正文。")
    title, ev, confidence = _find_title(raw)
    assert title == "全国生态状况调查评估技术规范"
    assert ev.line == 1 and confidence >= 0.9


def test_reference_section_skips_toc_lead_lines():
    raw = ("## 目次\n2 规范性引用文件....1\n## 前言\n正文。\n"
           "## 2 规范性引用文件\nGB/T 12345—2020 测试规范\n"
           "GB/T 54321—2021 另一项规范\n## 3 术语")
    value, ev, confidence = _find_refs(raw.splitlines())
    assert value == "GB/T 12345—2020 测试规范；GB/T 54321—2021 另一项规范"
    assert ev.line == 5 and confidence == 0.85


def test_long_english_title_is_normalized_but_evidence_keeps_original():
    lines = [
        "# 全国生态状况调查评估技术规范", "",
        "The Technical Specification for Investigation and Assessment of National "
        "Ecological Status — Project Dimension Ecological Impact Assessment（征求意见稿）",
        "## 前言",
    ]
    value, ev, confidence = _find_english(lines, title="全国生态状况调查评估技术规范")
    assert value == ("The Technical Specification for Investigation and Assessment "
                     "of National Ecological Status - Project Dimension Ecological Impact Assessment")
    assert "征求意见稿" not in value and "—" not in value
    assert ev.text.endswith("（征求意见稿）") and confidence == 0.5
