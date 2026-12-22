"""Markdown 语法高亮：标题级别、关键词、图片/链接与公式使用不同颜色。"""

from __future__ import annotations

import re

from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat


class MarkdownHighlighter(QSyntaxHighlighter):
    """只改变显示颜色，不改动文档文本；保存和质检仍使用纯 Markdown。"""

    COLORS = {
        "heading1": "#1d4ed8",
        "heading2": "#0f766e",
        "heading3": "#7c3aed",
        "heading4": "#b45309",
        "heading5": "#475569",
        "keyword": "#9a3412",
        "image": "#0e7490",
        "link": "#0369a1",
        "math": "#a21caf",
        "list": "#b45309",
        "quote": "#64748b",
        "code": "#475569",
        "html": "#64748b",
    }

    def __init__(self, document) -> None:
        super().__init__(document)
        self._heading_formats = {
            1: self._format("heading1", bold=True),
            2: self._format("heading2", bold=True),
            3: self._format("heading3", bold=True),
            4: self._format("heading4", bold=True),
            5: self._format("heading5", bold=True),
            6: self._format("heading5", bold=True),
        }
        self._keyword = self._format("keyword", bold=True)
        self._image = self._format("image", underline=True)
        self._link = self._format("link", underline=True)
        self._math = self._format("math")
        self._list = self._format("list", bold=True)
        self._quote = self._format("quote", italic=True)
        self._code = self._format("code")
        self._code.setFontFamilies(["Consolas", "Cascadia Mono", "Courier New"])
        self._html = self._format("html")
        self._image.setBackground(QColor("#ecfeff"))
        self._bold = QTextCharFormat()
        self._bold.setFontWeight(QFont.Weight.Bold)

    def _format(self, key: str, *, bold: bool = False, italic: bool = False,
                underline: bool = False) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(self.COLORS[key]))
        if bold:
            fmt.setFontWeight(QFont.Weight.Bold)
        if italic:
            fmt.setFontItalic(True)
        if underline:
            fmt.setFontUnderline(True)
        return fmt

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        if not text:
            return
        prev_state = self.previousBlockState()
        is_fence = bool(re.match(r"^\s*(?:```|~~~)", text))
        if prev_state == 1 or is_fence:
            self.setFormat(0, len(text), self._code)
            if is_fence:
                self.setCurrentBlockState(0 if prev_state == 1 else 1)
            else:
                self.setCurrentBlockState(1)
            return
        self.setCurrentBlockState(0)

        heading = re.match(r"^(#{1,6})(?!#)\s+", text)
        if heading:
            fmt = self._heading_formats.get(len(heading.group(1)), self._heading_formats[6])
            self.setFormat(0, len(text), fmt)
            return

        if re.fullmatch(r"\s*\*\*[^*\n]+\*\*\s*", text):
            self.setFormat(0, len(text), self._keyword)
            return

        if text.lstrip().startswith(">"):
            self.setFormat(0, len(text), self._quote)
        item = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", text)
        if item:
            self.setFormat(0, item.end(), self._list)
        # 图片与普通链接分开着色；允许图片路径里包含空格。
        for match in re.finditer(r"!\[[^\]]*\]\([^)\n]+\)", text):
            self.setFormat(match.start(), match.end() - match.start(), self._image)
        for match in re.finditer(r"(?<!!)\[[^\]]+\]\([^)\n]+\)", text):
            self.setFormat(match.start(), match.end() - match.start(), self._link)
        for pattern in (r"\$\$[^$\n]+\$\$", r"\$[^$\n]+\$", r"`[^`\n]+`"):
            for match in re.finditer(pattern, text):
                self.setFormat(match.start(), match.end() - match.start(),
                               self._code if pattern.startswith("`") else self._math)
        for match in re.finditer(r"</?[A-Za-z][^>\n]*>", text):
            self.setFormat(match.start(), match.end() - match.start(), self._html)
        for match in re.finditer(r"\*\*[^*\n]+\*\*", text):
            self.setFormat(match.start(), match.end() - match.start(), self._bold)
