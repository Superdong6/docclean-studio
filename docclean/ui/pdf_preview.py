"""原始 PDF 预览：使用 PySide6.QtPdf，不依赖 QWebEngine。"""

from __future__ import annotations

from bisect import bisect_right
import math
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

try:  # QtPdf 在项目依赖的 PySide6 中可用；缺失时退回文字提示。
    from PySide6.QtPdf import QPdfDocument
    from PySide6.QtPdfWidgets import QPdfView

    PDF_AVAILABLE = True
except Exception:  # pragma: no cover - 仅在异常打包环境触发
    QPdfDocument = None  # type: ignore[assignment]
    QPdfView = None  # type: ignore[assignment]
    PDF_AVAILABLE = False


class PdfPreviewWidget(QWidget):
    """连续多页显示原始 PDF；支持滚动条、滚轮、翻页和缩放。"""

    MIN_ZOOM = 0.25
    MAX_ZOOM = 4.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self.hint = QLabel("原始 PDF 预览")
        self.hint.setWordWrap(True)
        self.hint.setObjectName("pdfHint")
        layout.addWidget(self.hint)

        self.toolbar = QWidget(self)
        self.toolbar.setObjectName("pdfToolbar")
        bar = QHBoxLayout(self.toolbar)
        bar.setContentsMargins(4, 0, 4, 0)
        bar.setSpacing(4)
        self.btn_prev = QPushButton("上一页")
        self.btn_next = QPushButton("下一页")
        self.page_label = QLabel("— / —")
        self.page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_label.setMinimumWidth(64)
        self.btn_zoom_out = QPushButton("−")
        self.btn_zoom_out.setToolTip("缩小 PDF 预览")
        self.btn_zoom_out.setFixedWidth(30)
        self.zoom_label = QLabel("—")
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_label.setMinimumWidth(64)
        self.btn_zoom_in = QPushButton("+")
        self.btn_zoom_in.setToolTip("放大 PDF 预览")
        self.btn_zoom_in.setFixedWidth(30)
        self.btn_fit = QPushButton("适合宽度")
        for button in (self.btn_prev, self.btn_next, self.btn_zoom_out, self.btn_zoom_in, self.btn_fit):
            button.setObjectName("pdfToolButton")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
        bar.addWidget(self.btn_prev)
        bar.addWidget(self.page_label)
        bar.addWidget(self.btn_next)
        bar.addStretch(1)
        bar.addWidget(self.btn_zoom_out)
        bar.addWidget(self.zoom_label)
        bar.addWidget(self.btn_zoom_in)
        bar.addWidget(self.btn_fit)
        layout.addWidget(self.toolbar)
        self.toolbar.setVisible(False)

        self.view = None
        self.doc = None
        if PDF_AVAILABLE:
            self.doc = QPdfDocument(self)
            self.view = QPdfView(self)
            self.view.setObjectName("pdfPreview")
            # 连续多页：第一页之外还能用滚动条/滚轮上下阅读，不会困在单页。
            self.view.setPageMode(QPdfView.PageMode.MultiPage)
            self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
            self.view.setPageSpacing(10)
            self.view.setDocument(self.doc)
            self.view.setMinimumWidth(240)
            self.view.setStyleSheet(
                "QPdfView { background: #eef2f6; border: 1px solid #dfe5ed; border-radius: 6px; }"
            )
            layout.addWidget(self.view, 1)
            self.btn_prev.clicked.connect(lambda: self._navigate(-1))
            self.btn_next.clicked.connect(lambda: self._navigate(1))
            self.btn_zoom_out.clicked.connect(lambda: self._zoom_by(1 / 1.25))
            self.btn_zoom_in.clicked.connect(lambda: self._zoom_by(1.25))
            self.btn_fit.clicked.connect(self.fit_width)
            self.view.pageNavigator().currentPageChanged.connect(self._sync_page_label)
            self.view.zoomFactorChanged.connect(self._sync_zoom_label)
            # QtPdf 固定在 Custom 缩放时不会刷新 pageNavigator.currentPage()，
            # 所以页标还需要跟随滚动条（尤其是用户拖滚动条时）。
            self.view.verticalScrollBar().valueChanged.connect(self._sync_page_label)
        else:  # pragma: no cover
            fallback = QLabel("当前 PySide6 未包含 QtPdf，无法预览原始 PDF。")
            fallback.setWordWrap(True)
            layout.addWidget(fallback, 1)
        self._set_controls_enabled(False)

    def _set_controls_enabled(self, enabled: bool) -> None:
        for button in (
            self.btn_prev, self.btn_next, self.btn_zoom_out,
            self.btn_zoom_in, self.btn_fit,
        ):
            button.setEnabled(enabled)
        self.toolbar.setVisible(enabled)

    def _page_count(self) -> int:
        if self.view is None or self.doc is None:
            return 0
        try:
            return max(0, int(self.doc.pageCount()))
        except Exception:
            return 0

    def _page_tops(self) -> list[float]:
        """自定义缩放时估算每页顶部在垂直滚动条坐标系中的位置。

        QPdfView 使用 96 DPI 渲染 PDF 点尺寸，并在页面上下各留 6px 边距。
        行高来自真实的 pagePointSize，因此横竖页混排时不会按平均值跳页。
        """
        count = self._page_count()
        if self.view is None or self.doc is None or count <= 1:
            return [0.0] * max(count, 1)
        dpi = float(self.view.logicalDpiY() or 96)
        scale = float(self.view.zoomFactor() or 1.0) * dpi / 72.0
        spacing = float(self.view.pageSpacing())
        tops = [6.0]
        y = 6.0
        for index in range(count - 1):
            y += float(self.doc.pagePointSize(index).height()) * scale + spacing
            tops.append(y)
        return tops

    def _custom_page_from_scroll(self) -> int:
        count = self._page_count()
        if self.view is None or count <= 1:
            return 0
        value = float(self.view.verticalScrollBar().value())
        index = bisect_right(self._page_tops(), value) - 1
        return max(0, min(count - 1, index))

    def _current_page(self) -> int:
        count = self._page_count()
        if self.view is None or count <= 0:
            return 0
        if self.view.zoomMode() == QPdfView.ZoomMode.Custom:
            return self._custom_page_from_scroll()
        return max(0, min(count - 1, int(self.view.pageNavigator().currentPage())))

    def _fit_zoom_factor(self, page: int) -> float:
        """FitToWidth 下 zoomFactor() 始终返回 1.0，需要估算实际适合宽度比例。"""
        if self.view is None or self.doc is None:
            return 1.0
        try:
            width_pt = float(self.doc.pagePointSize(max(0, page)).width())
            dpi = float(self.view.logicalDpiY() or 96)
            usable = max(120.0, float(self.view.viewport().width()) - 12.0)
            return max(self.MIN_ZOOM, min(self.MAX_ZOOM, usable / (width_pt * dpi / 72.0)))
        except Exception:
            return 1.0

    def _sync_page_label(self, *_args) -> None:
        if self.view is None or self.doc is None:
            return
        count = self._page_count()
        if count <= 0:
            self.page_label.setText("— / —")
            return
        current = self._current_page()
        self.page_label.setText(f"{current + 1} / {count}")
        self.btn_prev.setEnabled(current > 0)
        self.btn_next.setEnabled(current < count - 1)

    def _sync_zoom_label(self, *_args) -> None:
        if self.view is None:
            return
        if self.view.zoomMode() == QPdfView.ZoomMode.FitToWidth:
            self.zoom_label.setText("适合宽度")
            self.zoom_label.setToolTip("缩放到预览列宽；使用“+”或“−”切换为固定比例")
        else:
            self.zoom_label.setText(f"{round(self.view.zoomFactor() * 100)}%")
            self.zoom_label.setToolTip("固定缩放比例（25%–400%）")

    def _navigate(self, delta: int) -> None:
        if self.view is None or self.doc is None:
            return
        count = self._page_count()
        if count <= 0:
            return
        nav = self.view.pageNavigator()
        target = max(0, min(count - 1, self._current_page() + delta))
        if self.view.zoomMode() == QPdfView.ZoomMode.Custom:
            self.view.verticalScrollBar().setValue(math.ceil(self._page_tops()[target]))
        else:
            nav.jump(target, QPointF(0, 0))
        self._sync_page_label()

    def _zoom_by(self, factor: float) -> None:
        if self.view is None:
            return
        anchor = self._current_page()
        if self.view.zoomMode() == QPdfView.ZoomMode.FitToWidth:
            current = self._fit_zoom_factor(anchor)
        else:
            current = float(self.view.zoomFactor()) or 1.0
        value = max(self.MIN_ZOOM, min(self.MAX_ZOOM, current * factor))
        self.view.setZoomMode(QPdfView.ZoomMode.Custom)
        self.view.setZoomFactor(value)
        # Custom 缩放下 currentPage 不再更新；用刚刚的页序号和真实页高回到原页。
        self.view.verticalScrollBar().setValue(math.ceil(self._page_tops()[anchor]))
        self._sync_page_label()
        self._sync_zoom_label()

    def fit_width(self) -> None:
        if self.view is None:
            return
        anchor = self._current_page()
        self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
        self.view.pageNavigator().jump(anchor, QPointF(0, 0))
        self._sync_page_label()
        self._sync_zoom_label()

    def load(self, path: str | Path) -> bool:
        if not PDF_AVAILABLE or self.doc is None or self.view is None:
            return False
        pdf_path = Path(path)
        if not pdf_path.is_file():
            return False
        try:
            self.doc.close()
            error = self.doc.load(str(pdf_path))
            if error != QPdfDocument.Error.None_:
                self.hint.setText("PDF 原始文件无法打开，已改为显示转换原文。")
                self._set_controls_enabled(False)
                return False
            count = self.doc.pageCount()
            if count <= 0:
                self.hint.setText("PDF 原始文件没有可显示页面，已改为显示转换原文。")
                self._set_controls_enabled(False)
                return False
            self.view.setDocument(self.doc)
            self.view.setZoomMode(QPdfView.ZoomMode.FitToWidth)
            self.view.pageNavigator().jump(0, QPointF(0, 0))
            self._set_controls_enabled(True)
            self._sync_page_label()
            self._sync_zoom_label()
            self.hint.setText(f"原始 PDF：{pdf_path.name}（{count} 页，可滚动）")
            return True
        except Exception:
            self._set_controls_enabled(False)
            return False

    def clear(self) -> None:
        if self.doc is not None:
            try:
                self.doc.close()
            except Exception:
                pass
        if self.view is not None:
            try:
                self.view.setDocument(None)
            except Exception:
                pass
        self._set_controls_enabled(False)
        self.page_label.setText("— / —")
        self.zoom_label.setText("—")
        self.hint.setText("原始 PDF 预览")
