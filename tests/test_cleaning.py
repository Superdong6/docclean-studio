from __future__ import annotations

import re
from pathlib import Path

from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import segment_rule_for, default_settings
from docclean.analysis.keywords import suggest_keyword


SETTINGS = default_settings()


def _clean(markdown: str, category: str = "law", doc_name: str = "测试文档",
           images_dir: Path | None = None):
    rule = segment_rule_for(category, SETTINGS)
    cleaner = Cleaner(doc_name=doc_name, category=category, rule=rule,
                      settings=SETTINGS, images_dir=images_dir,
                      options=CleanOptions(rename_images=True))
    return cleaner.clean(markdown)


def test_law_article_becomes_heading_and_keyword(sample_law_markdown: str):
    result = _clean(sample_law_markdown)
    md = result.markdown
    assert "# 第一章 总则" in md
    assert "## 第一条" in md
    assert "## 第二条" in md
    segment = md.split("## 第一条", 1)[1].split("## 第二条")[0]
    assert re.match(r"\n\*\*[^*]+\*\*  \n为了加强测绘管理", segment), segment
    assert "**第一条**" not in md


def test_titled_article_uses_heading_meaning_as_keyword():
    md = ("## 第二条 测绘基准\n"
          "国家设立和采用全国统一的大地基准、高程基准、深度基准和重力基准。\n")
    result = _clean(md)
    assert "**测绘基准**" in result.markdown
    assert "**内容概述**" not in result.markdown


def test_short_non_article_paragraph_has_no_keyword():
    md = "第一章 总则\n" + "这是很短的一句。\n"
    result = _clean(md)
    # P1：标题本身有关键词；短正文不再生成关键词。
    assert "**总则**  " in result.markdown
    body = result.markdown.split("**总则**", 1)[1]
    assert "**" not in body


def test_twenty_char_threshold():
    text = "短句。" * 4  # 12 chars
    assert not suggest_keyword(text).text or len(text) <= 20
    result = _clean("第一章 总则\n" + text + "\n")
    assert "**" not in result.markdown.split("**总则**", 1)[1]
    long_text = ("本条用于说明关键词阈值的测试段落，" * 3) + "超过二十个字必须有关键词。"
    result = _clean("第一章 总则\n" + long_text + "\n")
    assert "**" in result.markdown


def test_segmentation_limit_and_no_mid_sentence_split():
    long_text = "。".join(["这是用于测试分段边界的完整句子，不应在句子中间截断" for _ in range(40)]) + "。"
    result = _clean("第一章 总则\n" + long_text + "\n", category="generic")
    # 普通正文以 Markdown 硬换行（行尾两空格）紧邻，不再用空行拆开；
    # 每个语义分段仍应单独成行，且不超过 512 字。
    cleaned = result.markdown
    paragraphs = []
    for line in cleaned.splitlines():
        text = line.rstrip()
        if not text or text.startswith("#"):
            continue
        if re.fullmatch(r"\*\*[^*]+\*\*", text.strip()):
            continue
        if line.startswith(("中文名称", "英文名称", "发布日期", "实施日期", "作者", "日期", "来源")):
            continue
        if line.endswith("  "):
            paragraphs.append(text)
    for para in paragraphs:
        assert len(para) <= 512, len(para)
        assert para.endswith("。")
    assert len(paragraphs) >= 2, result.markdown[:500]
    # 同一标题下的同话题正文不应出现空行（无需用空行隔开硬换行段）。
    assert "\n\n这是用于测试分段边界" not in cleaned


def test_table_and_image_caption(tmp_path: Path):
    from PIL import Image
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (20, 20), (0, 0, 0)).save(images / "pic.png")
    md = (
        "第一章 总则\n"
        "表1 测绘基准一览表\n"
        "| 名称 | 用途 |\n| --- | --- |\n| 大地基准 | 定位 |\n"
        "图1 测绘示意图\n"
        "![old](images/pic.png)\n"
    )
    result = _clean(md, images_dir=images)
    out = result.markdown
    assert "<caption>表1 测绘基准一览表</caption>" in out
    assert "**测绘基准一览表**" in out
    assert "**测绘示意图**" in out
    assert "**图1 测绘示意图**" not in out
    new_img = [p for p in images.iterdir() if p.name != "pic.png"]
    assert new_img, "图片应按规范重命名"
    assert f"images/{new_img[0].name}" in out
    assert "![图1 测绘示意图]" in out


def test_figure_png_converted_to_jpg(tmp_path: Path):
    from PIL import Image
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGBA", (24, 16), (10, 20, 30, 128)).save(images / "pic.png")
    md = "图1 测试插图\n![old](images/pic.png)\n"
    result = _clean(md, images_dir=images, doc_name="示例文档")
    assert "images/示例文档-图1.jpg" in result.markdown
    assert (images / "示例文档-图1.jpg").exists()
    assert not (images / "pic.png").exists()
    assert any("JPG" in repair.reason for repair in result.repairs)


def test_preservation_counts(sample_law_markdown: str):
    result = _clean(sample_law_markdown)
    assert result.preservation["complete"], result.preservation["missing_samples"]
    assert result.preservation["missing_sentences"] == 0


def test_tibetan_and_symbols_kept():
    md = "第一章 总则\n" + "本条包含藏文 ཀྲུང་གོ 与符号 ± ≤ ≥ ∑ ∫ α β，必须保留。\n"
    result = _clean(md)
    assert "ཀྲུང་གོ" in result.markdown
    assert "±" in result.markdown and "∑" in result.markdown
