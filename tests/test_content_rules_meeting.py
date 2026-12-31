"""Regression tests for the policy document / meeting cleanup requirements (2026-12-31)."""
from __future__ import annotations

import re
from pathlib import Path

from docclean.analysis.classifier import classify_document
from docclean.analysis.metadata import _find_doc_number, extract_metadata
from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import default_settings, segment_rule_for
from docclean.markdown_parser import parse_markdown
from docclean.markdown_tables import remove_outer_table_borders
from docclean.packager import archive_unreferenced_images, referenced_image_names


def _cleaner(category: str = "policy") -> Cleaner:
    settings = default_settings()
    return Cleaner(
        doc_name="特别重大自然灾害损失统计调查制度", category=category,
        rule=segment_rule_for(category, settings), settings=settings,
        options=CleanOptions(rename_images=False))


def test_statistics_investigation_system_is_policy_and_extracts_approval_number():
    # Put the form after 120+ lines, as it appears after the report catalogue in
    # the real policy PDF.  The old 120-line scan missed the approval number and
    # the old 120-line organisation scan left 发布单位 as 待核实.
    lines = ["# 特别重大自然灾害损失统计调查制度", "",
             "根据《中华人民共和国统计法》等规定制定。", ""]
    lines += [f"目录条目{i}" for i in range(130)]
    lines += ["",
              '<div class="docclean-form-layout">',
              "  <div>制定机关：国家防灾减灾救灾委员会办公室、应急管理部</div>",
              "  <div>批准文号：国统制〔2024〕82号</div>",
              "</div>", ""]
    raw = "\n".join(lines)
    result = classify_document(raw, "TD111-1-20240316-特别重大自然灾害损失统计调查制度.pdf")
    assert result.key == "policy", result.scores
    block = extract_metadata(raw, "policy", source_name="TD111-20240316.pdf")
    assert block.get("文号").value == "国统制〔2024〕82号"
    assert block.get("文号").source == "rule"
    assert block.get("发布单位").value == "国家防灾减灾救灾委员会办公室、应急管理部"
    assert "批准文号：国统制〔2024〕82号" in block.get("文号").evidence
    assert block.get("文号").value.endswith("82号")


def test_labeled_values_stop_before_neighbouring_source_cell():
    table_line = (
        '<table><tr><td>文号：某政办发〔2025〕12号</td>'
        '<td>来源:某市人民政府网站</td></tr></table>'
    )
    found = _find_doc_number([table_line])
    assert found is not None
    assert found[0] == "某政办发〔2025〕12号", found
    assert "来源" not in found[0]


def test_content_table_gets_outer_frame_removed_but_inner_grid_kept(tmp_path):
    table = (
        "<table><caption>表1 示例</caption><thead>"
        "<tr><th colspan=\"2\">甲</th></tr><tr><th>指标</th><th>值</th></tr>"
        "</thead><tbody><tr><td rowspan=\"2\">A</td><td>1</td></tr>"
        "<tr><td>2</td></tr></tbody></table>"
    )
    cleaned = remove_outer_table_borders(table)
    assert 'class="docclean-table"' in cleaned
    assert "border: none" in cleaned
    # Outer cells lose their outer side but keep inner separators; a normal table
    # still produces valid HTML after the styling pass.
    from lxml import html as lxml_html
    root = lxml_html.fragment_fromstring(cleaned, create_parent="div")
    cells = root.xpath(".//th|.//td")
    assert cells
    assert "border-top: none" in cells[0].get("style", "")
    assert "border-left: none" in cells[0].get("style", "")
    last = cells[-1]
    assert "border-bottom: none" in last.get("style", "")
    assert "border-right: none" in last.get("style", "")
    # Inner cells are not bloated with four inline declarations; the shared
    # preview stylesheet still gives them a 1px grid.
    assert "border-top: none" not in cells[1].get("style", "")
    from docclean.markdown_preview import markdown_to_html
    assert "th, td { border: 1px solid #999;" in markdown_to_html("<table></table>")

    raw = "| 指标 | 数值 |\n| --- | --- |\n| 甲 | 1 |\n"
    result = _cleaner().clean(raw, None)
    assert "<table" in result.markdown and "docclean-table" in result.markdown
    assert "| 指标 | 数值 |" not in result.markdown
    assert "border-top: none" in result.markdown


def test_long_text_is_split_at_sentence_boundaries_and_same_keyword_repeats_across_chunks():
    sentence = "这是用于检验语义分段的完整句子。"
    long_text = sentence * 60             # ~960 chars, requiring two chunks
    cleaner = _cleaner()
    segments = cleaner._segment(long_text)
    assert len(segments) == 2
    assert all(len(part) <= cleaner.rule.max_chars for part in segments)
    assert max(map(len, segments)) - min(map(len, segments)) <= 2
    assert "".join(segments) == long_text

    result = _cleaner().clean("## 主要指标说明\n\n" + long_text + "\n", None)
    keyword_lines = re.findall(r"^\*\*([^*\n]+)\*\*  $", result.markdown, re.M)
    # The heading keyword can be present once; every chunk keyword is the same
    # topic label and is repeated instead of inventing a label per chunk.
    chunk_keywords = [kw for kw in keyword_lines if kw != "主要指标说明"]
    assert len(chunk_keywords) >= 2
    assert len(set(chunk_keywords)) == 1
    assert not re.match(r"^[0-9]", chunk_keywords[0])
    assert all(len(line) <= 512 for line in result.markdown.splitlines()
               if line.strip() and not line.lstrip().startswith("<"))


def test_long_numbered_list_item_splits_and_repeats_same_keyword_without_item_number():
    sentence = "这是用于检验语义分段的完整句子。"
    raw = "## 主要指标说明\n\n1. 测试指标说明：" + sentence * 55 + "\n"
    result = _cleaner().clean(raw, None)
    block_keywords = [item["keyword"] for item in result.keywords
                      if item["keyword"] != "主要指标说明"]
    assert len(block_keywords) >= 2
    assert len(set(block_keywords)) == 1
    assert not re.match(r"^[0-9]", block_keywords[0])
    # Each continuation keeps the same label and the item number only starts the
    # first chunk; no line exceeds the configured limit.
    assert result.markdown.count("**" + block_keywords[0] + "**") >= 2
    assert all(len(line) <= 512 for line in result.markdown.splitlines()
               if line.strip() and not line.lstrip().startswith("<"))
    # The table-field validator must no longer see adjacent duplicates: these
    # repeated keywords are separated by their chunk bodies.
    from docclean.validator import Validator
    validator = Validator(doc_name="主要指标说明", category="policy",
                          rule=segment_rule_for("policy", default_settings()))
    validator._check_keywords(parse_markdown(result.markdown),
                              result.markdown.split("\n"))
    assert not any(f.title == "关键词重复" for f in validator.findings)


def test_unreferenced_images_are_moved_to_audit_not_left_in_deliverable(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    (images / "fig one.jpg").write_bytes(b"linked")
    (images / "ref2.png").write_bytes(b"html linked")
    (images / "orphan-table.jpg").write_bytes(b"orphan")
    markdown = ("![图1 示意图](images/fig%20one.jpg)\n\n"
                '<img src="images/ref2.png" alt="表图">\n')
    assert referenced_image_names(markdown) == {"fig one.jpg", "ref2.png"}
    archive = tmp_path / "audit" / "unreferenced-images"
    moved = archive_unreferenced_images(images, markdown, archive)
    assert moved == ["orphan-table.jpg"]
    assert (archive / "orphan-table.jpg").read_bytes() == b"orphan"
    assert not (images / "orphan-table.jpg").exists()
    assert (images / "fig one.jpg").is_file() and (images / "ref2.png").is_file()
    # A second pass is a no-op and never loses linked images.
    assert archive_unreferenced_images(images, markdown, archive) == []
