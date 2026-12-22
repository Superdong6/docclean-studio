"""全局浅色主题：白底黑字、简化边框与统一控件样式。"""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


APP_STYLESHEET = """
QMainWindow, QDialog, QMessageBox { background-color: #f4f6f9; }
QLabel { color: #1e293b; }
QLabel#appTitle { font-size: 18pt; font-weight: 700; color: #0f172a; }
QLabel#appSubtitle { color: #64748b; font-size: 9pt; }
QLabel#usageBadge {
    background: #eaf2ff; color: #1e40af; border: 1px solid #c7dafc;
    border-radius: 10px; padding: 5px 10px; font-size: 9pt;
}
QLabel#hintLabel, QLabel#pdfHint { color: #64748b; }
QFrame#appHeader, QFrame#controlBar {
    background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px;
}
QPushButton {
    background: #ffffff; color: #1e293b; border: 1px solid #cbd5e1;
    border-radius: 6px; padding: 6px 12px;
}
QPushButton:hover { background: #f1f5f9; border-color: #94a3b8; }
QPushButton:pressed { background: #e2e8f0; }
QPushButton:disabled { color: #94a3b8; background: #f8fafc; border-color: #e2e8f0; }
QPushButton#primaryButton {
    background: #2563eb; color: #ffffff; border: 1px solid #2563eb;
    font-weight: 600; padding: 7px 18px;
}
QPushButton#primaryButton:hover { background: #1d4ed8; border-color: #1d4ed8; }
QPushButton#primaryButton:pressed { background: #1e40af; }
QPushButton#primaryButton:disabled { background: #a9c7fb; border-color: #a9c7fb; color: #ffffff; }
QPushButton#pdfToolButton { padding: 3px 8px; font-size: 8.5pt; }
QPushButton#miniButton { padding: 3px 8px; font-size: 8.5pt; }
QPushButton#editMdButton {
    background: #eff6ff; color: #1d4ed8; border: 1px solid #93c5fd;
    font-weight: 600; padding: 5px 14px;
}
QPushButton#editMdButton:hover { background: #dbeafe; border-color: #60a5fa; }
QPushButton#saveMdButton {
    background: #0f766e; color: #ffffff; border: 1px solid #0f766e;
    font-weight: 600; padding: 5px 14px;
}
QPushButton#saveMdButton:hover { background: #115e59; border-color: #115e59; }
QPushButton#saveMdButton:disabled { background: #e2e8f0; color: #94a3b8; border-color: #e2e8f0; }
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: #ffffff; color: #172033; border: 1px solid #cbd5e1;
    border-radius: 6px; padding: 4px 7px; min-height: 22px;
    selection-background-color: #dbeafe; selection-color: #0f172a;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid #2563eb;
}
QComboBox QAbstractItemView, QListWidget {
    background: #ffffff; color: #172033; border: 1px solid #cbd5e1;
    selection-background-color: #e0ecff; selection-color: #0f172a; outline: 0;
}
QCheckBox { color: #334155; spacing: 6px; }
QGroupBox {
    background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px;
    margin-top: 13px; padding: 13px 10px 10px 10px; font-weight: 600; color: #0f172a;
}
QGroupBox::title {
    subcontrol-origin: margin; subcontrol-position: top left; left: 10px; top: 3px;
    padding: 0 4px; background: #ffffff;
}
QTabWidget::pane {
    border: 1px solid #e2e8f0; border-radius: 8px; background: #ffffff; top: -1px;
}
QTabBar::tab {
    background: transparent; color: #64748b; padding: 8px 14px;
    border: 0; border-bottom: 2px solid transparent; margin-right: 2px;
}
QTabBar::tab:hover { color: #0f172a; background: #eef2f8; border-radius: 5px; }
QTabBar::tab:selected { color: #1d4ed8; border-bottom: 2px solid #2563eb; font-weight: 600; }
QTableWidget {
    background: #ffffff; alternate-background-color: #f8fafc; color: #172033;
    gridline-color: #e2e8f0; border: 1px solid #dfe5ed; border-radius: 6px;
    selection-background-color: #e0ecff; selection-color: #0f172a;
}
QHeaderView::section {
    background: #f1f5f9; color: #334155; padding: 6px 8px; border: 0;
    border-right: 1px solid #e2e8f0; border-bottom: 1px solid #dfe5ed; font-weight: 600;
}
QTableCornerButton::section { background: #f1f5f9; border: 0; }
QPlainTextEdit, QTextEdit {
    background: #ffffff; color: #172033; border: 1px solid #dfe5ed;
    border-radius: 7px; selection-background-color: #cfe4ff; selection-color: #0f172a;
}
QTextBrowser { background: #ffffff; color: #172033; padding: 0px; }
QScrollArea { border: none; background: transparent; }
QScrollArea > QWidget > QWidget { background: transparent; }
QSplitter::handle { background: transparent; }
QSplitter::handle:hover { background: #dbeafe; border-radius: 2px; }
QProgressBar {
    border: 0; border-radius: 5px; background: #e2e8f0; color: #334155;
    text-align: center; min-height: 12px; max-height: 14px; font-size: 8pt;
}
QProgressBar::chunk { background: #2563eb; border-radius: 5px; }
QStatusBar { background: #ffffff; border-top: 1px solid #e2e8f0; color: #475569; }
QToolTip { background: #0f172a; color: #ffffff; border: 0; padding: 4px; }
QScrollBar:vertical { background: transparent; width: 11px; margin: 2px; }
QScrollBar::handle:vertical { background: #cbd5e1; min-height: 30px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QScrollBar:horizontal { background: transparent; height: 11px; margin: 2px; }
QScrollBar::handle:horizontal { background: #cbd5e1; min-width: 30px; border-radius: 4px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }
QScrollBar::handle:hover { background: #94a3b8; }
QMenu { background: #ffffff; color: #172033; border: 1px solid #cbd5e1; padding: 4px; }
QMenu::item:selected { background: #e0ecff; color: #0f172a; }
"""


def light_palette() -> QPalette:
    """显式设置浅色调色板，不依赖 Windows 的深色/高对比设置。"""
    p = QPalette()
    colors = {
        QPalette.ColorRole.Window: "#f4f6f9",
        QPalette.ColorRole.WindowText: "#172033",
        QPalette.ColorRole.Base: "#ffffff",
        QPalette.ColorRole.AlternateBase: "#f8fafc",
        QPalette.ColorRole.Text: "#172033",
        QPalette.ColorRole.Button: "#ffffff",
        QPalette.ColorRole.ButtonText: "#1e293b",
        QPalette.ColorRole.BrightText: "#b91c1c",
        QPalette.ColorRole.ToolTipBase: "#0f172a",
        QPalette.ColorRole.ToolTipText: "#ffffff",
        QPalette.ColorRole.Highlight: "#2563eb",
        QPalette.ColorRole.HighlightedText: "#ffffff",
        QPalette.ColorRole.Link: "#0969da",
        QPalette.ColorRole.PlaceholderText: "#7a8799",
        QPalette.ColorRole.Mid: "#cbd5e1",
        QPalette.ColorRole.Midlight: "#e2e8f0",
        QPalette.ColorRole.Dark: "#94a3b8",
        QPalette.ColorRole.Light: "#ffffff",
        QPalette.ColorRole.Shadow: "#cbd5e1",
    }
    for role, color in colors.items():
        p.setColor(role, QColor(color))
    # 禁用态用更浅的灰色，但仍保证在白色背景上可辨认。
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor("#94a3b8"))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor("#94a3b8"))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor("#94a3b8"))
    return p


def apply_light_theme(app: QApplication | None = None) -> None:
    """把当前 QApplication 切换到统一的浅色主题（可在 MainWindow 构造时重复调用）。"""
    app = app or QApplication.instance()
    if app is None:  # pragma: no cover - 仅在无 GUI 的调用路径触发
        return
    try:
        if app.style().objectName().lower() != "fusion":
            app.setStyle("Fusion")
    except Exception:
        pass
    app.setPalette(light_palette())
    if app.styleSheet() != APP_STYLESHEET:
        app.setStyleSheet(APP_STYLESHEET)
