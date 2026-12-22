"""PDF 原始预览：连续多页滚动、缩放及翻页状态回归。"""

from __future__ import annotations

import pytest


def _make_pdf(path, pages: int = 5):
    from pypdf import PdfWriter

    writer = PdfWriter()
    for i in range(pages):
        # 横竖页混排，覆盖按真实页高计算滚动位置的情况。
        if i == 0:
            writer.add_blank_page(width=842, height=595)
        else:
            writer.add_blank_page(width=595, height=842)
    with open(path, "wb") as fh:
        writer.write(fh)


def test_pdf_preview_scrolls_and_zooms_from_the_first_page(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    pytest.importorskip("pypdf")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtPdfWidgets import QPdfView
    from PySide6.QtWidgets import QApplication

    from docclean.ui.pdf_preview import PDF_AVAILABLE, PdfPreviewWidget

    if not PDF_AVAILABLE:
        pytest.skip("当前 PySide6 未包含 QtPdf")
    pdf_path = tmp_path / "scroll-sample.pdf"
    _make_pdf(pdf_path, 5)
    app = QApplication.instance() or QApplication([])
    widget = PdfPreviewWidget()
    try:
        widget.resize(420, 650)
        widget.show()
        app.processEvents()
        assert widget.toolbar.isHidden()
        assert widget.load(pdf_path) is True
        app.processEvents()

        assert widget.view.pageMode() == QPdfView.PageMode.MultiPage
        assert "5 页" in widget.hint.text()
        assert widget.toolbar.isVisible()
        assert widget.page_label.text() == "1 / 5"
        assert widget.zoom_label.text() == "适合宽度"
        assert widget.btn_prev.isEnabled() is False
        assert widget.btn_next.isEnabled() is True

        bar = widget.view.verticalScrollBar()
        assert bar.maximum() > 0  # 初始不是困在第一页：能向下滚动
        bar.setValue(bar.maximum() // 2)
        app.processEvents()
        assert widget.page_label.text() not in ("1 / 5", "— / —")
        bar.setValue(0)
        app.processEvents()
        assert widget.page_label.text() == "1 / 5"

        widget.btn_next.click()
        app.processEvents()
        assert widget.page_label.text() == "2 / 5"
        assert widget.btn_prev.isEnabled() is True

        widget.btn_zoom_in.click()
        app.processEvents()
        assert widget.view.zoomMode() == QPdfView.ZoomMode.Custom
        assert widget.zoom_label.text().endswith("%")
        assert widget.page_label.text() == "2 / 5"  # 缩放后不跳回首页

        widget.btn_next.click()
        app.processEvents()
        assert widget.page_label.text() == "3 / 5"  # Custom 下也能翻页
        assert bar.value() > 0

        bar.setValue(0)
        app.processEvents()
        assert widget.page_label.text() == "1 / 5"

        widget.btn_fit.click()
        app.processEvents()
        assert widget.zoom_label.text() == "适合宽度"
        assert widget.page_label.text() == "1 / 5"

        widget.clear()
        app.processEvents()
        assert widget.toolbar.isHidden()
        assert widget.page_label.text() == "— / —"
    finally:
        widget.close()
        widget.deleteLater()
        app.processEvents()


def test_markdown_preview_forces_white_background_and_dark_text():
    from docclean.ui.markdown_preview import markdown_to_html
    from docclean.ui.theme import APP_STYLESHEET

    html = markdown_to_html("# 标题\n\n正文 $x^2$。")
    assert "background-color: #ffffff" in html
    assert "color: #172033" in html
    assert "color-scheme: light" in html
    assert "QTextBrowser { background: #ffffff; color: #172033;" in APP_STYLESHEET
    assert "primaryButton" in APP_STYLESHEET
