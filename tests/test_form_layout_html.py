"""Regression tests for bbox-restored two-column form headers and multi-column footers.

These use a miniature MinerU layout.json with real-like coordinates.  The real
20261230 policy sample has 28 recovered headers and 20 footers; the fixture keeps
the same geometry and labels so the logic is deterministic and offline.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import default_settings, segment_rule_for
from docclean.form_layout import (
    extract_layout_forms,
    is_form_layout_html,
    is_form_layout_markdown,
    restore_form_layouts,
)
from docclean.markdown_parser import parse_markdown
from docclean.markdown_preview import _inline, markdown_to_html
from docclean.models import ConversionOutput
from docclean.pipeline import DocumentProcessor
from docclean.validator import Validator


RAW = """## （一）农村居民住房受损情况统计表

____省（自治区、直辖市）

____市（自治州、盟、地区）

____县（市、区、自治县、旗、自治旗、特区、林区）

行政区划代码：

填报单位(盖章):

20 年 月

表 号：B01

制定机关：国家防灾减灾救灾委员会办公室、应急管理部

批准机关：国家统计局

批准文号：国统制〔2024〕82号

有效期至：2027年3月

<table>
<caption>表1 农村居民住房受损情况统计表</caption>
<thead><tr><th>指标名称</th><th>代码</th><th>数量</th></tr></thead>
<tbody><tr><td>倒塌住房</td><td>B01001</td><td>1</td></tr></tbody>
</table>

单位负责人：

填表人：

报出日期： 年 月 日

## 填报说明

本表适用于农村居民住房受损情况统计。
"""

RIGHT_ROWS = [
    ("表 号：B01", 290, 113, 356, 125),
    ("制定机关：国家防灾减灾救灾委员会办公室、应急管理部", 290, 126, 509, 139),
    ("批准机关：国家统计局", 290, 141, 386, 153),
    ("批准文号：国统制〔2024〕82号", 290, 155, 424, 168),
    ("有效期至：2027年3月", 291, 169, 387, 180),
]
LEFT_ROWS = [
    ("____省（自治区、直辖市）", 76, 113, 195, 126),
    ("____市（自治州、盟、地区）", 76, 127, 203, 139),
    ("____县（市、区、自治县、旗、自治旗、特区、林区）", 76, 141, 279, 153),
    ("行政区划代码：", 76, 154, 139, 167),
    ("填报单位(盖章):", 76, 169, 151, 180),
    ("20 年 月", 235, 169, 283, 180),
]


def _line(text, x0, y0, x1, y1):
    return {"bbox": [x0, y0, x1, y1], "spans": [{"content": text}]}


def _para(text, x0, y0, x1, y1):
    box = [x0, y0, x1, y1]
    return {"type": "text", "bbox": box, "lines": [_line(text, x0, y0, x1, y1)]}


def _split(text, y0, label):
    box = [76, y0, min(510, 76 + len(text) * 7), y0 + 12]
    return {"type": "table_footnote", "bbox": box,
            "lines": [_line(text, box[0], box[1], box[2], box[3])]}


def layout_document():
    blocks = [_para("（一）农村居民住房受损情况统计表", 174, 79, 427, 98)]
    # MinerU reading order puts every left-column field first, then the right column.
    blocks += [_para(*row) for row in LEFT_ROWS]
    blocks += [_para(*row) for row in RIGHT_ROWS]
    blocks.append({
        "type": "table", "bbox": [72, 181, 521, 753],
        "blocks": [
            {"type": "table_body", "bbox": [72, 181, 521, 753], "lines": []},
            _split("单位负责人：", 715, "unit"),
            _split("填表人：", 715, "filler"),
            _split("报出日期：", 715, "report"),
        ],
    })
    return {"pdf_info": [{"page_idx": 14, "page_size": [595, 841], "para_blocks": blocks}]}


def write_layout(tmp_path: Path) -> Path:
    p = tmp_path / "layout.json"
    p.write_text(json.dumps(layout_document(), ensure_ascii=False), encoding="utf-8")
    return p


def test_extract_layout_forms_pairs_left_and_right_by_bbox_not_reading_order(tmp_path):
    forms = extract_layout_forms(layout_document())
    assert len(forms) == 1
    form = forms[0]
    assert form.page == 15 and form.code == "B01"
    assert form.left[0].startswith("____省") and form.left[-1] == "20 年 月"
    assert form.right[0] == "表 号：B01" and form.right[-1].startswith("有效期至：")
    assert [f.split("：")[0] for f in form.footer] == ["单位负责人", "填表人", "报出日期"]


def test_restore_pairs_two_column_header_and_three_column_footer_without_duplication(tmp_path):
    layout = write_layout(tmp_path)
    out, report = restore_form_layouts(RAW, [str(layout)])
    assert report.changed and report.warned == []
    assert (report.headers, report.footers) == (1, 1)
    blocks = parse_markdown(out)
    forms = [b for b in blocks if b.kind == "html" and is_form_layout_html(b.text)]
    assert len(forms) == 2, "header and footer should each become an HTML layout block"
    assert not any(b.kind == "table" and is_form_layout_markdown(b.text) for b in blocks)
    header, footer = forms[0].text, forms[1].text
    assert 'class="docclean-form-layout docclean-form-header"' in header
    assert "width: 85%" in header and "display: flex; justify-content: space-between;" in header
    # Each header column is a wrapper with one source row per child div, in source order.
    assert header.count('<div style="line-height: 1.8;">') == 2
    assert "<div>____省（自治区、直辖市）</div>" in header
    assert "<div>表 号：B01</div>" in header
    assert "<div>有效期至：2027年3月</div>" in header
    # Three footer fields share one flex row; the richer raw report date wins.
    assert 'class="docclean-form-layout docclean-form-footer"' in footer
    assert "<div>单位负责人：</div>" in footer and "<div>填表人：</div>" in footer
    assert "<div>报出日期： 年 月 日</div>" in footer
    # No document wrapper/comments: this is a fragment embedded in Markdown.
    assert "<html" not in out.lower() and "<body" not in out.lower()
    assert "<!--" not in out
    # Old vertical fragments were replaced, not duplicated.
    assert out.count("单位负责人：") == 1 and out.count("填表人：") == 1
    assert out.count("报出日期： 年 月 日") == 1
    assert "\n单位负责人：" not in out and "\n填表人：" not in out
    # The content table is preserved and the explanatory paragraph remains.
    assert "<caption>表1 农村居民住房受损情况统计表</caption>" in out
    assert out.endswith("## 填报说明\n\n本表适用于农村居民住房受损情况统计。\n")


def test_restore_is_idempotent_and_missing_or_bad_layout_never_changes_text(tmp_path):
    missing, r0 = restore_form_layouts(RAW, [])
    assert missing == RAW and not r0.changed and r0.warned == []
    bad = tmp_path / "layout.json"
    bad.write_text("{not-json", encoding="utf-8")
    unchanged, report = restore_form_layouts(RAW, [str(bad)])
    assert unchanged == RAW and not report.changed and report.warned
    p = tmp_path / "good"
    p.mkdir()
    layout = write_layout(p)
    first, r1 = restore_form_layouts(RAW, [layout])
    second, r2 = restore_form_layouts(first, [layout])
    assert r1.changed and first != RAW
    assert second == first and not r2.changed and r2.warned == []


def test_cleaner_and_validator_treat_html_forms_as_layout_not_content_tables(tmp_path):
    layout = write_layout(tmp_path)
    restored, report = restore_form_layouts(RAW, [layout])
    settings = default_settings()
    rule = segment_rule_for("policy", settings)
    result = Cleaner(doc_name="特别重大自然灾害损失统计调查制度", category="policy",
                     rule=rule, settings=settings,
                     options=CleanOptions(rename_images=False)).clean(restored)
    blocks = parse_markdown(result.markdown)
    forms = [b for b in blocks if b.kind == "html" and is_form_layout_html(b.text)]
    assert len(forms) == 2
    assert not any("缺少关键词" in w and "表" in w for w in result.warnings)
    assert 'class="docclean-form-layout docclean-form-header"' in forms[0].text
    assert "<div>____省（自治区、直辖市）</div>" in forms[0].text
    assert "<div>单位负责人：</div>" in forms[1].text
    assert "报出日期" in forms[1].text

    validator = Validator(doc_name="特别重大自然灾害损失统计调查制度", category="policy",
                          rule=rule, settings=settings)
    validator._check_tables(blocks, result.markdown.split("\n"))
    assert not any(f.check_id == "08-table" and
                   ("缺少表名" in f.message or "缺少表格 caption" in f.message)
                   for f in validator.findings)
    assert any("HTML 表单版式" in x for x in validator.unverifiable)
    validator2 = Validator(doc_name="x", category="policy", rule=rule, settings=settings)
    validator2._check_keywords(blocks, result.markdown.split("\n"))
    assert any("HTML 表单版式" in x for x in validator2.unverifiable)
    assert not any(f.check_id == "07-keyword" and "缺少关键词" in f.message for f in validator2.findings)


def test_shared_desktop_and_web_preview_render_flex_forms_and_qt_fallback(tmp_path):
    layout = write_layout(tmp_path)
    restored, _ = restore_form_layouts(RAW, [layout])
    cleaned = Cleaner(doc_name="特别重大自然灾害损失统计调查制度", category="policy",
                      rule=segment_rule_for("policy", default_settings()),
                      settings=default_settings(),
                      options=CleanOptions(rename_images=False)).clean(restored).markdown
    desktop = markdown_to_html(cleaned)
    # Browser/desktop shared renderer keeps the saved flex fragment untouched.
    assert 'class="docclean-form-layout docclean-form-header"' in desktop
    assert "display: flex" in desktop and "____省（自治区、直辖市）" in desktop
    assert "<strong>____省" not in desktop
    # Qt rich text has no flexbox: the compatibility rendering is a borderless table.
    qt = markdown_to_html(cleaned, qt_compat=True)
    assert '<table border="0"' in qt
    assert "____省（自治区、直辖市）<br>____市（自治州、盟、地区）" in qt
    assert "docclean-form-header" not in qt
    # Web preview sanitises CSS but retains the safe flex layout and all field text.
    from docclean.web.preview import render_preview_markdown
    web = render_preview_markdown(cleaned)
    assert "docclean-form-layout" in web and "display: flex" in web
    assert "____省（自治区、直辖市）" in web
    assert "<strong>____省" not in web
    # Protection is limited to the restored form block; ordinary emphasis still works.
    assert _inline("__普通加粗__") == "<strong>普通加粗</strong>"


def test_pipeline_applies_form_restore_before_put_and_both_cached_and_uncached_paths(tmp_path, monkeypatch):
    layout = write_layout(tmp_path)
    processor = DocumentProcessor(default_settings(), logger=lambda msg: None)
    job = tmp_path / "job"
    images = tmp_path / "images"
    job.mkdir()
    images.mkdir()
    item = SimpleNamespace(path=str(tmp_path / "ignored.pdf"))
    record = SimpleNamespace(suffix=".pdf", sha256="a" * 64, force_mineru=False, cache_hit=False)
    calls = []

    def fake_uncached(item, job, images_dir, record, options):
        calls.append(1)
        return ConversionOutput(markdown=RAW, tool="fake", artifacts=[str(layout)])

    monkeypatch.setattr(processor, "_convert_uncached", fake_uncached)
    # No-cache branch goes through the same hook.
    options0 = SimpleNamespace(cache_dir="", security=1, mineru_cloud=True, offline=False,
                               cloud_approved=set())
    out0 = processor._convert(item, job, images, record, options0)
    assert len(calls) == 1 and "docclean-form-header" in out0.markdown
    assert any("两列表单表头" in w for w in out0.warnings)
    # Cached branch: conversion writes the RESTORED markdown, next hit reuses it.
    options = SimpleNamespace(cache_dir=str(tmp_path / "cache"), security=1,
                              mineru_cloud=True, offline=False, cloud_approved=set())
    out1 = processor._convert(item, job, images, record, options)
    assert len(calls) == 2 and "报出日期： 年 月 日" in out1.markdown
    hit = processor._convert(item, job, images, record, options)
    assert len(calls) == 2 and hit.cached
    assert hit.markdown == out1.markdown


def test_escaped_single_underscore_header_does_not_swallow_next_form_footer(tmp_path):
    """MinerU can emit \\_市 for a blank and still read the second form's footer."""
    doc = layout_document()
    second = copy.deepcopy(doc['pdf_info'][0])
    second['page_idx'] = 15
    second = json.loads(json.dumps(second, ensure_ascii=False).replace('B01', 'B02'))
    for block in second['para_blocks']:
        for line in block.get('lines', []):
            for span in line.get('spans', []):
                if '____市' in span.get('content', ''):
                    span['content'] = span['content'].replace('____市', '\\_市')
    doc['pdf_info'].append(second)
    layout = tmp_path / 'layout.json'
    layout.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    second_raw = RAW.replace('B01', 'B02').replace(
        "____市（自治州、盟、地区）", "\\_市（自治州、盟、地区）"
    )
    out, report = restore_form_layouts(RAW + "\n" + second_raw, [str(layout)])
    assert (report.headers, report.footers) == (2, 2)
    assert (report.partial_footers, report.missing_footers, report.warned) == (0, 0, [])
    forms = [b for b in parse_markdown(out) if b.kind == 'html' and is_form_layout_html(b.text)]
    assert len(forms) == 4
    assert sum('docclean-form-header' in b.text for b in forms) == 2
    assert sum('docclean-form-footer' in b.text for b in forms) == 2
    # The escaped one-underscore OCR blank is rendered as a literal blank in the
    # second two-column header, not left behind and never expanded into a footer.
    assert ">_市（自治州、盟、地区）</div>" in out
    assert "\\_市（自治州、盟、地区）" not in out
    assert not any(b.kind == 'para' and b.text.lstrip().startswith('\\_市')
                   for b in parse_markdown(out))
    assert out.count('单位负责人：') == 2 and out.count('报出日期： 年 月 日') == 2


def test_partial_or_missing_footer_is_reviewed_without_inventing_fields(tmp_path):
    partial = layout_document()
    table = next(b for b in partial['pdf_info'][0]['para_blocks'] if b.get('type') == 'table')
    table['blocks'] = [b for b in table['blocks'] if b.get('type') != 'table_footnote'
                       or '报出日期' not in json.dumps(b, ensure_ascii=False)]
    layout = tmp_path / 'layout.json'
    layout.write_text(json.dumps(partial, ensure_ascii=False), encoding='utf-8')
    raw_without_report = '\n'.join(
        line for line in RAW.split('\n') if not line.startswith('报出日期：'))
    out, report = restore_form_layouts(raw_without_report, [str(layout)])
    assert (report.headers, report.footers) == (1, 1)
    assert (report.partial_footers, report.missing_footers) == (1, 0)
    assert any('表尾只识别到 2 个字段' in w and '未编造' in w for w in report.warned)
    forms = [b for b in parse_markdown(out) if b.kind == 'html' and is_form_layout_html(b.text)]
    assert len(forms) == 2
    footer = forms[1].text
    assert 'docclean-form-footer' in footer
    assert '<div>单位负责人：</div>' in footer and '<div>填表人：</div>' in footer
    assert '报出日期' not in footer
    # A form with no usable footer boxes keeps its original fields and gets no fabricated HTML.
    missing = layout_document()
    table = next(b for b in missing['pdf_info'][0]['para_blocks'] if b.get('type') == 'table')
    table['blocks'] = [b for b in table['blocks'] if b.get('type') != 'table_footnote']
    layout.write_text(json.dumps(missing, ensure_ascii=False), encoding='utf-8')
    raw_without_footnotes = '\n'.join(
        line for line in raw_without_report.split('\n')
        if not line.strip().startswith(('单位负责人：', '填表人：')))
    out2, report2 = restore_form_layouts(raw_without_footnotes, [str(layout)])
    assert (report2.headers, report2.footers) == (1, 0)
    assert (report2.partial_footers, report2.missing_footers) == (0, 1)
    assert any('未恢复为多列表尾' in w for w in report2.warned)
    assert '单位负责人：' not in out2 and '报出日期：' not in out2
    assert 'docclean-form-footer' not in out2
