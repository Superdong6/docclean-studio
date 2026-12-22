"""带行号栏的纯文本编辑器：清洗对照左侧显示 1 起始的行号。"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QPlainTextEdit, QWidget


class _LineNumberArea(QWidget):
    """编辑器左侧行号栏，绘制委托给编辑器，保证与文本行严格对齐。"""

    def __init__(self, editor: "LineNumberedPlainTextEdit") -> None:
        super().__init__(editor)
        self._editor = editor
        self.setObjectName("lineNumberArea")
        self.setCursor(Qt.ArrowCursor)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(self._editor.line_number_area_width(), 0)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._editor.paint_line_numbers(event)


class LineNumberedPlainTextEdit(QPlainTextEdit):
    """只读/可编辑文本编辑器，左侧固定行号栏。

    行号按 QTextDocument 的 block 计数，与质检报告中的行号一致（1 起始）。
    换行、滚动、字体变化后自动重绘。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._line_number_area = _LineNumberArea(self)
        self.blockCountChanged.connect(self._update_line_number_width)
        self.updateRequest.connect(self._update_line_number_area)
        self.cursorPositionChanged.connect(self._update_current_line)
        self._update_line_number_width()
        self._update_current_line()

    # -- 行号栏尺寸 -----------------------------------------------------
    def line_number_area_width(self) -> int:
        digits = max(1, len(str(max(1, self.blockCount()))))
        return 14 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_line_number_width(self, _count: int = 0) -> None:
        width = self.line_number_area_width()
        self.setViewportMargins(width, 0, 0, 0)
        # 行数跨到两位数/三位数时，行号栏本身也要加宽；只改 viewport
        # margin 不会自动触发行号栏 resize。
        cr = self.contentsRect()
        self._line_number_area.setGeometry(
            QRect(cr.left(), cr.top(), width, cr.height()))

    def _update_line_number_area(self, rect: QRect, dy: int) -> None:
        if dy:
            self._line_number_area.scroll(0, dy)
        else:
            self._line_number_area.update(
                0, rect.y(), self._line_number_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_line_number_width()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._line_number_area.setGeometry(
            QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if event.type() == QEvent.FontChange:
            self._update_line_number_width()

    # -- 绘制 -----------------------------------------------------------
    def paint_line_numbers(self, event) -> None:
        painter = QPainter(self._line_number_area)
        try:
            palette = self.palette()
            gutter = palette.color(QPalette.Window)
            if gutter.lightness() > 200:
                gutter = gutter.darker(104)
            painter.fillRect(event.rect(), gutter)
            painter.setPen(palette.color(QPalette.Mid))

            block = self.firstVisibleBlock()
            block_number = block.blockNumber()
            top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
            bottom = top + round(self.blockBoundingRect(block).height())
            width = self._line_number_area.width() - 6
            height = self.fontMetrics().height()

            while block.isValid() and top <= event.rect().bottom():
                if block.isVisible() and bottom >= event.rect().top():
                    current = block_number == self.textCursor().blockNumber()
                    painter.setPen(
                        self.palette().color(QPalette.Text) if current
                        else self.palette().color(QPalette.PlaceholderText))
                    painter.drawText(
                        0, top, width, height, Qt.AlignRight | Qt.AlignVCenter,
                        str(block_number + 1))
                block = block.next()
                if not block.isValid():
                    break
                top = bottom
                bottom = top + round(self.blockBoundingRect(block).height())
                block_number += 1
        finally:
            painter.end()

    def _update_current_line(self) -> None:
        self._line_number_area.update()
