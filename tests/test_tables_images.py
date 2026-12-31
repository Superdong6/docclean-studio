from __future__ import annotations

import re
from pathlib import Path

from docclean.markdown_tables import (
    md_table_to_html,
    normalize_html_table,
    split_inline_table_notes,
    validate_html_table,
)


def test_markdown_table_to_html():
    md = "| 名称 | 用途 |\n| --- | --- |\n| 大地基准 | 定位 |\n| 高程基准 | 高程 |"
    html = md_table_to_html(md)
    assert html.startswith("<table")
    assert "<thead>" in html and "<tbody>" in html
    assert "<th>名称</th>" in html
    info = validate_html_table(html)
    assert info.rows == 3 and info.columns == 2
    assert not [i for i in info.issues if i.severity == "fail"]


def test_rowspan_colspan_preserved():
    html = (
        '<table><caption>测试表</caption><thead><tr><th colspan="2">合并表头</th></tr></thead>'
        '<tbody><tr><td rowspan="2">A</td><td>B</td></tr><tr><td>C</td></tr></tbody></table>'
    )
    info = validate_html_table(html)
    assert info.has_caption and info.caption == "测试表"
    assert len(info.spans) >= 2
    assert not [i for i in info.issues if i.severity == "fail"]


def test_rowspan_occupancy_does_not_report_missing_columns():
    html = (
        '<table><caption>合并表</caption><thead><tr><th colspan="2">项目</th></tr></thead>'
        '<tbody><tr><td rowspan="2">甲</td><td>1</td></tr><tr><td>2</td></tr></tbody></table>'
    )
    info = validate_html_table(html)
    assert info.columns == 2
    assert not [issue for issue in info.issues
                if "列数不一致" in issue.message or "单元格不连续" in issue.message]
    assert not [issue for issue in info.issues if issue.severity == "fail"]


def test_rowspan_overflow_gets_a_review_finding():
    html = ('<table><caption>溢出</caption><thead><tr><th>列</th></tr></thead>'
            '<tbody><tr><td rowspan="2">值</td></tr></tbody></table>')
    issues = validate_html_table(html).issues
    assert any(i.severity == "review" and "rowspan=2 超出表格末尾" in i.message
               for i in issues)


def test_inline_table_notes_split_into_breaks_without_changing_text():
    raw = (
        '<table><tr><td>姓名</td><td>值</td></tr><tr><td>张三</td>'
        '<td>单位负责人：张三 填表人：李四    注1:甲 注2:乙</td></tr></table>'
    )
    normalized = normalize_html_table(raw)
    marked = split_inline_table_notes(normalized)
    assert "张三<br>填表人：李四" in marked
    assert "注1:甲<br>注2:乙" in marked
    # Only line breaks inserted (whitespace before a break is collapsed), no text lost.
    assert "".join(marked.replace("<br>", "").split()) == "".join(normalized.split())


def test_table_with_stray_inside_text_is_not_rewritten_or_dropped():
    frag = ("<table><tr><td>指标</td><td>值</td></tr>"
            "<tr><td>甲</td><td>1</td></tr>表注：仅作说明</table>")
    assert normalize_html_table(frag) == frag


def test_empty_images_dir_in_folder(tmp_path: Path, sample_docx: Path):
    from docclean.packager import package_document
    pkg = package_document(
        output_dir=tmp_path / "out", base_name="TD112-1-20170701-测试",
        source_path=sample_docx, cleaned_markdown="# 标题\n\n正文。\n",
        images_dir=tmp_path / "empty_images", report_markdown="# 质检报告\n\n通过\n",
        audit_dir=tmp_path / "audit")
    folder = Path(pkg.package_dir)
    assert (folder / "images").is_dir() and not any((folder / "images").iterdir())
    assert not (folder / "质检报告.md").exists()
    assert (tmp_path / "audit" / "质检报告.md").is_file()
    assert list(folder.glob("*.md")) and list(folder.glob("*.docx"))
    assert pkg.zip_path == "" and not list((tmp_path / "out").glob("*.zip"))


def test_explicit_zip_export_keeps_empty_images_dir(tmp_path: Path, sample_docx: Path):
    from docclean.packager import inspect_zip, package_document
    pkg = package_document(
        output_dir=tmp_path / "out", base_name="TD112-1-20170701-测试",
        source_path=sample_docx, cleaned_markdown="# 标题\n\n正文。\n",
        images_dir=tmp_path / "empty_images", report_markdown="# 质检报告\n\n通过\n",
        create_zip=True, audit_dir=tmp_path / "audit")
    info = inspect_zip(pkg.zip_path)
    assert info["has_images_dir"] and info["has_md"] and not info["has_report"]
    assert not info["unsafe"]

def test_mineru_table_gets_caption_thead_and_th():
    from docclean.cleaner import Cleaner
    from docclean.config.defaults import segment_rule_for

    raw = (
        "## 一、全州地质灾害现状\n\n"
        "2024年突发地质灾害情况一览表\n\n"
        "<table><tr><td>序号</td><td>市（县）</td></tr>"
        "<tr><td>1</td><td>囊谦县</td></tr></table>\n\n"
        "正文继续。\n"
    )
    cleaner = Cleaner(doc_name="玉树州2025年度地质灾害防治方案",
                      category="policy", rule=segment_rule_for("policy", {}))
    result = cleaner.clean(raw)
    assert "<caption>2024年突发地质灾害情况一览表</caption>" in result.markdown
    assert "<thead>" in result.markdown and "<tbody>" in result.markdown
    assert re.search(r"<th[^>]*>序号</th>", result.markdown)
    assert "**2024年突发地质灾害情况一览表**" in result.markdown


def test_broken_image_link_is_reported(tmp_path: Path):
    from docclean.config.defaults import segment_rule_for
    from docclean.validator import Validator

    images = tmp_path / "images"
    images.mkdir()
    cleaned = "正文。\n\n![图1 示意](images/missing.jpg)\n"
    validator = Validator(doc_name="矿山生态保护修复工程质量验收规范",
                          category="standard", rule=segment_rule_for("standard", {}))
    validator._check_images(cleaned, images, cleaned.splitlines())
    assert any(f.check_id == "10-image" and "链接失效" in f.title
               for f in validator.findings)


def test_take_caption_skips_trailing_blank_paragraphs():
    from docclean.parsers.docx_parser import DocxParser

    out = ["前文", "", "表1 测绘基准一览表", "", ""]
    assert DocxParser._take_caption(out) == "表1 测绘基准一览表"
    assert out == ["前文"]
