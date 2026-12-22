from __future__ import annotations

from pathlib import Path

from docclean.analysis.metadata import extract_metadata
from docclean.analysis.webpage import strip_web_chrome
from docclean.models import DocumentRecord
from docclean.naming import build_base_name
from docclean.pipeline import DocumentProcessor

WEB_PAGE = """# 玉树藏族自治州人民政府 ཡུས་...
首页
综合
江源玉树
领导之窗
政府信息公开
政务服务
政民互动

首页 > 政府信息公开 > 政策 > 按公文种类分类 > 玉政办函
索引号: 6327000002/2025-00023
文号： 玉政办函〔2025〕26号
发文机关：
成文日期： 2025年05月29日
主题分类:
发布日期: 2025年05月29日

# 玉树藏族自治州人民政府办公室 关于印发《玉树州2025年度地质灾害防治方案》的通知
玉政办函〔2025〕26号

各市、县人民政府，州政府各部门：

《玉树州2025年度地质灾害防治方案》已经州政府同意，现印发给你们，请认真组织实施。

玉树藏族自治州人民政府办公室
2025年5月29日

## 玉树州2025年度地质灾害防治方案
为扎实做好2025年全州地质灾害防治工作，结合实际，制定本方案。

## 一、全州地质灾害现状
2024年，全州共发生突发性地质灾害13起，未造成人员伤亡。

联系我们 | 网站地图
青ICP备2021000923号-1
版权所有：青海省玉树藏族自治州政府网
网站标识码：6327000002
"""


def test_web_chrome_removed_and_body_kept():
    cleaned = strip_web_chrome(WEB_PAGE)
    assert cleaned.detected
    assert cleaned.removed
    assert "首页 >" not in cleaned.markdown
    assert "ICP备" not in cleaned.markdown
    assert "索引号" not in cleaned.markdown
    assert "玉树州2025年度地质灾害防治方案" in cleaned.markdown
    assert "2024年，全州共发生突发性地质灾害13起" in cleaned.markdown
    assert cleaned.removed[0].start_line == 1
    assert cleaned.removed[0].end_line >= 15
    assert cleaned.metadata["发布日期"]["value"] == "2025-05-29"
    assert cleaned.metadata["成文日期"]["value"] == "2025-05-29"


def test_footer_removal_stops_before_following_attachment():
    text = WEB_PAGE.replace(
        "网站标识码：6327000002\n",
        "网站标识码：6327000002\n\n附件：2025年度地质灾害隐患点清单\n\n表2 隐患点清单\n\n| 序号 | 地点 |\n| --- | --- |\n| 1 | 某村 |\n")
    cleaned = strip_web_chrome(text)
    assert cleaned.detected
    assert "附件：2025年度地质灾害隐患点清单" in cleaned.markdown
    assert "表2 隐患点清单" in cleaned.markdown
    assert "某村" in cleaned.markdown
    assert "ICP备" not in cleaned.markdown


def test_unknown_header_line_is_preserved():
    text = WEB_PAGE.replace("首页\n综合", "某某未知栏目\n综合", 1)
    cleaned = strip_web_chrome(text)
    assert cleaned.detected
    assert "某某未知栏目" in cleaned.markdown


def test_plain_official_document_is_not_rewritten():
    text = "# 某某局关于工作的通知\n\n索引号: 123\n\n正文内容。\n"
    result = strip_web_chrome(text)
    assert not result.detected
    assert result.markdown == text.replace("\r\n", "\n").replace("\r", "\n")


def test_web_metadata_uses_inner_title_and_real_org():
    cleaned = strip_web_chrome(WEB_PAGE)
    block = extract_metadata(cleaned.markdown, "policy", security_default=1,
                             web_meta=cleaned.metadata)
    assert block.get("中文名称").value == "玉树州2025年度地质灾害防治方案"
    assert block.get("发布日期").value == "2025-05-29"
    assert block.get("发布单位").value == "玉树藏族自治州人民政府办公室"
    assert block.get("抄送单位").value == ""
    assert block.get("实施日期").value == ""
    assert block.get("密级").value == "公开"


def test_web_naming_uses_plan_title_and_publish_date():
    result = build_base_name(code="TD111", security=1, publish_date="2025-05-29",
                             title="玉树州2025年度地质灾害防治方案")
    assert result.base_name == "TD111-1-20250529-玉树州2025年度地质灾害防治方案"


def test_unreferenced_images_are_preserved_not_pruned(tmp_path: Path):
    from PIL import Image
    from docclean.cleaner import CleanOptions, Cleaner
    from docclean.config.defaults import default_settings, segment_rule_for

    images = tmp_path / "images"
    images.mkdir()
    for name in ("a.png", "b.png", "c.png"):
        Image.new("RGB", (8, 8), "white").save(images / name)
    markdown = (
        "# 测试材料\n\n## 1 示意\n\n"
        "![图1 示意](images/a.png)\n\n图1 示意\n\n"
        "正文引用另一张图片：\n\n![](images/b.png)\n"
    )
    settings = default_settings()
    cleaned = Cleaner(
        doc_name="测试材料", category="standard",
        rule=segment_rule_for("standard", settings), settings=settings,
        images_dir=images, options=CleanOptions(rename_images=False),
    ).clean(markdown)
    # 清洗只记录图片，不能因为未在 Markdown 中引用就删除转换产物。
    assert (images / "c.png").is_file()
    assert any(Path(unquote_relative(a.relative)).name == "a.png"
               for a in cleaned.images)
    assert not any("指向不存在" in w for w in cleaned.warnings)


def unquote_relative(value: str) -> str:
    from urllib.parse import unquote
    return unquote(value)


def test_keyword_context_is_short_and_sent_in_bounded_chunks():
    class FakeAssist:
        def __init__(self) -> None:
            self.contexts: list[str] = []
            self.chunks: list[str] = []

        def keywords(self, chunk: str, context: str = "") -> dict:
            self.contexts.append(context)
            self.chunks.append(chunk)
            return {"keywords": []}

    long_text = "\n\n".join("第%d段。" % i + "内容" * 600 for i in range(6))
    assist = FakeAssist()
    processor = DocumentProcessor({
        "deepseek": {"keyword_chunk_chars": 1500, "keyword_max_chunks": 3,
                     "keyword_context_chars": 240}})
    record = DocumentRecord(doc_id="d", source_path="a.docx",
                            original_name="a.docx", suffix=".docx")
    processor._remote_keywords(assist, long_text, record,
                               title="玉树州2025年度地质灾害防治方案",
                               category="policy")
    assert assist.chunks and len(assist.chunks) <= 3
    assert all(len(chunk) <= 1500 for chunk in assist.chunks)
    assert all(len(context) <= 240 for context in assist.contexts)
    usage = record.ai_usage[-1]
    assert usage["purpose"] == "关键词"
    assert usage["chars_sent"] <= usage["doc_chars"] + usage["chunks"] * 240
    assert all("内容" * 600 not in context for context in assist.contexts)
