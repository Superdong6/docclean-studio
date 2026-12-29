"""清洗对照三列预览：Markdown 渲染器与 PDF 预览。"""

from __future__ import annotations

import pytest


def test_metadata_table_and_keyword_break() -> None:
    from docclean.ui.markdown_preview import markdown_to_html

    markdown = (
        "标题：测试文档\n"
        "发布日期：2025-05-29\n"
        "\n"
        "# 一级标题\n"
        "\n"
        "**关键词**\n"
        "正文第一段。\n"
    )
    html = markdown_to_html(markdown, title="测试")
    assert 'table class="meta"' in html
    assert "<th>标题</th><td>测试文档</td>" in html
    assert "<h1>一级标题</h1>" in html
    assert "<strong>关键词</strong><br>" in html


def test_raw_html_table_caption_and_merge_attributes_are_preserved() -> None:
    from docclean.ui.markdown_preview import markdown_to_html

    markdown = (
        "## 表1 测试表\n"
        "\n"
        "<table><caption>表1 测试表</caption><thead><tr>"
        "<th>项目</th><th>数值</th></tr></thead><tbody>"
        '<tr><td rowspan="2">甲</td><td>1</td></tr>'
        '<tr><td colspan="1">2</td></tr></tbody></table>\n'
    )
    html = markdown_to_html(markdown)
    assert "<table>" in html
    assert "<caption>表1 测试表</caption>" in html
    assert "<thead>" in html and "<tbody>" in html
    assert 'rowspan="2"' in html
    assert 'colspan="1"' in html


def test_image_becomes_figure_with_caption_and_relative_src() -> None:
    from docclean.ui.markdown_preview import markdown_to_html

    html = markdown_to_html("![图1 测绘示意图](images/示例-图1.jpg)")
    assert '<div class="figure">' in html
    assert 'src="images/示例-图1.jpg"' in html
    assert '<div class="caption">图1 测绘示意图</div>' in html


def test_formula_scripts_greek_and_frac_are_rendered_locally() -> None:
    from docclean.ui.markdown_preview import markdown_to_html

    markdown = (
        "行内公式 $K_T$ 与 $\\Delta LU_{i}$。\n"
        "\n"
        "$$\\frac{a}{b}$$\n"
    )
    html = markdown_to_html(markdown)
    body = html.split("<body>", 1)[1].split("</body>", 1)[0]
    # 公式用离线 matplotlib mathtext 真实排版为内嵌 PNG（不是把 TeX 源码当普通文字）。
    assert body.count("data:image/png;base64,") >= 3
    assert body.count('class="math-img"') >= 3
    assert body.count('class="math-block"') == 1
    assert "$" not in body
    assert html.count('<a name="mdline-1">') == 1
    assert '<a name="mdline-3">' in html


def test_display_math_inside_paragraph_does_not_leave_dollar_signs() -> None:
    from docclean.ui.markdown_preview import markdown_to_html

    html = markdown_to_html("计算 $$a+b$$ 的值。")
    assert "a+b" in html
    assert "$" not in html.split("<body>", 1)[1]


def test_pipe_table_renders_as_html_table() -> None:
    from docclean.ui.markdown_preview import markdown_to_html

    html = markdown_to_html("| 名称 | 数值 |\n| --- | --- |\n| 甲 | 1 |\n")
    assert "<table>" in html
    assert "<th>名称</th>" in html
    assert "<td>甲</td>" in html


def test_pdf_preview_loads_valid_pdf(tmp_path, monkeypatch) -> None:
    pytest.importorskip("PySide6")
    pytest.importorskip("pypdf")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    from pypdf import PdfWriter

    pdf_path = tmp_path / "blank.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=300, height=400)
    with open(pdf_path, "wb") as fh:
        writer.write(fh)

    from PySide6.QtWidgets import QApplication

    from docclean.ui.pdf_preview import PDF_AVAILABLE, PdfPreviewWidget

    if not PDF_AVAILABLE:
        pytest.skip("当前 PySide6 未包含 QtPdf")
    app = QApplication.instance() or QApplication([])
    widget = PdfPreviewWidget()
    try:
        assert widget.load(pdf_path) is True
        assert "1 页" in widget.hint.text()
        assert widget.load(tmp_path / "missing.pdf") is False
        widget.clear()
    finally:
        widget.deleteLater()
        app.processEvents()


def test_three_column_compare_layout_and_render(tmp_path, monkeypatch) -> None:
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DOCCLEAN_CONFIG_DIR", str(tmp_path / "config"))

    from PySide6.QtWidgets import QApplication, QTextBrowser

    from docclean.models import DocumentRecord
    from docclean.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        assert window.source_stack.count() == 2
        assert isinstance(window.preview, QTextBrowser)
        assert window.tabs.tabText(2) == "图片资源"
        record = DocumentRecord(
            doc_id="1", source_path=str(tmp_path / "x.docx"),
            original_name="x.docx", suffix=".docx", category="standard",
            security=1, title="测试标准", status="需人工复核",
            base_name="TD811-1-20250101-测试标准",
            raw_markdown="原始正文",
            cleaned_markdown="标题：测试标准\n\n# 正文\n\n**关键词**\n正文内容。",
            output_dir=str(tmp_path))
        window._load_source_preview(record)
        assert window.source_stack.currentWidget() is window.raw_view
        window._render_preview(record)
        html = window.preview.toHtml()
        assert "测试标准" in html or "正文" in html
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
        app.quit()


def test_legacy_toc_with_only_newlines_renders_one_entry_per_line() -> None:
    from docclean.markdown_preview import markdown_to_html

    markdown = ("## 目次\n\n前言……i\n1 适用范围……1\n"
                "2 规范性引用文件……1\n\n## 前言\n\n正文。")
    html = markdown_to_html(markdown)
    assert "前言……i<br>1 适用范围……1<br>2 规范性引用文件……1" in html
