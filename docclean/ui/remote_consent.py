"""逐文件远程发送确认对话框：先展示将发送的片段与用途，再收集授权。"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from ..config.defaults import SECURITY_LEVELS
from ..utils import redact_secrets

PREVIEW_LIMIT = 320


def _read_preview(path: Path) -> str:
    """只读预览，不产生成果；失败时返回说明文字。"""
    suffix = path.suffix.lower()
    try:
        if suffix == ".txt" or suffix == ".md":
            text = path.read_text(encoding="utf-8", errors="replace")
        elif suffix == ".docx":
            import docx  # type: ignore
            document = docx.Document(str(path))
            parts = [p.text for p in document.paragraphs if p.text.strip()]
            text = "\n".join(parts)
        elif suffix == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            parts = []
            for page in reader.pages[:2]:
                parts.append(page.extract_text() or "")
            text = "\n".join(parts)
        else:
            return "该格式需转换后才能预览，本文件不参与在线辅助。"
    except Exception as exc:  # noqa: BLE001
        return f"无法预览：{exc}"
    text = " ".join(text.split())
    if not text:
        return "（未提取到文本，可能是扫描件；不发送空白内容）"
    return redact_secrets(text[:PREVIEW_LIMIT])


class RemoteConsentDialog(QDialog):
    """勾选允许发送的文件；内部及以上默认不勾选并高亮。"""

    def __init__(self, parent, paths: list[str], security: int, *,
                 base_url: str, model: str):
        super().__init__(parent)
        self.setWindowTitle("在线辅助：确认发送范围")
        self.resize(920, 520)
        self._security = security
        self._rows: list[tuple[str, bool, QCheckBox]] = []

        root = QVBoxLayout(self)
        intro = QLabel(
            f"将向 DeepSeek 发送以下文件的文本片段：分类最多 4000 字、元数据最多 6000 字，"
            "关键词按段落分块（每块最多 4500 字；默认不限块，覆盖全文）。"
            f"下方预览仅展示前 {PREVIEW_LIMIT} 字，实际发送以上述范围为限。"
            "用途仅为：文档类别建议、元数据候选、段落关键词建议。"
            "模型只返回 JSON 建议，由本地程序校验并标记为待复核；不会让模型改写正文。\n"
            f"接口：{base_url} · 模型：{model}\n"
            "内部/秘密/机密文件默认禁止发送；如确需发送，必须在此逐文件勾选并再次确认。")
        intro.setWordWrap(True)
        root.addWidget(intro)

        bar = QHBoxLayout()
        self.btn_public = QPushButton("勾选全部公开文件")
        self.btn_none = QPushButton("全部不发送")
        bar.addWidget(self.btn_public)
        bar.addWidget(self.btn_none)
        bar.addStretch(1)
        root.addLayout(bar)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["发送", "文件", "密级", "将发送的片段预览"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 56)
        self.table.setColumnWidth(1, 260)
        self.table.setColumnWidth(2, 90)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        root.addWidget(self.table, 1)

        for raw in paths:
            path = Path(raw)
            sensitive = security > 1
            box = QCheckBox()
            box.setChecked(False)
            preview = _read_preview(path)
            row = self.table.rowCount()
            self.table.insertRow(row)
            holder = QTableWidgetItem()
            self.table.setCellWidget(row, 0, box)
            name_item = QTableWidgetItem(path.name)
            name_item.setToolTip(str(path))
            self.table.setItem(row, 1, name_item)
            level = QTableWidgetItem(f"{security} {SECURITY_LEVELS.get(security, '')}")
            self.table.setItem(row, 2, level)
            preview_item = QTableWidgetItem(preview)
            preview_item.setToolTip(preview)
            self.table.setItem(row, 3, preview_item)
            if sensitive:
                for col in (1, 2, 3):
                    self.table.item(row, col).setBackground(QColor("#fff1f0"))
            self._rows.append((raw, sensitive, box))

        self.table.resizeRowsToContents()

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("确认发送所选文件")
        buttons.button(QDialogButtonBox.Cancel).setText("取消（改用离线）")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.btn_public.clicked.connect(self._select_public)
        self.btn_none.clicked.connect(self._select_none)
        self.selected: set[str] = set()
        self.sensitive_selected: set[str] = set()

    def _select_public(self) -> None:
        for _path, sensitive, box in self._rows:
            box.setChecked(not sensitive)

    def _select_none(self) -> None:
        for _path, _sensitive, box in self._rows:
            box.setChecked(False)

    def _accept(self) -> None:
        chosen = [(p, s) for p, s, b in self._rows if b.isChecked()]
        sensitive = [p for p, s in chosen if s]
        if sensitive:
            from PySide6.QtWidgets import QMessageBox
            names = "\n".join(Path(p).name for p in sensitive)
            if QMessageBox.question(self, "确认发送敏感文件",
                                    f"以下文件被标记为内部或更高密级：\n{names}\n\n"
                                    "确认要将这些片段发送到 DeepSeek？") != QMessageBox.Yes:
                return
        # 流水线按原始文件名（不含路径）比对，避免绝对路径与文件名不一致导致
        # 用户明明勾选却仍被隐私闸门拒绝。
        self.selected = {Path(p).name for p, _s in chosen}
        self.sensitive_selected = {Path(p).name for p in sensitive}
        self.accept()


def ask_remote_consent(parent, paths: list[str], security: int, *,
                       base_url: str, model: str) -> tuple[set[str], set[str]] | None:
    dialog = RemoteConsentDialog(parent, paths, security, base_url=base_url, model=model)
    if dialog.exec() != QDialog.Accepted:
        return None
    return dialog.selected, dialog.sensitive_selected
