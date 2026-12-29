from __future__ import annotations

import re
from pathlib import Path

from docclean.analysis.metadata import extract_metadata
from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import default_settings, segment_rule_for


RAW = """ICS 91.120.25

P 15

备案号：56976—2017

DB

# 中华人民共和国地震行业标准

DB/T 66—2016

# 地震编目规范

# Specification for earthquake cataloguing

2016-12-29 发布

2017-05-01 实施

中国地震局 发布

## 目次

前言 …… III
1 范围 …… 1
3 术语和定义 …… 1

## 前言

本标准按照 GB/T 1.1 — 2009 给出的规则起草。

## 引言

为了规范地震编目工作，制定本标准。

## 1 范围

本标准规定了地震编目的内容和工作流程。

## 3 术语和定义

下列术语和定义适用于本文件。

## 3.1

地震基本参数 earthquake basic parameter

表征地震时间、空间、强度的几个物理量。

## 3.2

## 地震目录 earthquake catalogue

按时间顺序收录地震记录的资料。

## DB/T 66 — 2016

## 4 地震编目内容

### 4.1.1 发震时刻

发震时刻应精确到秒。

## 附录 A

(规范性附录)

地震类型代码

表 A. 1 地震类型代码表

<table><tr><td>地震类型</td><td>代码</td></tr><tr><td>天然地震</td><td>eq</td></tr></table>
"""


def _clean(raw: str):
    settings = default_settings()
    metadata = extract_metadata(raw, "standard", security_default=1)
    cleaner = Cleaner(doc_name=metadata.get("中文名称").value, category="standard",
                      rule=segment_rule_for("standard", settings), settings=settings,
                      options=CleanOptions(rename_images=False))
    return metadata, cleaner.clean(raw, metadata)


def test_standard_english_name_skips_ics_and_uses_cover_heading():
    metadata, result = _clean(RAW)
    english = metadata.get("英文名称")
    assert english.value == "Specification for earthquake cataloguing"
    assert "第15行" in english.evidence
    assert "ICS" not in english.value
    assert "英文名称：Specification for earthquake cataloguing" in result.markdown


def test_standard_cover_and_running_headers_are_removed():
    _, result = _clean(RAW)
    md = result.markdown
    assert "ICS 91.120.25" not in md
    assert "备案号" not in md
    assert "# 中华人民共和国地震行业标准" not in md
    assert "## DB/T 66 — 2016" not in md
    assert "## DB/T 66" not in md
    # 正文从前言开始，封面信息已进入元数据。
    assert "## 前言" in md
    assert result.markdown.index("## 前言") < result.markdown.index("## 1 范围")


def test_standard_heading_keyword_is_on_next_line_and_covers_body():
    _, result = _clean(RAW)
    md = result.markdown
    assert "## 前言\n**前言**  \n本标准按照" in md
    assert "## 3.1 地震基本参数 earthquake basic parameter\n**地震基本参数**  \n表征" in md
    assert "## 3.2 地震目录 earthquake catalogue\n**地震目录**  \n按时间顺序" in md
    assert "## 4.1.1 发震时刻\n**发震时刻**  \n发震时刻应精确到秒" in md
    assert "**内容概述**" not in md
    # 标题下的正文不再逐段重复关键词。
    section = md.split("## 3.1 地震基本参数", 1)[1].split("## 3.2", 1)[0]
    assert section.count("**") == 2


def test_standard_spacing_is_normalized_but_heading_space_kept():
    _, result = _clean(RAW)
    md = result.markdown
    assert "GB/T 1.1—2009" in md
    assert "GB/T 1.1 — 2009" not in md
    assert "# 中华人民共和国地震行业标准" not in md


def test_appendix_heading_and_table_keyword_have_no_numbering():
    _, result = _clean(RAW)
    md = result.markdown
    assert "## 附录 A（规范性附录） 地震类型代码" in md
    assert "**地震类型代码**" in md
    assert "**表 A. 1 地震类型代码表**" not in md
    assert "**地震类型代码表**" in md
    assert not any(re.search(r"^表\s*[A-Za-z]?\.?\s*\d", k["keyword"])
                   for k in result.keywords)

def test_toc_has_keyword_and_no_blank_before_entries():
    _, result = _clean(RAW)
    assert "## 目次\n**目次**  \n前言" in result.markdown


def test_paired_display_formula_is_not_reported_unclosed():
    from docclean.validator import Validator

    settings = default_settings()
    validator = Validator(doc_name="测试", category="standard",
                          rule=segment_rule_for("standard", settings))
    validator._check_formulas([], ["$$", "x = 1", "$$"])
    titles = [f.title for f in validator.findings]
    assert "独立公式未闭合" not in titles


def test_unclosed_display_formula_is_reported_once():
    from docclean.validator import Validator

    settings = default_settings()
    validator = Validator(doc_name="测试", category="standard",
                          rule=segment_rule_for("standard", settings))
    validator._check_formulas([], ["$$", "x = 1"])
    found = [f for f in validator.findings if f.title == "独立公式未闭合"]
    assert len(found) == 1


SPLIT_COVER_RAW = """# 中国地质调查局地质调查技术标准

DD2015-02

# 活动断层与区域地壳稳定性调查评价规

范（1:50 000、1:250 000）

中国地质调查局

2015年12月

## 目次

前言....III
引言....IV
1 范围....1
2 规范性引用文件....1
3 术语和定义....1
4 总则....2

4.1 目的....2
4.2 任务....2
9.1 活动断层图编制与报告编写 …… 15

## 前言

本标准按照 GB/T 1.1-2009 给出的规则起草。

## 1 范围

本标准规定了活动断层调查评价的基本要求。
"""


def test_wrapped_cover_title_is_joined_and_cover_removed():
    metadata, result = _clean(SPLIT_COVER_RAW)
    title = metadata.get("中文名称")
    assert title.value == "活动断层与区域地壳稳定性调查评价规范（1:50 000、1:250 000）"
    assert "范（1:50 000" in title.evidence
    assert metadata.get("标准号").value == "DD2015-02"
    body = result.markdown.split("## 目次", 1)[1]
    assert "中国地质调查局地质调查技术标准" not in body
    assert "范（1:50 000" not in body
    assert "## 前言" in body


def test_toc_entries_are_not_headings_and_get_no_keywords():
    _, result = _clean(SPLIT_COVER_RAW)
    md = result.markdown
    toc = md.split("## 前言", 1)[0]
    assert "4.1 目的....2" in toc
    assert "9.1 活动断层图编制与报告编写 …… 15" in toc
    assert "## 4.1" not in toc
    assert "**目的**" not in toc
    # 目录的后半段不能在空行后被当成正文标题。
    assert "## 9.1" not in md
    assert "**活动断层图编制与报告编写**" not in md


def test_toc_entries_get_markdown_hard_breaks_for_preview():
    _, result = _clean(RAW)
    toc = result.markdown.split("## 前言", 1)[0]
    assert "**目次**  \n前言 …… III  \n1 范围 …… 1  \n3 术语和定义 …… 1  " in toc
