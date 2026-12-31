"""主窗口：批量导入、进度、日志、对照、元数据/关键词编辑、质检与设置。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from bisect import bisect_right
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QSize, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog,
    QDoubleSpinBox, QFormLayout, QFrame, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
    QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter, QStackedWidget,
    QTabWidget, QTableWidget, QTableWidgetItem, QTextBrowser, QTextEdit, QVBoxLayout, QWidget,
)

from ..ai.client import CredentialStore, DeepSeekClient
from ..ai.providers import (
    LLM_PROVIDERS, build_llm_client, llm_provider, missing_config_message, provider_name,
)
from ..ai.qwen import QwenClient, QwenCredentialStore
from ..ai.usage import (
    SHANGHAI, UsageLedger, budget_status, format_balance, summarize, PRICE_AS_OF,
)
from ..batch import BatchOptions
from ..config.defaults import APP_NAME, APP_VERSION, CATEGORIES, CATEGORY_BY_KEY, SECURITY_LEVELS
from ..config.settings import (
    Settings, SettingsStore, config_dir_warning, default_config_dir,
)
from ..conversion.mineru import MinerUAdapter
from ..conversion.mineru_cloud import MinerUCloudAdapter, MinerUCredentialStore
from ..conversion.mineru_local import LocalMinerUAdapter
from ..models import DocumentRecord, LEVEL_FAIL, LEVEL_REVIEW
from ..process_store import default_process_dir
from ..rework import (
    confirm_findings, keyword_lines, reapply_metadata, revalidate_record,
    replace_keyword_lines,
)
from ..analysis.sensitivity_guard import source_sensitivity_hints
from .remote_consent import ask_sensitive_remote_approval
from ..utils import redact_secrets, safe_filename
from ..user_paths import normalize_output_path, prepare_output_dir
from .line_numbers import LineNumberedPlainTextEdit
from .markdown_highlighter import MarkdownHighlighter
from .markdown_preview import markdown_to_html
from .pdf_preview import PdfPreviewWidget
from .theme import apply_light_theme
from .worker import BatchWorker, TaskThread

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff")


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except Exception:
        return ""


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(1440, 880)
        self.setAcceptDrops(True)
        self.store = SettingsStore()
        self.settings: Settings = self.store.load()
        apply_light_theme(QApplication.instance())
        self.pending_inputs: list[str] = []
        self.records: dict[int, DocumentRecord] = {}
        self.worker: BatchWorker | None = None
        self._batch_busy = False
        self._tasks: list[TaskThread] = []
        self._current_record: DocumentRecord | None = None
        self._editing_markdown = False
        self._dirty_markdown = False
        self._md_anchor_lines: list[int] = []
        self._last_open_error = ""
        self.usage_ledger = UsageLedger()
        self._build_ui()
        self._load_settings_into_ui()
        warning = config_dir_warning()
        if warning:
            self.statusBar().showMessage(warning, 20000)
        QTimer.singleShot(400, self._detect_mineru_async)

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("appRoot")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 8)
        root.setSpacing(10)

        header_card = QFrame()
        header_card.setObjectName("appHeader")
        header = QHBoxLayout(header_card)
        header.setContentsMargins(14, 10, 14, 10)
        header.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        title = QLabel(APP_NAME)
        title.setObjectName("appTitle")
        title_col.addWidget(title)
        subtitle = QLabel("DOC / DOCX / PDF / ZIP  ·  本地批量清洗、质检与打包")
        subtitle.setObjectName("appSubtitle")
        title_col.addWidget(subtitle)
        header.addLayout(title_col)
        header.addStretch(1)
        self.usage_badge = QLabel("DeepSeek 今日 ¥0.0000 · 未设预算")
        self.usage_badge.setObjectName("usageBadge")
        self.usage_badge.setToolTip(
            "本地估算：DeepSeek 调用成功后的 tokens 按官方公开价目估算；"
            "不代表实际账单。点击“设置 → DeepSeek 用量与预算”查看明细与自设平价预算。")
        header.addWidget(self.usage_badge)
        self.btn_import = QPushButton("导入文件…")
        self.btn_import_zip = QPushButton("导入 ZIP…")
        self.btn_clear = QPushButton("清空队列")
        self.btn_start = QPushButton("开始处理")
        self.btn_start.setObjectName("primaryButton")
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setEnabled(False)
        for btn in (self.btn_import, self.btn_import_zip, self.btn_clear,
                    self.btn_start, self.btn_cancel):
            header.addWidget(btn)
        root.addWidget(header_card)

        control_bar = QFrame()
        control_bar.setObjectName("controlBar")
        control_layout = QVBoxLayout(control_bar)
        control_layout.setContentsMargins(12, 8, 12, 8)
        control_layout.setSpacing(6)
        run_row = QHBoxLayout()
        run_row.setSpacing(6)
        self.cat_combo = QComboBox()
        self.cat_combo.addItem("自动识别类别", "")
        for cat in CATEGORIES:
            self.cat_combo.addItem(f"{cat.name}（{cat.code}）", cat.key)
        self.sec_combo = QComboBox()
        for value, label in sorted(SECURITY_LEVELS.items()):
            self.sec_combo.addItem(f"{value} {label}", value)
        self.out_edit = QLineEdit()
        self.out_edit.setPlaceholderText("输出目录")
        self.out_edit.setMinimumWidth(220)
        self.btn_out = QPushButton("选择输出目录…")
        self.kb_check = QCheckBox("按知识库树整理")
        self.agent_check = QCheckBox("智能体模式（缓存+复核队列+指标）")
        self.agent_check.setChecked(True)
        self.agent_check.setToolTip(
            "转换结果按内容哈希缓存，改清洗规则无需重跑 MinerU；\n"
            "批次结束后在过程资料区生成“待复核”队列与“批次指标.json”，记录耗时、缓存命中和模型发送量。\n"
            "过程资料（元数据 JSON、清洗记录、质检报告、转换日志）默认保存在用户配置目录的 process 下，"
            "不会随清洗 MD、原始文件和 images 一起放入成果文件夹。\n"
            "单篇失败不影响后续文件。")
        self.force_check = QCheckBox("离线时 Word 改走本机 MinerU")
        self.force_check.setToolTip(
            "仅在完全离线、未启用云端时生效：Word 改用本机 mineru / mineru-kit 命令行；\n"
            "未安装时回退内置解析器。公开在线时 Word 与 PDF 共用 MinerU 云端路线，本开关不改变云端路由。")
        self.cloud_check = QCheckBox("公开 Word/PDF 用 MinerU 解析")
        self.cloud_check.setChecked(True)
        self.cloud_check.setToolTip(
            "默认开启：公开（密级 1）的 Word 与 PDF（含旧版 DOC）共用 MinerU 解析路线。"
            "选官方云时自动上传，选本地 HTTP 时发到设置的内网/本机地址，不再逐文件确认；内部/秘密/机密不会上传 MinerU。\n"
            "Word 与 PDF 不区分：云端失败不会回退本机 MinerU 或内置 DOCX 解析器，"
            "而是报错并保留转换日志，可重试。TXT/MD 不上云。\n"
            "注意：DeepSeek 文本是否发送由“完全离线”决定，与本开关无关。\n"
            "勾选“完全离线”可关闭全部云端上传。")
        self.offline_check = QCheckBox("完全离线")
        self.offline_check.setToolTip(
            "唯一在线总开关：勾选后不发送任何文档内容到 DeepSeek，也不上传 MinerU 云端；\n"
            "取消勾选后自动使用 DeepSeek 生成关键词，公开 Word/PDF 均自动上传 MinerU；\n"
            "TXT/MD 仍由本地解析器处理，均不再逐文件弹窗确认。")
        for label, widget in (("类别", self.cat_combo), ("密级", self.sec_combo),
                              ("输出目录", self.out_edit)):
            run_row.addWidget(QLabel(label))
            run_row.addWidget(widget, 1 if widget is self.out_edit else 0)
        run_row.addWidget(self.btn_out)
        control_layout.addLayout(run_row)
        options_row = QHBoxLayout()
        options_row.setSpacing(14)
        for box in (self.kb_check, self.agent_check, self.force_check,
                    self.cloud_check, self.offline_check):
            options_row.addWidget(box)
        options_row.addStretch(1)
        control_layout.addLayout(options_row)
        root.addWidget(control_bar)

        splitter = QSplitter(Qt.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        queue_box = QGroupBox("批次队列")
        queue_layout = QVBoxLayout(queue_box)
        queue_tools = QHBoxLayout()
        queue_tools.setSpacing(6)
        self.queue_summary_label = QLabel("共 0 项 · 已勾选 0")
        self.queue_summary_label.setObjectName("hintLabel")
        queue_tools.addWidget(self.queue_summary_label, 1)
        self.btn_check_all = QPushButton("全选")
        self.btn_check_all.setObjectName("miniButton")
        self.btn_check_all.setToolTip("勾选/取消勾选全部队列文件")
        self.btn_remove_checked = QPushButton("删除勾选")
        self.btn_remove_checked.setObjectName("miniButton")
        self.btn_remove_checked.setToolTip("从队列移除已勾选的文件；未勾选时移除当前选中的行。不删除磁盘上的原始文件。")
        queue_tools.addWidget(self.btn_check_all)
        queue_tools.addWidget(self.btn_remove_checked)
        queue_layout.addLayout(queue_tools)
        self.queue = QTableWidget(0, 5)
        self.queue.setHorizontalHeaderLabels(["选", "文件", "类别", "密级", "状态"])
        header = self.queue.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        header.setSectionResizeMode(2, QHeaderView.Interactive)
        header.setSectionResizeMode(3, QHeaderView.Interactive)
        header.setStretchLastSection(True)
        self.queue.setColumnWidth(0, 36)
        self.queue.setColumnWidth(1, 300)
        self.queue.setColumnWidth(2, 88)
        self.queue.setColumnWidth(3, 48)
        self.queue.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.queue.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.queue.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.queue.setToolTip("勾选后可批量移除；拖动“文件”列右边界可调宽；单击查看对照，双击打开成果目录")
        queue_layout.addWidget(self.queue)
        left_layout.addWidget(queue_box)
        splitter.addWidget(left)

        self.tabs = QTabWidget()
        splitter.addWidget(self.tabs)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 5)
        root.addWidget(splitter, 1)

        self._build_log_tab()
        self._build_compare_tab()
        self._build_preview_tab()
        self._build_metadata_tab()
        self._build_keyword_tab()
        self._build_finding_tab()
        self._build_settings_tab()

        bottom = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.current_label = QLabel("就绪")
        bottom.addWidget(self.current_label, 1)
        bottom.addWidget(self.progress, 2)
        root.addLayout(bottom)
        self.statusBar().showMessage("就绪：可拖入 DOC/DOCX/PDF/TXT/ZIP")

        self.btn_import.clicked.connect(self._pick_files)
        self.btn_import_zip.clicked.connect(self._pick_zip)
        self.btn_clear.clicked.connect(self._clear_queue)
        self.btn_start.clicked.connect(self._start_batch)
        self.btn_cancel.clicked.connect(self._cancel_batch)
        self.btn_out.clicked.connect(self._pick_output)
        self.queue.itemSelectionChanged.connect(self._on_queue_selected)
        self.queue.itemChanged.connect(self._on_queue_item_changed)
        self.queue.doubleClicked.connect(self._open_output_dir)
        self.btn_check_all.clicked.connect(self._toggle_all_checked)
        self.btn_remove_checked.clicked.connect(self._remove_checked_rows)
        self._update_queue_controls()

    def _tab(self, widget: QWidget, title: str) -> None:
        self.tabs.addTab(widget, title)

    def _build_log_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(QFont("Consolas", 10))
        layout.addWidget(self.log_view)
        self._tab(w, "处理日志")

    def _build_compare_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        bar = QHBoxLayout()
        self.compare_hint = QLabel("三列：原始 PDF / 清洗后 Markdown / 渲染预览")
        self.compare_hint.setWordWrap(True)
        bar.addWidget(self.compare_hint, 1)
        btn_open = QPushButton("打开成果目录")
        btn_open.clicked.connect(self._open_output_dir)
        bar.addWidget(btn_open)
        layout.addLayout(bar)

        panes = QSplitter(Qt.Horizontal)
        panes.setChildrenCollapsible(False)

        left = QWidget()
        left_box = QVBoxLayout(left)
        left_box.setContentsMargins(0, 0, 4, 0)
        self.source_label = QLabel("原始文件")
        self.source_label.setWordWrap(True)
        left_box.addWidget(self.source_label)
        self.source_stack = QStackedWidget()
        self.pdf_preview = PdfPreviewWidget()
        self.raw_view = LineNumberedPlainTextEdit()
        self.raw_view.setReadOnly(True)
        self.raw_view.setToolTip("原始 PDF 不可用或非 PDF 时，显示转换后的原文；左侧为行号")
        self.source_stack.addWidget(self.pdf_preview)
        self.source_stack.addWidget(self.raw_view)
        left_box.addWidget(self.source_stack, 1)
        panes.addWidget(left)

        middle = QWidget()
        middle_box = QVBoxLayout(middle)
        middle_box.setContentsMargins(4, 0, 4, 0)
        cleaned_head = QHBoxLayout()
        cleaned_head.setSpacing(6)
        cleaned_head.addWidget(QLabel("清洗后 Markdown（可定位行号）"))
        cleaned_head.addStretch(1)
        self.btn_edit_md = QPushButton("编辑 Markdown")
        self.btn_edit_md.setObjectName("editMdButton")
        self.btn_edit_md.setToolTip("在本列直接编辑；右侧渲染预览实时刷新。点击左侧行号可定位预览。")
        self.btn_save_md = QPushButton("保存修改")
        self.btn_save_md.setObjectName("saveMdButton")
        self.btn_save_md.setEnabled(False)
        self.btn_save_md.setToolTip("保存到成果目录中的清洗 MD，重新质检并刷新质检报告")
        cleaned_head.addWidget(self.btn_edit_md)
        cleaned_head.addWidget(self.btn_save_md)
        middle_box.addLayout(cleaned_head)
        self.cleaned_view = LineNumberedPlainTextEdit()
        self.cleaned_view.setReadOnly(True)
        self.cleaned_view.setToolTip("左侧为行号，可与质检报告对照；点击行会滚动右侧渲染预览到对应内容")
        middle_box.addWidget(self.cleaned_view, 1)
        self._md_highlighter = MarkdownHighlighter(self.cleaned_view.document())
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self._refresh_live_preview)
        self.cleaned_view.cursorPositionChanged.connect(self._on_cleaned_cursor_moved)
        self.cleaned_view.textChanged.connect(self._on_cleaned_text_changed)
        self.btn_edit_md.clicked.connect(self._toggle_markdown_edit)
        self.btn_save_md.clicked.connect(self._save_markdown_edit)
        panes.addWidget(middle)

        right = QWidget()
        right_box = QVBoxLayout(right)
        right_box.setContentsMargins(4, 0, 0, 0)
        right_box.addWidget(QLabel("渲染预览（点击左侧行定位；表格 / 图片 / 公式为本地显示）"))
        self.preview = QTextBrowser()
        self.preview.setOpenExternalLinks(True)
        self.preview.setOpenLinks(False)
        self.preview.setToolTip("白底渲染预览；点击左侧 Markdown 行可定位到对应位置。最终以清洗后 Markdown 为准")
        right_box.addWidget(self.preview, 1)
        panes.addWidget(right)

        panes.setStretchFactor(0, 3)
        panes.setStretchFactor(1, 4)
        panes.setStretchFactor(2, 4)
        panes.setSizes([360, 430, 470])
        layout.addWidget(panes, 1)
        self._tab(w, "清洗对照")

    def _build_preview_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        info = QLabel("正文图片已内嵌在“清洗对照”的渲染预览中；这里可双击打开 images 目录里的原图。")
        info.setWordWrap(True)
        layout.addWidget(info)
        self.image_list = QListWidget()
        self.image_list.setViewMode(QListWidget.IconMode)
        self.image_list.setIconSize(QSize(140, 140))
        self.image_list.setResizeMode(QListWidget.Adjust)
        self.image_list.itemDoubleClicked.connect(self._open_image_item)
        layout.addWidget(self.image_list, 1)
        self._tab(w, "图片资源")

    def _build_metadata_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        info = QLabel("元数据字段顺序由类别模板决定；修改值后保存会重新质检并刷新成果目录中的报告。")
        info.setWordWrap(True)
        layout.addWidget(info)
        self.meta_table = QTableWidget(0, 5)
        self.meta_table.setHorizontalHeaderLabels(["字段", "值", "原文证据", "置信度", "来源"])
        self.meta_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.meta_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        layout.addWidget(self.meta_table, 1)
        bar = QHBoxLayout()
        self.btn_save_meta = QPushButton("保存元数据并重新质检")
        self.btn_save_meta.clicked.connect(self._save_metadata)
        self.btn_reset_meta = QPushButton("还原为当前值")
        self.btn_reset_meta.clicked.connect(lambda: self._load_record(self._current_record))
        bar.addWidget(self.btn_save_meta)
        bar.addWidget(self.btn_reset_meta)
        bar.addStretch(1)
        layout.addLayout(bar)
        self._tab(w, "元数据")

    def _build_keyword_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.addWidget(QLabel("关键词行按 Markdown 中出现顺序列出；清空某行会删除该关键词。"))
        self.kw_table = QTableWidget(0, 3)
        self.kw_table.setHorizontalHeaderLabels(["序号", "关键词", "来源"])
        self.kw_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        layout.addWidget(self.kw_table, 1)
        bar = QHBoxLayout()
        self.btn_save_kw = QPushButton("保存关键词并重新质检")
        self.btn_save_kw.clicked.connect(self._save_keywords)
        bar.addWidget(self.btn_save_kw)
        bar.addStretch(1)
        layout.addLayout(bar)
        self._tab(w, "关键词")

    def _build_finding_tab(self) -> None:
        w = QWidget()
        layout = QVBoxLayout(w)
        bar = QHBoxLayout()
        self.result_label = QLabel("尚未质检")
        bar.addWidget(self.result_label)
        bar.addStretch(1)
        self.btn_confirm = QPushButton("人工确认选中项")
        self.btn_confirm.clicked.connect(self._confirm_findings)
        self.btn_recheck = QPushButton("重新质检")
        self.btn_recheck.clicked.connect(self._recheck)
        self.btn_report = QPushButton("打开质检报告")
        self.btn_report.clicked.connect(self._open_report)
        self.btn_materials = QPushButton("打开过程资料")
        self.btn_materials.setToolTip(
            "打开本次处理的质检报告、清洗记录、metadata.json 与转换日志所在的过程资料目录。\n"
            "这些文件用于审核和排障，不放入待提交的成果文件夹。")
        self.btn_materials.clicked.connect(self._open_process_materials)
        for b in (self.btn_confirm, self.btn_recheck, self.btn_report, self.btn_materials):
            bar.addWidget(b)
        layout.addLayout(bar)
        self.finding_table = QTableWidget(0, 6)
        self.finding_table.setHorizontalHeaderLabels(["确认", "级别", "位置", "检查项", "问题", "建议"])
        self.finding_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.finding_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.finding_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.finding_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.finding_table.cellDoubleClicked.connect(self._goto_finding)
        layout.addWidget(self.finding_table, 1)
        hint = QLabel("双击问题行可定位到清洗后 Markdown 的对应行。")
        hint.setStyleSheet("color:#666;")
        layout.addWidget(hint)
        self._tab(w, "质检报告")

    def _build_settings_tab(self) -> None:
        w = QScrollArea()
        w.setWidgetResizable(True)
        w.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        content.setObjectName("settingsContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 8, 12, 10)
        w.setWidget(content)
        form_box = QGroupBox("处理与分段")
        form = QFormLayout(form_box)
        self.preset_combo = QComboBox()
        self.preset_combo.addItem("统一 500 字 / 超过 512 字才分段（默认）", "unified_500")
        form.addRow("分段模板：", self.preset_combo)
        self.default_sec_combo = QComboBox()
        for value, label in sorted(SECURITY_LEVELS.items()):
            self.default_sec_combo.addItem(f"{value} {label}", value)
        form.addRow("默认密级：", self.default_sec_combo)
        layout.addWidget(form_box)

        naming_box = QGroupBox("命名规则")
        naming_form = QFormLayout(naming_box)
        self.max_name_spin = QSpinBox()
        self.max_name_spin.setRange(10, 120)
        self.max_name_spin.setValue(50)
        self.max_name_spin.setSuffix(" 字符")
        naming_form.addRow("文档名称最长：", self.max_name_spin)
        self.code_table = QTableWidget(len(CATEGORIES), 2)
        self.code_table.setHorizontalHeaderLabels(["文档类别", "分类标引号"])
        self.code_table.verticalHeader().setVisible(False)
        self.code_table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked)
        self.code_table.setMaximumHeight(210)
        for row, cat in enumerate(CATEGORIES):
            name_item = QTableWidgetItem(f"{cat.name}")
            name_item.setData(Qt.UserRole, cat.key)
            name_item.setFlags(name_item.flags() & ~Qt.ItemIsEditable)
            self.code_table.setItem(row, 0, name_item)
            code_item = QTableWidgetItem(cat.code)
            self.code_table.setItem(row, 1, code_item)
        self.code_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.code_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        naming_form.addRow("分类代码：", self.code_table)
        naming_hint = QLabel("命名格式：分类标引号-密级-发布日期YYYYMMDD-文档名称.扩展名")
        naming_hint.setStyleSheet("color:#666;")
        naming_form.addRow("", naming_hint)
        layout.addWidget(naming_box)

        ai_box = QGroupBox("在线辅助模型（自动生成关键词，辅助分类/元数据；取消“完全离线”即启用）")
        ai_form = QFormLayout(ai_box)
        self.llm_provider_combo = QComboBox()
        for key, label in LLM_PROVIDERS.items():
            self.llm_provider_combo.addItem(label, key)
        self.llm_provider_combo.setToolTip(
            "DeepSeek 官方 API 保留原接口；本地/内网千问使用 OpenAI 兼容 /chat/completions，"
            "与同事项目相同的 JSON Schema 调用方式。两条通道都只发文本片段，不改写原文。")
        ai_form.addRow("辅助模型：", self.llm_provider_combo)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("留空表示保持已保存的密钥")
        self.model_label = QLabel("")
        self.api_label = QLabel("")
        self.btn_save_key = QPushButton("保存密钥")
        self.btn_test_api = QPushButton("测试连接")
        key_row = QHBoxLayout()
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.btn_save_key)
        key_row.addWidget(self.btn_test_api)
        ai_form.addRow("DeepSeek API Key：", key_row)
        self.key_status_label = QLabel("")
        self.key_status_label.setWordWrap(True)
        self.offline_check.stateChanged.connect(self._refresh_key_status)
        ai_form.addRow("密钥状态：", self.key_status_label)
        ai_form.addRow("接口地址：", self.api_label)
        ai_form.addRow("模型：", self.model_label)
        self.offline_hint = QLabel(
            "在线模式（默认）：未勾选“完全离线”时，程序自动把解析后的文本片段"
            "（分类/元数据样本、关键词分块）发送给 DeepSeek；公开 Word 和 PDF 均自动"
            "上传 MinerU。均不再逐文件弹窗确认。勾选“完全离线”后两条远程通道全部停止。")
        self.offline_hint.setWordWrap(True)
        ai_form.addRow("", self.offline_hint)
        layout.addWidget(ai_box)

        qwen_box = QGroupBox("本地/内网千问（OpenAI 兼容接口，API Key 可选）")
        qwen_form = QFormLayout(qwen_box)
        self.qwen_base_edit = QLineEdit()
        self.qwen_base_edit.setPlaceholderText("例如 http://127.0.0.1:18000/v1")
        self.qwen_model_edit = QLineEdit()
        self.qwen_model_edit.setPlaceholderText("服务 /models 返回的 model id，例如 Qwen3.8-27B")
        self.qwen_max_tokens_spin = QSpinBox()
        self.qwen_max_tokens_spin.setRange(256, 131072)
        self.qwen_max_tokens_spin.setSingleStep(512)
        self.qwen_max_tokens_spin.setValue(10000)
        self.qwen_timeout_spin = QSpinBox()
        self.qwen_timeout_spin.setRange(10, 3600)
        self.qwen_timeout_spin.setSuffix(" 秒")
        self.qwen_context_spin = QSpinBox()
        self.qwen_context_spin.setRange(8192, 2000000)
        self.qwen_context_spin.setSingleStep(4096)
        self.qwen_context_spin.setSuffix(" tokens")
        self.qwen_thinking_check = QCheckBox("启用思考（chat_template_kwargs.enable_thinking；默认关闭）")
        self.qwen_key_edit = QLineEdit()
        self.qwen_key_edit.setEchoMode(QLineEdit.Password)
        self.qwen_key_edit.setPlaceholderText("可选：仅在本地服务要求鉴权时填写")
        self.btn_save_qwen_key = QPushButton("保存可选 Key")
        self.btn_test_qwen = QPushButton("测试千问连接")
        qwen_key_row = QHBoxLayout()
        qwen_key_row.addWidget(self.qwen_key_edit, 1)
        qwen_key_row.addWidget(self.btn_save_qwen_key)
        qwen_key_row.addWidget(self.btn_test_qwen)
        self.qwen_status_label = QLabel("未检测")
        self.qwen_status_label.setWordWrap(True)
        self.qwen_status_label.setStyleSheet("color:#666;")
        qwen_form.addRow("接口地址：", self.qwen_base_edit)
        qwen_form.addRow("模型名：", self.qwen_model_edit)
        qwen_form.addRow("最大输出：", self.qwen_max_tokens_spin)
        qwen_form.addRow("超时：", self.qwen_timeout_spin)
        qwen_form.addRow("上下文预算：", self.qwen_context_spin)
        qwen_form.addRow("", self.qwen_thinking_check)
        qwen_form.addRow("API Key：", qwen_key_row)
        qwen_form.addRow("状态：", self.qwen_status_label)
        qwen_hint = QLabel(
            "接口路径固定为集中配置的 /chat/completions（测试连接查询 /models）。"
            "默认地址与模型名来自同事项目示例配置，可在本机改成自己的 vLLM / llama.cpp / SGLang 服务。"
            "千问不写 DeepSeek 用量台账；API Key 只存环境变量 DOCCLEAN_API_KEY、系统凭据库或 DPAPI 加密文件。")
        qwen_hint.setWordWrap(True)
        qwen_form.addRow("", qwen_hint)
        layout.addWidget(qwen_box)

        usage_box = QGroupBox("DeepSeek 用量与平价预算（本地估算）")
        usage_layout = QVBoxLayout(usage_box)
        self.usage_summary_label = QLabel("尚无用量记录。")
        self.usage_summary_label.setWordWrap(True)
        self.usage_summary_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        usage_layout.addWidget(self.usage_summary_label)
        self.usage_budget_label = QLabel("")
        self.usage_budget_label.setWordWrap(True)
        usage_layout.addWidget(self.usage_budget_label)
        budget_row = QHBoxLayout()
        budget_row.addWidget(QLabel("平价预算上限："))
        self.budget_spin = QDoubleSpinBox()
        self.budget_spin.setRange(0.0, 1000000.0)
        self.budget_spin.setDecimals(2)
        self.budget_spin.setSingleStep(1.0)
        self.budget_spin.setPrefix("¥ ")
        self.budget_spin.setSuffix(" 人民币")
        self.budget_spin.setSpecialValueText("不设预算")
        self.budget_spin.setValue(20.0)
        self.budget_spin.setToolTip("用户自设的费用提醒阈值，不是 DeepSeek 官方价格档位。")
        self.budget_period_combo = QComboBox()
        for key, label in (("daily", "每日"), ("monthly", "每月"), ("total", "累计")):
            self.budget_period_combo.addItem(label, key)
        budget_row.addWidget(self.budget_spin)
        budget_row.addWidget(QLabel("统计周期："))
        budget_row.addWidget(self.budget_period_combo)
        budget_row.addStretch(1)
        usage_layout.addLayout(budget_row)
        balance_row = QHBoxLayout()
        self.balance_label = QLabel("余额：未查询")
        self.balance_label.setWordWrap(True)
        self.balance_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.btn_refresh_balance = QPushButton("查询官方余额")
        self.btn_refresh_balance.setToolTip("调用 DeepSeek 官方 GET /user/balance；完全离线时不联网。")
        self.btn_open_usage = QPushButton("打开用量台账")
        balance_row.addWidget(self.balance_label, 1)
        balance_row.addWidget(self.btn_refresh_balance)
        balance_row.addWidget(self.btn_open_usage)
        usage_layout.addLayout(balance_row)
        usage_note = QLabel(
            "费用 = 每次 API 响应返回的 usage tokens × 官方公开价目（区分 Flash/Pro 与峰谷），"
            "含失败重试的已计费用途；本地估算，实际扣费以 DeepSeek 控制台为准。"
            "余额接口只返回当前余额，不提供历史账单。"
            "“平价预算”是用户自设的费用上限提醒，不是 DeepSeek 官方等级；0 表示不设预算。")
        usage_note.setWordWrap(True)
        usage_layout.addWidget(usage_note)
        layout.addWidget(usage_box)

        min_box = QGroupBox("MinerU")
        min_layout = QVBoxLayout(min_box)
        min_row = QHBoxLayout()
        self.mineru_label = QLabel("未检测")
        self.btn_detect_mineru = QPushButton("检测本机安装")
        min_row.addWidget(self.mineru_label, 1)
        min_row.addWidget(self.btn_detect_mineru)
        min_layout.addLayout(min_row)

        service_form = QFormLayout()
        self.mineru_service_combo = QComboBox()
        self.mineru_service_combo.addItem("MinerU 官方云端精准解析（mineru.net）", "official")
        self.mineru_service_combo.addItem("本地/内网 MinerU HTTP 服务（同事项目接口）", "local_http")
        self.mineru_service_combo.setToolTip(
            "官方云沿用现有 MinerU 精准解析 API；本地 HTTP 与同事网页项目同一调用方式："
            "自动探测 POST /v1/tasks（支持 Word/PDF）或旧版 /tasks（PDF），不要求 Token。")
        self.local_mineru_base_edit = QLineEdit()
        self.local_mineru_base_edit.setPlaceholderText("例如 http://127.0.0.1:8093")
        service_form.addRow("解析服务：", self.mineru_service_combo)
        service_form.addRow("本地服务地址：", self.local_mineru_base_edit)
        min_layout.addLayout(service_form)

        cloud_title = QLabel(
            "<b>精准解析 API（默认开启）</b>：公开（密级 1）的 Word 与 PDF（含旧版 DOC）"
            "共用同一条云端解析路线，自动上传，不再逐文件勾选；内部/秘密/机密按隐私规则不上传。"
            "TXT/MD 不上云。勾选“完全离线”可关闭全部云端上传。"
            "公开 Word/PDF 云端失败时不会回退本地解析器，会报错并保留日志供重试。")
        cloud_title.setWordWrap(True)
        min_layout.addWidget(cloud_title)
        cloud_form = QFormLayout()
        self.cloud_endpoint_label = QLabel("https://mineru.net")
        self.cloud_model_combo = QComboBox()
        for key, label in (("vlm", "vlm（推荐）"), ("pipeline", "pipeline"),
                           ("MinerU-HTML", "MinerU-HTML")):
            self.cloud_model_combo.addItem(label, key)
        self.cloud_lang_combo = QComboBox()
        for key, label in (("ch", "中文/英文/藏文混合（ch）"), ("en", "英文（en）"),
                           ("chinese_cht", "繁体中文（chinese_cht）"),
                           ("japan", "日文（japan）"), ("korean", "韩文（korean）")):
            self.cloud_lang_combo.addItem(label, key)
        self.cloud_pages_edit = QLineEdit()
        self.cloud_pages_edit.setPlaceholderText("可选，如 1-10；留空=全部")
        self.cloud_ocr_check = QCheckBox("OCR")
        self.cloud_ocr_check.setChecked(True)
        self.cloud_formula_check = QCheckBox("公式")
        self.cloud_formula_check.setChecked(True)
        self.cloud_table_check = QCheckBox("表格")
        self.cloud_table_check.setChecked(True)
        options_row = QHBoxLayout()
        for box in (self.cloud_ocr_check, self.cloud_formula_check, self.cloud_table_check):
            options_row.addWidget(box)
        options_row.addStretch(1)
        self.cloud_token_edit = QLineEdit()
        self.cloud_token_edit.setEchoMode(QLineEdit.Password)
        self.cloud_token_edit.setPlaceholderText("留空表示保持已保存的 Token")
        self.btn_save_cloud_token = QPushButton("保存 Token")
        self.btn_check_cloud = QPushButton("检测配置")
        token_row = QHBoxLayout()
        token_row.addWidget(self.cloud_token_edit, 1)
        token_row.addWidget(self.btn_save_cloud_token)
        token_row.addWidget(self.btn_check_cloud)
        self.cloud_status_label = QLabel("未检测")
        self.cloud_status_label.setWordWrap(True)
        self.cloud_status_label.setStyleSheet("color:#666;")
        cloud_form.addRow("接口地址：", self.cloud_endpoint_label)
        cloud_form.addRow("模型版本：", self.cloud_model_combo)
        cloud_form.addRow("识别语言：", self.cloud_lang_combo)
        cloud_form.addRow("页码范围：", self.cloud_pages_edit)
        cloud_form.addRow("解析选项：", options_row)
        cloud_form.addRow("API Token：", token_row)
        cloud_form.addRow("状态：", self.cloud_status_label)
        min_layout.addLayout(cloud_form)
        layout.addWidget(min_box)

        clean_box = QGroupBox("本地数据")
        clean_row = QHBoxLayout(clean_box)
        self.config_path_label = QLabel(f"配置目录：{self.store.path.parent}")
        self.config_path_label.setWordWrap(True)
        self.config_path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.config_path_label.setStyleSheet("color:#666;")
        self.btn_open_config = QPushButton("打开配置目录")
        self.btn_clean_logs = QPushButton("清理日志")
        self.btn_clean_tasks = QPushButton("清理任务缓存")
        clean_row.addWidget(self.config_path_label, 1)
        clean_row.addWidget(self.btn_open_config)
        clean_row.addWidget(self.btn_clean_logs)
        clean_row.addWidget(self.btn_clean_tasks)
        layout.addWidget(clean_box)
        layout.addStretch(1)

        self.btn_save_settings = QPushButton("保存设置")
        self.btn_save_settings.clicked.connect(self._save_settings)
        layout.addWidget(self.btn_save_settings)

        self.btn_save_key.clicked.connect(self._save_key)
        self.btn_test_api.clicked.connect(self._test_api)
        self.btn_detect_mineru.clicked.connect(self._detect_mineru_async)
        self.btn_save_cloud_token.clicked.connect(self._save_cloud_token)
        self.btn_check_cloud.clicked.connect(self._check_cloud_config)
        self.btn_open_config.clicked.connect(self._open_config_dir)
        self.btn_clean_logs.clicked.connect(self._clean_logs)
        self.btn_clean_tasks.clicked.connect(self._clean_tasks)
        self.btn_refresh_balance.clicked.connect(self._refresh_balance)
        self.btn_open_usage.clicked.connect(self._open_usage_ledger)
        self.budget_spin.valueChanged.connect(self._on_budget_widgets_changed)
        self.budget_period_combo.currentIndexChanged.connect(self._on_budget_widgets_changed)
        self.llm_provider_combo.currentIndexChanged.connect(self._provider_changed)
        self.btn_save_qwen_key.clicked.connect(self._save_qwen_key)
        self.btn_test_qwen.clicked.connect(self._test_qwen)
        self._tab(w, "设置")

    # ------------------------------------------------------------------
    def _load_settings_into_ui(self) -> None:
        self.out_edit.setText(self.settings.output_dir)
        self.offline_check.setChecked(self.settings.offline_mode)
        self.kb_check.setChecked(self.settings.kb_mode)
        security = int(self.settings.get("naming.security", 1) or 1)
        idx = max(0, self.sec_combo.findData(security))
        self.sec_combo.setCurrentIndex(idx)
        idx = max(0, self.default_sec_combo.findData(security))
        self.default_sec_combo.setCurrentIndex(idx)
        preset = self.settings.get("categories.segment_preset", "unified_500")
        idx = max(0, self.preset_combo.findData(preset))
        self.preset_combo.setCurrentIndex(idx)
        self.max_name_spin.setValue(int(self.settings.get("naming.max_name_chars", 50) or 50))
        code_map = self.settings.get("naming.code_map", {}) or {}
        for row, cat in enumerate(CATEGORIES):
            item = self.code_table.item(row, 1)
            if item is not None:
                item.setText(str(code_map.get(cat.key, cat.code)))
        self.api_label.setText(str(self.settings.get("deepseek.base_url", "")))
        self.model_label.setText(str(self.settings.get("deepseek.model", "")))
        provider = llm_provider(self.settings.raw())
        self.llm_provider_combo.blockSignals(True)
        self.llm_provider_combo.setCurrentIndex(max(0, self.llm_provider_combo.findData(provider)))
        self.llm_provider_combo.blockSignals(False)
        qwen = self.settings.get("qwen", {}) or {}
        self.qwen_base_edit.setText(str(qwen.get("base_url") or ""))
        self.qwen_model_edit.setText(str(qwen.get("model") or ""))
        self.qwen_max_tokens_spin.setValue(int(qwen.get("max_tokens", 10000) or 10000))
        self.qwen_timeout_spin.setValue(int(qwen.get("timeout_sec", 240) or 240))
        self.qwen_context_spin.setValue(int(qwen.get("context_tokens", 262144) or 262144))
        self.qwen_thinking_check.setChecked(bool(qwen.get("enable_thinking", False)))
        self.budget_spin.blockSignals(True)
        self.budget_period_combo.blockSignals(True)
        try:
            self.budget_spin.setValue(float(self.settings.get("deepseek.usage_budget_cny", 20.0) or 0.0))
            period = str(self.settings.get("deepseek.usage_budget_period", "monthly") or "monthly")
            self.budget_period_combo.setCurrentIndex(max(0, self.budget_period_combo.findData(period)))
        finally:
            self.budget_spin.blockSignals(False)
            self.budget_period_combo.blockSignals(False)
        self._refresh_provider_state()
        self._refresh_key_status()
        self._refresh_qwen_status()
        self._refresh_usage_panel()
        cloud = self.settings.get("mineru.cloud", {}) or {}
        self.cloud_check.setChecked(bool(cloud.get("enabled", True)))
        self.cloud_endpoint_label.setText(str(cloud.get("base_url") or "https://mineru.net"))
        for combo, key in ((self.cloud_model_combo, "model_version"),
                           (self.cloud_lang_combo, "language")):
            idx = max(0, combo.findData(str(cloud.get(key) or "")))
            combo.setCurrentIndex(idx)
        self.cloud_pages_edit.setText(str(cloud.get("page_ranges") or ""))
        self.cloud_ocr_check.setChecked(bool(cloud.get("is_ocr", True)))
        self.cloud_formula_check.setChecked(bool(cloud.get("enable_formula", True)))
        self.cloud_table_check.setChecked(bool(cloud.get("enable_table", True)))
        mineru = self.settings.get("mineru", {}) or {}
        self.mineru_service_combo.blockSignals(True)
        self.mineru_service_combo.setCurrentIndex(max(0, self.mineru_service_combo.findData(
            str(mineru.get("service") or "official"))))
        self.mineru_service_combo.blockSignals(False)
        local_mineru = mineru.get("local", {}) or {}
        self.local_mineru_base_edit.setText(str(local_mineru.get("base_url") or ""))
        self._refresh_cloud_status()

    def _save_settings(self) -> None:
        self.settings.set("general.output_dir", self.out_edit.text().strip())
        self.settings.set("general.offline_mode", self.offline_check.isChecked())
        self.settings.set("general.knowledge_base_mode", self.kb_check.isChecked())
        self._sync_provider_ui_into_settings()
        self.settings.set("naming.security", int(self.default_sec_combo.currentData() or 1))
        self.settings.set("naming.max_name_chars", int(self.max_name_spin.value()))
        code_map = {}
        for row, cat in enumerate(CATEGORIES):
            item = self.code_table.item(row, 1)
            code = item.text().strip() if item is not None else ""
            code_map[cat.key] = code or cat.code
        self.settings.set("naming.code_map", code_map)
        self.settings.set("categories.segment_preset", self.preset_combo.currentData())
        cloud = dict(self.settings.get("mineru.cloud", {}) or {})
        cloud.update({
            "enabled": self.cloud_check.isChecked(),
            "model_version": self.cloud_model_combo.currentData() or "vlm",
            "language": self.cloud_lang_combo.currentData() or "ch",
            "page_ranges": self.cloud_pages_edit.text().strip(),
            "is_ocr": self.cloud_ocr_check.isChecked(),
            "enable_formula": self.cloud_formula_check.isChecked(),
            "enable_table": self.cloud_table_check.isChecked(),
        })
        self.settings.set("mineru.cloud", cloud)
        deepseek_cfg = dict(self.settings.get("deepseek", {}) or {})
        deepseek_cfg.update({
            "usage_budget_cny": round(float(self.budget_spin.value()), 2),
            "usage_budget_period": self.budget_period_combo.currentData() or "monthly",
        })
        self.settings.set("deepseek", deepseek_cfg)
        try:
            self.store.save(self.settings)
            self._refresh_cloud_status()
            self._refresh_provider_state()
            self._refresh_key_status()
            self._refresh_qwen_status()
            self._refresh_usage_panel()
            self.statusBar().showMessage("设置已保存", 4000)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))

    def _sync_provider_ui_into_settings(self) -> None:
        """将模型提供方与 MinerU 服务选择写回内存设置（不接触任何密钥明文）。"""
        self.settings.set("llm.provider", self.llm_provider_combo.currentData() or "deepseek")
        qwen = dict(self.settings.get("qwen", {}) or {})
        qwen.update({
            "base_url": self.qwen_base_edit.text().strip(),
            "model": self.qwen_model_edit.text().strip(),
            "max_tokens": int(self.qwen_max_tokens_spin.value()),
            "timeout_sec": int(self.qwen_timeout_spin.value()),
            "context_tokens": int(self.qwen_context_spin.value()),
            "enable_thinking": bool(self.qwen_thinking_check.isChecked()),
        })
        self.settings.set("qwen", qwen)
        mineru = dict(self.settings.get("mineru", {}) or {})
        mineru["service"] = self.mineru_service_combo.currentData() or "official"
        local = dict(mineru.get("local", {}) or {})
        local["base_url"] = self.local_mineru_base_edit.text().strip()
        mineru["local"] = local
        self.settings.set("mineru", mineru)

    def _qwen_ui_config(self) -> dict:
        cfg = dict(self.settings.get("qwen", {}) or {})
        cfg.update({
            "base_url": self.qwen_base_edit.text().strip(),
            "model": self.qwen_model_edit.text().strip(),
            "max_tokens": int(self.qwen_max_tokens_spin.value()),
            "timeout_sec": int(self.qwen_timeout_spin.value()),
            "context_tokens": int(self.qwen_context_spin.value()),
            "enable_thinking": bool(self.qwen_thinking_check.isChecked()),
        })
        return cfg

    # ------------------------------------------------------------------
    def _pick_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择文档", self.settings.get("general.last_input_dir", ""),
            "文档 (*.doc *.docx *.pdf *.txt *.md *.zip);;所有文件 (*.*)")
        self._add_inputs(files)

    def _pick_zip(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "选择 ZIP", self.settings.get("general.last_input_dir", ""), "ZIP (*.zip)")
        self._add_inputs(files)

    def _queue_item_path(self, row: int) -> str:
        item = self.queue.item(row, 1)
        if item is None:
            return ""
        value = item.data(Qt.ItemDataRole.UserRole)
        return str(value or item.text())

    def _checked_rows(self) -> list[int]:
        rows: list[int] = []
        for row in range(self.queue.rowCount()):
            item = self.queue.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                rows.append(row)
        return rows

    def _on_queue_item_changed(self, item: QTableWidgetItem) -> None:
        if item is not None and item.column() == 0:
            self._update_queue_controls()

    def _update_queue_controls(self) -> None:
        total = self.queue.rowCount()
        checked = len(self._checked_rows())
        self.queue_summary_label.setText(f"共 {total} 项 · 已勾选 {checked}")
        all_checked = total > 0 and checked == total
        self.btn_check_all.setText("取消全选" if all_checked else "全选")
        busy = bool(self._batch_busy or (self.worker and self.worker.isRunning()))
        self.btn_remove_checked.setEnabled(total > 0 and not busy)
        self.btn_check_all.setEnabled(total > 0 and not busy)
        self.btn_clear.setEnabled(total > 0 and not busy)

    def _toggle_all_checked(self) -> None:
        if self._batch_busy or (self.worker and self.worker.isRunning()):
            return
        total = self.queue.rowCount()
        if total == 0:
            return
        check_all = len(self._checked_rows()) < total
        self.queue.blockSignals(True)
        try:
            for row in range(total):
                item = self.queue.item(row, 0)
                if item is not None:
                    item.setCheckState(Qt.CheckState.Checked if check_all
                                       else Qt.CheckState.Unchecked)
        finally:
            self.queue.blockSignals(False)
        self._update_queue_controls()

    def _remove_checked_rows(self) -> None:
        if self._batch_busy or (self.worker and self.worker.isRunning()):
            QMessageBox.information(self, "正在处理", "请先等待当前批次结束或取消后再编辑队列。")
            return
        if self._editing_markdown and self._dirty_markdown:
            QMessageBox.information(self, "有未保存的修改",
                                    "请先保存 Markdown 修改或退出编辑，再删除队列行。")
            return
        rows = self._checked_rows()
        if not rows and self.queue.selectionModel() is not None:
            rows = sorted({index.row() for index in self.queue.selectionModel().selectedRows()})
        if not rows:
            QMessageBox.information(self, "未勾选文件",
                                    "请先勾选要删除的队列文件，或选中一行后再点击“删除勾选”。")
            return
        message = f"将从批次队列移除 {len(rows)} 个文件。"
        if any(row in self.records for row in rows):
            message += "\n已生成的成果文件不会删除。"
        message += "\n是否继续？"
        if QMessageBox.question(self, "删除队列文件", message) != QMessageBox.Yes:
            return
        old_records = dict(self.records)
        old_count = self.queue.rowCount()
        removing = set(rows)
        survivors = [row for row in range(old_count) if row not in removing]
        new_inputs = [self._queue_item_path(row) for row in survivors]
        new_records = {new_row: old_records[old_row] for new_row, old_row in enumerate(survivors)
                       if old_row in old_records}
        current = self.queue.currentRow()
        self.queue.blockSignals(True)
        try:
            for row in sorted(rows, reverse=True):
                self.queue.removeRow(row)
        finally:
            self.queue.blockSignals(False)
        self.pending_inputs = [path for path in new_inputs if path]
        self.records = new_records
        self._update_queue_controls()
        if self.queue.rowCount():
            target = min(current if current >= 0 else 0, self.queue.rowCount() - 1)
            self.queue.setCurrentCell(target, 1)
            self.queue.selectRow(target)
            self._on_queue_selected()
        else:
            self._clear_record_view()
        self.statusBar().showMessage(f"已从队列移除 {len(rows)} 个文件（未删除原文件）", 5000)

    def _clear_record_view(self) -> None:
        self._current_record = None
        self._reset_markdown_editor_state()
        self.compare_hint.setText("该文件尚未处理完成")
        self.raw_view.clear()
        self.cleaned_view.clear()
        self._clear_source_preview()
        self.preview.clear()
        self._md_anchor_lines.clear()
        self.image_list.clear()
        self.meta_table.setRowCount(0)
        self.kw_table.setRowCount(0)
        self.finding_table.setRowCount(0)

    def _add_inputs(self, files: list[str]) -> None:
        added = 0
        for raw in files:
            path = str(Path(raw))
            if not Path(path).exists():
                continue
            suffix = Path(path).suffix.lower()
            if suffix not in (".doc", ".docx", ".pdf", ".txt", ".md", ".zip"):
                continue
            self.pending_inputs.append(path)
            row = self.queue.rowCount()
            self.queue.insertRow(row)
            check_item = QTableWidgetItem()
            check_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                                | Qt.ItemFlag.ItemIsSelectable)
            check_item.setCheckState(Qt.CheckState.Unchecked)
            check_item.setToolTip("勾选此文件后可点击“删除勾选”从队列移除")
            self.queue.setItem(row, 0, check_item)
            name_item = QTableWidgetItem(Path(path).name)
            name_item.setToolTip(path)
            name_item.setData(Qt.ItemDataRole.UserRole, path)
            self.queue.setItem(row, 1, name_item)
            self.queue.setItem(row, 2, QTableWidgetItem("待识别"))
            self.queue.setItem(row, 3, QTableWidgetItem("-"))
            self.queue.setItem(row, 4, QTableWidgetItem("待处理"))
            added += 1
        if added:
            self.statusBar().showMessage(f"已加入 {added} 个输入文件", 4000)
            self.settings.set("general.last_input_dir", str(Path(files[0]).parent))
        else:
            QMessageBox.information(self, "未加入文件", "仅支持 DOC/DOCX/PDF/TXT/MD/ZIP。")
        self._update_queue_controls()

    def _pick_output(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择输出目录", self.out_edit.text())
        if folder:
            self.out_edit.setText(folder)

    def _clear_queue(self) -> None:
        if self._batch_busy or (self.worker and self.worker.isRunning()):
            QMessageBox.information(self, "正在处理", "请先取消当前批次。")
            return
        self.pending_inputs.clear()
        self.queue.setRowCount(0)
        self.records.clear()
        self._clear_record_view()
        self._update_queue_controls()

    # ------------------------------------------------------------------
    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        files = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        dirs: list[str] = []
        plain: list[str] = []
        for f in files:
            if Path(f).is_dir():
                dirs.extend(str(p) for p in sorted(Path(f).glob("*")) if p.is_file())
            else:
                plain.append(f)
        self._add_inputs(dirs + plain)

    # ------------------------------------------------------------------
    def _pending_sensitivity_candidates(self, security: int) -> list[tuple[str, list[str]]]:
        """启动前逐文件扫描敏感性提示；只显示标签，不回显命中的原文。

        ZIP 在此不解包，因此其内文件若转换后命中 guard 仍会保持本地处理；
        如确需远程，请解压后将原文件单独重新导入确认。
        """
        candidates: list[tuple[str, list[str]]] = []
        for raw in self.pending_inputs:
            path = Path(raw)
            if path.suffix.lower() == ".zip":
                continue
            try:
                hits = list(source_sensitivity_hints(path, path.name))
            except Exception:  # noqa: BLE001
                hits = []
            if security > 1:
                level = SECURITY_LEVELS.get(security, str(security))
                label = f"用户选择的批次密级：{security} {level}"
                if label not in hits:
                    hits.append(label)
            if hits:
                candidates.append((str(path), hits))
        return candidates

    def _start_batch(self) -> None:
        # QThread.start() 返回后 isRunning() 可能短暂仍为 False；按钮点击也可能
        # 在同一事件循环里排队两次。显式忙标志保证一个窗口只运行一个批次。
        if self._batch_busy or (self.worker and self.worker.isRunning()):
            return
        if not self.pending_inputs:
            QMessageBox.information(self, "没有输入", "请先导入 DOC/DOCX/PDF/TXT 或 ZIP。")
            return
        # 提供方/接口地址与“保存设置”走同一个同步函数；否则用户切换后直接开始
        # 会继续用上一次保存的默认值（例如仍用 DeepSeek）。只同步到内存，不写密钥。
        self._sync_provider_ui_into_settings()
        out = self.out_edit.text().strip()
        if not out:
            QMessageBox.information(self, "缺少输出目录", "请选择输出目录。")
            return
        try:
            # 输出目录可以位于项目之外、其他盘符或含中文/空格的路径。
            # 统一转成绝对路径并真实试写，失败时给出路径与可操作的原因。
            out_path = prepare_output_dir(out, base_dir=Path.cwd())
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            self._log("输出目录不可用：" + message.replace("\n", " "))
            QMessageBox.warning(
                self, "输出目录不可写",
                message + "\n\n输出目录不要求在项目目录内，也可以是其他盘符。\n"
                          "若选择的是系统保护目录或只读位置，请改选文档、桌面或数据盘中的普通文件夹。")
            return
        out = str(out_path)
        self.out_edit.setText(out)
        self.settings.set("general.output_dir", out)
        category = self.cat_combo.currentData() or None
        security = int(self.sec_combo.currentData() or 1)
        offline = self.offline_check.isChecked()
        use_cloud = self.cloud_check.isChecked()
        cloud_note = ""
        if use_cloud and offline:
            use_cloud = False
            cloud_note = ("完全离线：MinerU 云端已停用，Word 和 PDF 均改用本地转换"
                          "（DOCX 用内置解析器，PDF 用本机 MinerU；未安装本机 MinerU 时 PDF 会报错）。")
        elif use_cloud and security != 1:
            # 非公开仍按隐私规则不进云端；Word 与 PDF 同规则使用本地转换。
            cloud_note = ("当前批次密级不是公开：按隐私规则不会上传 Word/PDF 到 MinerU 云端，"
                          "两者均按本地模式处理。DeepSeek 文本仍受“完全离线”控制；"
                          "如内容确为公开，请改为 1 公开；如含敏感内容请勾选完全离线。")
        elif use_cloud:
            try:
                adapter = self._cloud_adapter()
                cloud_ready = adapter.detect(refresh=True).configured
            except Exception:  # noqa: BLE001
                cloud_ready = False
            if not cloud_ready:
                if str(self.mineru_service_combo.currentData() or "") in ("local_http", "local"):
                    self._log("MinerU 本地 HTTP 服务地址无效：已阻止开始，未改用本地解析。")
                    QMessageBox.warning(
                        self, "MinerU 本地 HTTP 服务未就绪",
                        "当前选择的 MinerU 服务为本地/内网 HTTP，但地址无效或未填写。本次未开始处理。\n\n"
                        "公开 Word 和 PDF 共用同一条 MinerU 解析路线，不会静默改用本地转换。"
                        "请到设置页填写以 http:// 或 https:// 开头的服务地址并重启开始；"
                        "如果要进行本地转换，请勾选“完全离线”或取消勾选云端开关后重新开始。")
                else:
                    self._log("MinerU 云端未配置：已阻止开始，未改用本地解析。")
                    QMessageBox.warning(
                        self, "MinerU 云端未配置",
                        "未检测到有效的 MinerU 精准解析 Token，本次未开始处理。\n\n"
                        "公开 Word 和 PDF 共用同一条云端 MinerU 路线，不会静默改用本地转换。"
                        "请到设置页保存 MinerU API Token 后重试；\n"
                        "如果要进行本地转换，请勾选“完全离线”或取消勾选云端开关后重新开始。")
                return
        # 公开 Word/PDF（含旧版 DOC）共用云端路线；取消云端开关或完全离线才本地转换。
        cloud_approved: set[str] = set()
        # 在线模式：未勾选“完全离线”即自动使用 DeepSeek，不再逐文件确认。
        online = not offline
        online_note = ""
        if online:
            # 按当前所选提供方检查。本地千问只要求合法 http(s) 地址，Key 可选；
            # DeepSeek 仍使用原来的 CredentialStore 配置检查与错误文案。
            if not build_llm_client(self.settings).configured():
                online = False
                online_note = (missing_config_message(self.settings) +
                               "；本次关键词使用本地规则，请在设置页补齐配置后重新处理。")
        remote_sensitive_approved: set[str] = set()
        if online or (use_cloud and security == 1):
            candidates = self._pending_sensitivity_candidates(security)
            if candidates:
                destinations: list[str] = []
                if online:
                    client = build_llm_client(self.settings)
                    destinations.append(
                        f"辅助模型：{provider_name(self.settings)} · {client.base_url} · 模型 {client.model}")
                if use_cloud and security == 1:
                    if str(self.mineru_service_combo.currentData() or "") in ("local_http", "local"):
                        destinations.append("MinerU 本地/内网 HTTP：" + self.local_mineru_base_edit.text().strip())
                    else:
                        destinations.append("MinerU 官方云端：https://mineru.net")
                destinations.append("仅发送本地解析后的文本/文档片段；未勾选或取消授权的文件本批次仅本地处理。")
                try:
                    remote_sensitive_approved = ask_sensitive_remote_approval(
                        self, candidates, destinations="\n".join(destinations))
                except Exception as exc:  # noqa: BLE001
                    remote_sensitive_approved = set()
                    self._log("敏感文件确认窗口异常：" + str(exc) + "；为安全起见全部仅本地处理。")
                self._log("敏感性预检：" + str(len(candidates)) + " 个文件需确认；本次授予远程批准 "
                          + ("、".join(sorted(remote_sensitive_approved)) or "0 个") + "。")
        options = BatchOptions(
            inputs=list(self.pending_inputs), output_dir=out, category=category,
            security=security, force_mineru=self.force_check.isChecked(),
            offline=offline, mineru_cloud=use_cloud, cloud_approved=cloud_approved,
            auto_online=online, remote_consent=online,
            remote_approved=set(), remote_sensitive_approved=remote_sensitive_approved,
            kb_tree=self.kb_check.isChecked(), domain="",
            agent_mode=self.agent_check.isChecked())
        self.records.clear()
        for row in range(self.queue.rowCount()):
            self.queue.setItem(row, 2, QTableWidgetItem("待识别"))
            self.queue.setItem(row, 4, QTableWidgetItem("排队中"))
        self.log_view.clear()
        if cloud_note:
            self._log(cloud_note)
        if online_note:
            self._log(online_note)
        self.progress.setValue(0)
        self.btn_start.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self._batch_busy = True
        self._update_queue_controls()
        self.worker = BatchWorker(self.settings, options)
        self.worker.event.connect(self._on_event)
        self.worker.completed.connect(self._on_batch_done)
        self.worker.failed.connect(self._on_batch_failed)
        self.worker.start()
        self.current_label.setText("正在处理…")

    def _cancel_batch(self) -> None:
        if self.worker:
            self.worker.cancel()
            self.statusBar().showMessage("正在取消，请等待当前步骤结束…")

    def _on_event(self, event: dict) -> None:
        kind = event.get("kind")
        if kind == "log":
            self._log(str(event.get("message", "")))
        elif kind == "stage":
            idx = int(event.get("index") or 1)
            total = int(event.get("total") or 1)
            percent = int(event.get("percent") or 0)
            overall = int(((idx - 1) + percent / 100.0) / max(1, total) * 100)
            self.progress.setValue(max(0, min(100, overall)))
            self.current_label.setText(
                f"[{idx}/{total}] {event.get('name', '')} · {event.get('stage', '')}")
            if event.get("message"):
                self._log(f"[{event.get('stage')}] {event.get('message')}")
            row = idx - 1
            if 0 <= row < self.queue.rowCount():
                self.queue.setItem(row, 4, QTableWidgetItem(str(event.get("stage") or "处理中")))
        elif kind == "item_start":
            idx = int(event.get("index") or 1)
            self._log(f"开始处理：{event.get('name')}")
            row = idx - 1
            if 0 <= row < self.queue.rowCount():
                self.queue.setItem(row, 4, QTableWidgetItem("处理中"))
        elif kind == "item_done":
            idx = int(event.get("index") or 1)
            payload = event.get("record") or {}
            try:
                record = DocumentRecord.from_dict(payload)
            except Exception:
                record = None
            row = idx - 1
            if record is not None:
                self.records[row] = record
                if 0 <= row < self.queue.rowCount():
                    cat = CATEGORY_BY_KEY.get(record.category)
                    self.queue.setItem(row, 2, QTableWidgetItem(cat.name if cat else record.category))
                    self.queue.setItem(row, 3, QTableWidgetItem(str(record.security)))
                    self.queue.setItem(row, 4, QTableWidgetItem(record.status))
                    self._color_row(row, record.status)
            resumed = "，断点续跑复用成果" if event.get("resumed") else ""
            self._log(f"完成：{payload.get('original_name') or event.get('name') or ''}"
                      f"（{payload.get('status', '')}{resumed}）")
            # 处理期间用户已选中该行时，selection 不会再次变化；主动刷新对照，
            # 否则会一直停留在“该文件尚未处理完成”。
            if record is not None and row == self.queue.currentRow():
                self._on_queue_selected()
            self._refresh_usage_panel()
        elif kind == "error":
            self._log("错误：" + str(event.get("message")))
        elif kind == "batch_done":
            counts = event.get("counts") or {}
            self.progress.setValue(100)
            self.current_label.setText(
                f"批次结束：通过 {counts.get('通过', 0)}，需复核 {counts.get('需人工复核', 0)}，"
                f"未通过 {counts.get('未通过', 0)}，失败 {counts.get('failed', 0)}")
            self.statusBar().showMessage("批次完成，可浏览成果", 8000)
            agent = event.get("agent") or {}
            review = agent.get("review") or {}
            if review.get("index"):
                self._log(f"待复核索引：{review.get('index')}")
            if agent.get("metrics"):
                self._log(f"批次指标：{agent.get('metrics')}")
            self._refresh_usage_panel()

    def _log(self, message: str) -> None:
        if not message:
            return
        try:
            from .crashlog import note
            note("界面：" + message)
        except Exception:
            pass
        self.log_view.appendPlainText(message)
        self.log_view.verticalScrollBar().setValue(self.log_view.verticalScrollBar().maximum())

    def _color_row(self, row: int, status: str) -> None:
        color = QColor("#137333") if status == "已完成" else (
            QColor("#b06000") if status == "需人工复核" else QColor("#c5221f"))
        for col in range(1, self.queue.columnCount()):
            item = self.queue.item(row, col)
            if item:
                item.setForeground(color)

    def _on_batch_done(self, result) -> None:
        self.btn_start.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self._batch_busy = False
        self.worker = None
        self.progress.setValue(100)
        self._log(f"批次 {getattr(result, 'batch_id', '')} 处理结束")
        self._update_queue_controls()
        self._refresh_usage_panel()

    def _on_batch_failed(self, message: str) -> None:
        self.btn_start.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self._batch_busy = False
        self.worker = None
        self._log("批次失败：" + message)
        self._update_queue_controls()
        self._refresh_usage_panel()
        QMessageBox.warning(self, "处理失败", message)

    # ------------------------------------------------------------------
    def _on_queue_selected(self) -> None:
        rows = self.queue.selectionModel().selectedRows() if self.queue.selectionModel() else []
        if not rows:
            self._clear_record_view()
            return
        row = rows[0].row()
        record = self.records.get(row)
        if (record is not self._current_record and self._editing_markdown
                and self._dirty_markdown):
            answer = QMessageBox.question(
                self, "有未保存的 Markdown 修改",
                "切换文件将丢失尚未保存的修改，是否继续？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                for old_row, old_record in self.records.items():
                    if old_record is self._current_record:
                        self.queue.blockSignals(True)
                        self.queue.setCurrentCell(old_row, 1)
                        self.queue.selectRow(old_row)
                        self.queue.blockSignals(False)
                        break
                return
        if record is None:
            self._clear_record_view()
            return
        self._load_record(record)

    def _load_record(self, record: DocumentRecord | None) -> None:
        self._current_record = record
        self._reset_markdown_editor_state()
        if record is None:
            return
        self.compare_hint.setText(
            f"{record.original_name} → {record.base_name} · 结论：{record.status}")
        self.raw_view.setPlainText(record.raw_markdown or "")
        self.cleaned_view.setPlainText(record.cleaned_markdown or "")
        cursor = self.cleaned_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        self.cleaned_view.setTextCursor(cursor)
        self.cleaned_view.setExtraSelections([])
        self._load_source_preview(record)
        self._render_preview(record)
        self._load_metadata(record)
        self._load_keywords(record)
        self._load_findings(record)
        self._load_images(record)

    def _load_source_preview(self, record: DocumentRecord) -> None:
        """左列优先显示原始 PDF；非 PDF 或 PDF 不可用时显示解析原文。"""
        candidates: list[Path] = []
        if record.source_path:
            candidates.append(Path(record.source_path))
        if record.output_dir and record.original_name:
            candidates.append(Path(record.output_dir) / record.original_name)
        for candidate in candidates:
            if candidate.is_file() and candidate.suffix.lower() == ".pdf":
                if self.pdf_preview.load(candidate):
                    self.source_stack.setCurrentWidget(self.pdf_preview)
                    self.source_label.setText(f"原始 PDF：{candidate.name}")
                    return
        self.pdf_preview.clear()
        self.source_stack.setCurrentWidget(self.raw_view)
        if record.suffix.lower() == ".pdf":
            self.source_label.setText("原始 PDF 不可用，显示转换原文（左侧为行号）")
        else:
            self.source_label.setText("原始文件（本地解析原文，左侧为行号）")

    def _clear_source_preview(self) -> None:
        try:
            self.pdf_preview.clear()
        except Exception:
            pass
        self.source_stack.setCurrentWidget(self.raw_view)
        self.source_label.setText("原始文件")

    def _render_preview(self, record: DocumentRecord, markdown: str | None = None) -> None:
        folder = Path(record.output_dir or "")
        text = record.cleaned_markdown if markdown is None else markdown
        try:
            html = markdown_to_html(text or "",
                                    title=record.title or record.original_name,
                                    qt_compat=True)
        except Exception:
            html = ("<pre>" + (text or "").replace("<", "&lt;")
                    + "</pre>")
        # 必须先设置 baseUrl，再 setHtml；否则 images/ 相对路径会解析失败。
        if folder.is_dir():
            self.preview.document().setBaseUrl(
                QUrl.fromLocalFile(str(folder) + os.sep))
        else:
            self.preview.document().setBaseUrl(QUrl())
        self.preview.setHtml(html)
        self._md_anchor_lines = sorted({int(value) for value in
                                          re.findall(r'name="mdline-(\d+)"', html)})
        self._schedule_preview_sync()

    def _reset_markdown_editor_state(self) -> None:
        self._editing_markdown = False
        self._dirty_markdown = False
        if hasattr(self, "_preview_timer"):
            self._preview_timer.stop()
        if hasattr(self, "cleaned_view"):
            self.cleaned_view.setReadOnly(True)
        if hasattr(self, "btn_edit_md"):
            self.btn_edit_md.setText("编辑 Markdown")
            self.btn_edit_md.setEnabled(self._current_record is not None)
            self.btn_save_md.setText("保存修改")
            self.btn_save_md.setEnabled(False)
            self._md_anchor_lines = []

    def _toggle_markdown_edit(self) -> None:
        record = self._current_record
        if record is None:
            QMessageBox.information(self, "请先选择文件", "请先选择一条已处理完成的记录。")
            return
        if not self._editing_markdown:
            self._editing_markdown = True
            self._dirty_markdown = False
            self.cleaned_view.setReadOnly(False)
            self.cleaned_view.setFocus(Qt.FocusReason.OtherFocusReason)
            self.btn_edit_md.setText("退出编辑")
            self.btn_save_md.setText("保存修改")
            self.btn_save_md.setEnabled(False)
            self.statusBar().showMessage(
                "正在编辑清洗后的 Markdown：右侧实时预览；保存后写入 MD、重新质检并刷新质检报告")
            return
        if self._dirty_markdown:
            answer = QMessageBox.question(
                self, "放弃未保存的修改", "退出编辑并放弃尚未保存的 Markdown 修改？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        self._reset_markdown_editor_state()
        self.cleaned_view.setPlainText(record.cleaned_markdown or "")
        self._render_preview(record)
        self.statusBar().showMessage("已退出编辑，未保存的修改已撤销", 4000)

    def _on_cleaned_text_changed(self) -> None:
        if not self._editing_markdown:
            return
        record = self._current_record
        if record is None:
            return
        self._dirty_markdown = self.cleaned_view.toPlainText() != (record.cleaned_markdown or "")
        self.btn_save_md.setEnabled(self._dirty_markdown)
        self.btn_save_md.setText("保存修改 *" if self._dirty_markdown else "保存修改")
        if self._dirty_markdown:
            self._preview_timer.start()
        else:
            self._preview_timer.stop()
            self._render_preview(record)

    def _refresh_live_preview(self) -> None:
        if not self._editing_markdown or self._current_record is None:
            return
        self._render_preview(self._current_record, self.cleaned_view.toPlainText())

    def _save_markdown_edit(self) -> None:
        record = self._current_record
        if record is None or not self._editing_markdown:
            return
        text = self.cleaned_view.toPlainText()
        if text == (record.cleaned_markdown or ""):
            self.statusBar().showMessage("Markdown 未修改", 3000)
            self.btn_save_md.setEnabled(False)
            return
        if not text.strip():
            QMessageBox.warning(self, "Markdown 不能为空",
                                "清洗后的 Markdown 不能保存为空。请恢复内容或点击“退出编辑”放弃修改。")
            return
        self._preview_timer.stop()
        self.btn_save_md.setEnabled(False)
        self.btn_save_md.setText("正在保存…")
        self.btn_edit_md.setEnabled(False)
        self.statusBar().showMessage("正在写入 Markdown、重新质检并刷新报告…")
        settings = self.settings.raw()

        def job():
            return revalidate_record(record, settings, cleaned_override=text,
                                     note="已保存 Markdown 修改")

        def failed(message):
            self.btn_edit_md.setEnabled(True)
            self.btn_save_md.setText("保存修改 *")
            self.btn_save_md.setEnabled(True)
            self.statusBar().showMessage("Markdown 保存失败", 6000)
            QMessageBox.warning(self, "保存失败", message)

        self._run_task(job, lambda summary: self._after_revalidate(
            record, summary, "已保存 Markdown 修改"), failed)

    def _on_cleaned_cursor_moved(self) -> None:
        if self._current_record is None:
            return
        line = self.cleaned_view.textCursor().blockNumber() + 1
        self._scroll_preview_to_line(line)

    def _schedule_preview_sync(self) -> None:
        if not hasattr(self, "_md_anchor_lines") or not self._md_anchor_lines:
            return
        line = self.cleaned_view.textCursor().blockNumber() + 1
        QTimer.singleShot(0, lambda value=line: self._scroll_preview_to_line(value))

    def _scroll_preview_to_line(self, line: int) -> None:
        """点击/移动清洗 MD 行时，滚动到最近的 mdline 锚点。"""
        if not self._md_anchor_lines:
            return
        position = bisect_right(self._md_anchor_lines, max(1, int(line))) - 1
        anchor_line = self._md_anchor_lines[position if position >= 0 else 0]
        self.preview.scrollToAnchor(f"mdline-{anchor_line}")

    def _load_images(self, record: DocumentRecord) -> None:
        self.image_list.clear()
        folder = Path(record.output_dir or "") / "images"
        if not folder.is_dir():
            return
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() not in IMAGE_SUFFIXES:
                continue
            pix = QPixmap(str(path))
            item = QListWidgetItem(QIcon(pix.scaled(140, 140, Qt.KeepAspectRatio,
                                                    Qt.SmoothTransformation)), path.name)
            item.setData(Qt.UserRole, str(path))
            item.setToolTip(str(path))
            self.image_list.addItem(item)

    def _load_metadata(self, record: DocumentRecord) -> None:
        self.meta_table.setRowCount(0)
        if record.metadata is None:
            return
        for field in record.metadata.fields:
            row = self.meta_table.rowCount()
            self.meta_table.insertRow(row)
            name_item = QTableWidgetItem(field.name)
            name_item.setFlags(name_item.flags() & ~Qt.ItemIsEditable)
            name_item.setData(Qt.UserRole, field.name)
            self.meta_table.setItem(row, 0, name_item)
            value_item = QTableWidgetItem(field.value)
            self.meta_table.setItem(row, 1, value_item)
            ev = QTableWidgetItem(field.evidence)
            ev.setFlags(ev.flags() & ~Qt.ItemIsEditable)
            self.meta_table.setItem(row, 2, ev)
            conf = QTableWidgetItem(f"{field.confidence:.2f}")
            conf.setFlags(conf.flags() & ~Qt.ItemIsEditable)
            self.meta_table.setItem(row, 3, conf)
            src = QTableWidgetItem(field.source)
            src.setFlags(src.flags() & ~Qt.ItemIsEditable)
            self.meta_table.setItem(row, 4, src)

    def _load_keywords(self, record: DocumentRecord) -> None:
        values = keyword_lines(record.cleaned_markdown or "")
        self.kw_table.setRowCount(0)
        for idx, value in enumerate(values, start=1):
            row = self.kw_table.rowCount()
            self.kw_table.insertRow(row)
            num = QTableWidgetItem(str(idx))
            num.setFlags(num.flags() & ~Qt.ItemIsEditable)
            self.kw_table.setItem(row, 0, num)
            self.kw_table.setItem(row, 1, QTableWidgetItem(value))
            src = QTableWidgetItem("自动/人工")
            src.setFlags(src.flags() & ~Qt.ItemIsEditable)
            self.kw_table.setItem(row, 2, src)

    def _load_findings(self, record: DocumentRecord) -> None:
        findings = list(record.findings or [])
        self.finding_table.setRowCount(0)
        for finding in findings:
            row = self.finding_table.rowCount()
            self.finding_table.insertRow(row)
            check = QTableWidgetItem("")
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            check.setCheckState(Qt.Checked if finding.manually_confirmed else Qt.Unchecked)
            check.setData(Qt.UserRole, finding.finding_id)
            self.finding_table.setItem(row, 0, check)
            level = QTableWidgetItem(finding.level)
            level.setForeground(QColor("#c5221f") if finding.level == LEVEL_FAIL else QColor("#b06000"))
            self.finding_table.setItem(row, 1, level)
            loc = QTableWidgetItem(f"第{finding.line}行" if finding.line else "—")
            loc.setData(Qt.UserRole, finding.line)
            self.finding_table.setItem(row, 2, loc)
            self.finding_table.setItem(row, 3, QTableWidgetItem(finding.title))
            self.finding_table.setItem(row, 4, QTableWidgetItem(finding.message))
            self.finding_table.setItem(row, 5, QTableWidgetItem(finding.advice))
        summary = record.summary
        if summary is not None:
            self.result_label.setText(
                f"结论：{summary.status} · 未通过 {summary.counts.get(LEVEL_FAIL, 0)} · "
                f"需复核 {summary.counts.get(LEVEL_REVIEW, 0)}")
        else:
            self.result_label.setText("尚未质检")

    # ------------------------------------------------------------------
    def _save_metadata(self) -> None:
        record = self._current_record
        if record is None or record.metadata is None:
            return
        for row in range(self.meta_table.rowCount()):
            name_item = self.meta_table.item(row, 0)
            value_item = self.meta_table.item(row, 1)
            if not name_item or not value_item:
                continue
            name = name_item.data(Qt.UserRole) or name_item.text()
            value = value_item.text().strip()
            field = record.metadata.get(name)
            old = field.value if field else ""
            if value != old:
                record.metadata.set_value(name, value, confidence=1.0, source="人工编辑")
        md = reapply_metadata(record.cleaned_markdown, record.metadata)
        self._run_revalidate(record, md, "已保存元数据")

    def _save_keywords(self) -> None:
        record = self._current_record
        if record is None:
            return
        values = []
        for row in range(self.kw_table.rowCount()):
            item = self.kw_table.item(row, 1)
            if item:
                values.append(item.text().strip())
        md, applied = replace_keyword_lines(record.cleaned_markdown, values)
        self._run_revalidate(record, md, f"已保存 {applied} 条关键词")

    def _run_revalidate(self, record: DocumentRecord, markdown: str, note: str) -> None:
        settings = self.settings.raw()
        self.statusBar().showMessage("正在重新质检…")

        def job():
            return revalidate_record(record, settings, cleaned_override=markdown, note=note)

        self._run_task(job, lambda summary: self._after_revalidate(record, summary, note))

    def _after_revalidate(self, record: DocumentRecord, summary, note: str) -> None:
        self._load_record(record)
        self.statusBar().showMessage(
            f"{note}；结论：{getattr(summary, 'status', '')}", 6000)

    def _confirm_findings(self) -> None:
        record = self._current_record
        if record is None:
            return
        ids = []
        for row in range(self.finding_table.rowCount()):
            item = self.finding_table.item(row, 0)
            if item and item.checkState() == Qt.Checked:
                ids.append(item.data(Qt.UserRole) or "")
        if not ids:
            QMessageBox.information(self, "未选择", "请先勾选需要确认的问题。")
            return
        settings = self.settings.raw()

        def job():
            return confirm_findings(record, settings, ids)

        self._run_task(job, lambda summary: self._after_revalidate(record, summary, "已人工确认"))

    def _recheck(self) -> None:
        record = self._current_record
        if record is None:
            return
        self._run_revalidate(record, record.cleaned_markdown, "重新质检")

    def _goto_finding(self, row: int, _column: int) -> None:
        item = self.finding_table.item(row, 2)
        if not item:
            return
        line = item.data(Qt.UserRole)
        if not line:
            return
        self.tabs.setCurrentIndex(1)
        block = self.cleaned_view.document().findBlockByNumber(max(0, int(line) - 1))
        cursor = QTextCursor(block)
        self.cleaned_view.setTextCursor(cursor)
        self.cleaned_view.centerCursor()
        selection = QTextEdit.ExtraSelection()
        selection.cursor = cursor
        selection.format.setBackground(QColor("#fff3b0"))
        self.cleaned_view.setExtraSelections([selection])
        self._scroll_preview_to_line(int(line))

    # ------------------------------------------------------------------
    def _open_path(self, path: Path) -> bool:
        """打开文件/目录；Windows 优先系统 Shell，再回退资源管理器和 Qt。"""
        self._last_open_error = ""
        try:
            path = Path(path).expanduser().resolve()
        except OSError:
            pass
        target = os.path.normpath(str(path)) if os.name == "nt" else str(path)
        errors: list[str] = []
        if os.name == "nt":
            try:
                os.startfile(target)  # type: ignore[attr-defined]
                self._note_open_success("Shell", target)
                return True
            except OSError as exc:
                errors.append(f"os.startfile: {exc}")
            if path.is_dir():
                try:
                    subprocess.Popen(["explorer.exe", target], close_fds=True)
                    self._note_open_success("explorer.exe", target)
                    return True
                except OSError as exc:
                    errors.append(f"explorer.exe: {exc}")
        try:
            if QDesktopServices.openUrl(QUrl.fromLocalFile(target)):
                self._note_open_success("QDesktopServices", target)
                return True
            errors.append("QDesktopServices.openUrl 返回 False")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"QDesktopServices: {exc}")
        self._last_open_error = "；".join(errors)[:600]
        try:
            from .crashlog import note
            note("打开路径失败：" + target + "：" + self._last_open_error)
        except Exception:
            pass
        return False

    @staticmethod
    def _note_open_success(method: str, target: str) -> None:
        """记下成功打开所用的实际路径，便于用户反馈打不开时诊断。"""
        try:
            from .crashlog import note
            note(f"已通过 {method} 打开路径：{target}")
        except Exception:
            pass

    def _open_output_dir(self) -> None:
        record = self._current_record
        folder = record.output_dir if record else self.out_edit.text().strip()
        try:
            path = normalize_output_path(folder) if folder else None
        except Exception:  # noqa: BLE001
            path = Path(folder) if folder else None
        if path and path.is_dir():
            if not self._open_path(path):
                detail = (f"\n错误：{self._last_open_error}" if self._last_open_error else "")
                QMessageBox.warning(
                    self, "无法自动打开",
                    f"资源管理器未能打开成果目录，请手动打开：\n{path}{detail}")
        else:
            QMessageBox.information(
                self, "目录不存在",
                f"尚未生成成果目录，当前记录没有可打开的成果文件夹。\n{folder or '（未选择输出目录）'}")

    def _open_config_dir(self) -> None:
        path = self.store.path.parent
        try:
            path.mkdir(parents=True, exist_ok=True)
            if not self._open_path(path):
                QMessageBox.warning(self, "无法打开配置目录", f"请手动打开：\n{path}")
        except OSError as exc:
            QMessageBox.warning(self, "无法打开配置目录", f"{path}\n{exc}")

    def _open_report(self) -> None:
        record = self._current_record
        report = self._report_path(record)
        if report is not None:
            if self._open_path(report):
                return
            QMessageBox.warning(self, "无法自动打开", f"请手动打开：\n{report}")
            return
        QMessageBox.information(self, "报告不存在", "尚未生成质检报告。")

    @staticmethod
    def _report_path(record) -> Path | None:
        """新记录在 audit_dir；旧记录的报告仍在成果文件夹内，兼容读取。"""
        if not record:
            return None
        candidates = []
        if getattr(record, "audit_dir", ""):
            candidates.append(Path(record.audit_dir) / "质检报告.md")
        if getattr(record, "output_dir", ""):
            candidates.append(Path(record.output_dir) / "质检报告.md")
        return next((p for p in candidates if p.exists()), None)

    def _open_process_materials(self) -> None:
        record = self._current_record
        if not record:
            QMessageBox.information(self, "尚无过程资料", "请先选择一条已处理的文档。")
            return
        folders: list[Path] = []
        if getattr(record, "audit_dir", ""):
            folders.append(Path(record.audit_dir))
        # 旧版本会把过程资料写进成果文件夹；仍可从这里打开，等待重检迁移。
        old = Path(record.output_dir) if getattr(record, "output_dir", "") else None
        if old is not None and old.is_dir() and any(
                (old / name).is_file() for name in ("质检报告.md", "清洗记录.md", "metadata.json")):
            folders.append(old)
        folder = next((p for p in folders if p.is_dir()), None)
        if folder is None:
            QMessageBox.information(
                self, "尚无过程资料",
                "这次处理没有可打开的过程资料，或过程资料已被清理。\n"
                "可重新质检；成果文件夹内的 MD、原始文件和 images 不受影响。")
            return
        if not self._open_path(folder):
            detail = (f"\n错误：{self._last_open_error}" if self._last_open_error else "")
            QMessageBox.warning(
                self, "无法自动打开",
                f"资源管理器未能打开过程资料目录，请手动打开：\n{folder}{detail}")

    def _open_image_item(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.UserRole)
        if path and Path(path).exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _format_usage_line(self, label: str, summary: dict) -> str:
        calls = int(summary.get("calls") or 0)
        if not calls:
            return f"{label}：0 次 · 0 tokens · 估算 ¥0.0000"
        text = (
            f"{label}：{calls} 次 · 输入 {int(summary.get('prompt_tokens') or 0):,}"
            f"（缓存命中 {int(summary.get('cache_hit_tokens') or 0):,}）"
            f" · 输出 {int(summary.get('completion_tokens') or 0):,}"
            f" · 合计 {int(summary.get('total_tokens') or 0):,} tokens"
            f" · 估算 ¥{float(summary.get('estimated_cny') or 0.0):.4f}"
        )
        unpriced = int(summary.get("unpriced_calls") or 0)
        if unpriced:
            text += f"（另有 {unpriced} 次未知模型调用未计价）"
        return text

    def _refresh_usage_panel(self) -> None:
        """用本地台账刷新 token/费用估算与自设预算状态（不发起网络请求）。"""
        try:
            records = self.usage_ledger.load()
        except Exception:  # noqa: BLE001 - 统计失败不应影响主流程
            records = []
        now = datetime.now(SHANGHAI)
        try:
            daily = summarize(records, "daily", now)
            monthly = summarize(records, "monthly", now)
            total = summarize(records, "total", now)
            deep = dict(self.settings.get("deepseek", {}) or {})
            budget = float(self.budget_spin.value() or 0.0)
            period = str(self.budget_period_combo.currentData() or "monthly")
            warn_ratio = float(deep.get("usage_warn_ratio", 0.8) or 0.8)
            budget_info = budget_status(records, budget, period, now, warn_ratio)
        except Exception:  # noqa: BLE001
            return
        self.usage_summary_label.setText("\n".join((
            self._format_usage_line("今日", daily),
            self._format_usage_line("本月", monthly),
            self._format_usage_line("累计", total),
            "按官方公开价目在本机估算；实际扣费以 DeepSeek 控制台为准。",
        )))
        level = budget_info.get("level", "unset")
        if level == "unset":
            text = ("未设预算：当前只记录用量与估算金额；可在下方设置“平价预算上限”。"
                    "这是本程序自设的费用提醒，不是 DeepSeek 官方等级。")
        else:
            text = (
                f"{budget_info.get('label')}：{budget_info.get('period_label')}自设预算 "
                f"¥{float(budget_info.get('budget_cny') or 0):.2f}，已估算 "
                f"¥{float(budget_info.get('spent_cny') or 0):.4f}"
                f"（{float(budget_info.get('ratio') or 0) * 100:.1f}%），剩余 "
                f"¥{float(budget_info.get('remaining_cny') or 0):.2f}。"
                "超出后程序只提示，不自动停止调用。"
            )
            if int(budget_info.get("unpriced_calls") or 0):
                text += " 有未知模型调用未能估算，实际余额可能更低。"
        colors = {"normal": "#15803d", "near": "#b45309",
                  "reached": "#b91c1c", "unset": "#64748b"}
        self.usage_budget_label.setStyleSheet(
            f"color:{colors.get(level, '#64748b')}; font-weight:600;")
        self.usage_budget_label.setText(text)
        badge = (
            f"DeepSeek 今日 ¥{float(daily.get('estimated_cny') or 0.0):.4f} · "
            f"{budget_info.get('short_label', '未设预算')}"
        )
        if int(daily.get("unpriced_calls") or 0):
            badge += f" · {int(daily.get('unpriced_calls') or 0)} 次未计价"
        self.usage_badge.setText(badge)
        self.usage_badge.setToolTip(
            "本地用量台账：" + str(self.usage_ledger.path)
            + "\n费用按 DeepSeek 公开价目估算（价目日期 " + PRICE_AS_OF + "），"
            "非官方账单；设置页可查看明细、预算状态和官方余额。"
        )

    def _on_budget_widgets_changed(self, *_args) -> None:
        self._refresh_usage_panel()

    def _refresh_balance(self) -> None:
        if self.offline_check.isChecked():
            self.balance_label.setText("余额：完全离线模式不联网查询")
            return
        config = dict(self.settings.get("deepseek", {}) or {})
        client = DeepSeekClient(config, credential=CredentialStore())
        if not client.configured():
            self.balance_label.setText("余额：未配置 DeepSeek API Key")
            return
        self.btn_refresh_balance.setEnabled(False)
        self.balance_label.setText("余额：正在查询 DeepSeek 官方接口…")
        self.statusBar().showMessage("正在查询 DeepSeek 官方余额…", 5000)
        self._run_task(client.fetch_balance, self._show_balance, self._balance_failed)

    def _show_balance(self, payload) -> None:
        self.btn_refresh_balance.setEnabled(True)
        try:
            text = format_balance(payload)
        except Exception as exc:  # noqa: BLE001
            self._balance_failed(str(exc))
            return
        self.balance_label.setText(text)
        self.balance_label.setToolTip(
            "来自 DeepSeek 官方 GET /user/balance（只返回当前余额，不提供历史账单）。"
            "以 DeepSeek 控制台为准。")
        self.statusBar().showMessage("已查询 DeepSeek 官方余额", 5000)

    def _balance_failed(self, message: str) -> None:
        self.btn_refresh_balance.setEnabled(True)
        message = redact_secrets(str(message))
        self.balance_label.setText("余额查询失败：" + message)
        self.statusBar().showMessage("DeepSeek 余额查询失败", 6000)

    def _open_usage_ledger(self) -> None:
        path = self.usage_ledger.path
        if not path.exists():
            QMessageBox.information(
                self, "尚无用量记录",
                "尚无 DeepSeek 用量记录。完成至少一次在线调用后，程序会在本机保存：\n"
                + str(path) + "\n\n台账只记录调用用途、模型、token 和估算费用，不保存正文或密钥。")
            return
        if not self._open_path(path):
            QMessageBox.information(self, "用量台账", f"请手动打开：\n{path}")

    # ------------------------------------------------------------------
    def _provider_changed(self, *_args) -> None:
        self._refresh_provider_state()
        self._refresh_key_status()
        self._refresh_qwen_status()

    def _refresh_provider_state(self) -> None:
        """只启用当前辅助模型的输入；模型地址与参数仍可保留供切换回来。"""
        local_qwen = str(self.llm_provider_combo.currentData() or "deepseek") == "local_qwen"
        for widget in (self.key_edit, self.btn_save_key, self.btn_test_api):
            widget.setEnabled(not local_qwen)
        for widget in (self.qwen_base_edit, self.qwen_model_edit,
                       self.qwen_max_tokens_spin, self.qwen_timeout_spin,
                       self.qwen_context_spin, self.qwen_thinking_check,
                       self.qwen_key_edit, self.btn_save_qwen_key, self.btn_test_qwen):
            widget.setEnabled(local_qwen)
        provider_name = "本地/内网千问（OpenAI 兼容）" if local_qwen else "DeepSeek 官方 API"
        self.offline_hint.setText(
            "在线模式（默认）：未勾选“完全离线”时，程序自动把解析后的文本片段"
            "（分类/元数据样本、关键词分块）发送给当前所选辅助模型：" + provider_name +
            "；公开 Word/PDF 均自动送交设置页所选的 MinerU 解析服务。"
            "均不再逐文件弹窗确认。勾选“完全离线”后全部远程/服务调用停止。")

    def _refresh_qwen_status(self) -> None:
        client = QwenClient(self._qwen_ui_config(), credential=QwenCredentialStore())
        info = f"{self.qwen_base_edit.text().strip()} · {self.qwen_model_edit.text().strip()}"
        selected = str(self.llm_provider_combo.currentData() or "") == "local_qwen"
        if not client.configured():
            self.qwen_status_label.setText(
                "地址无效：需要 http:// 或 https:// 开头的完整地址（辅助模型：" + info + "）")
            self.qwen_status_label.setStyleSheet("color:#a15c00;")
            return
        try:
            has_key = bool(client.api_key())
        except Exception:  # noqa: BLE001 - 凭据库状态不能阻断设置页
            has_key = False
        key_text = "已配置可选 Key（不回显）" if has_key else "未配置 Key；本地服务通常无需鉴权"
        prefix = "当前使用本地千问：" if selected else "未选用（切到本地千问并保存后生效）："
        self.qwen_status_label.setText(prefix + info + "；" + key_text)
        self.qwen_status_label.setStyleSheet("color:#1a7f37;" if selected else "color:#666;")

    def _refresh_key_status(self) -> None:
        """显示 DeepSeek Key 是否已配置，避免用户误以为在线已生效。"""
        configured = False
        try:
            configured = DeepSeekClient(
                dict(self.settings.get("deepseek", {}) or {}),
                credential=CredentialStore()).configured()
        except Exception:  # noqa: BLE001 - 状态展示不应阻断界面
            configured = False
        inactive = str(self.llm_provider_combo.currentData() or "") != "deepseek"
        if inactive:
            kept = "已保存的 DeepSeek Key 保留（不回显）" if configured else "DeepSeek Key 未配置不影响当前模型"
            offline = "；当前勾选了“完全离线”，不会调用任何模型" if self.offline_check.isChecked() else ""
            self.key_status_label.setText(
                "未选用：当前辅助模型为本地/内网千问；" + kept + offline)
            self.key_status_label.setStyleSheet("color:#666;")
            return
        if configured and self.offline_check.isChecked():
            self.key_status_label.setText(
                "已保存 Key，但当前勾选了“完全离线”：不会调用 DeepSeek；取消勾选后自动生效")
            self.key_status_label.setStyleSheet("color:#b54708;")
        elif configured:
            self.key_status_label.setText(
                "已配置：未勾选“完全离线”时将自动调用 DeepSeek（不再逐文件确认）")
            self.key_status_label.setStyleSheet("color:#1a7f37;")
        else:
            self.key_status_label.setText(
                "未配置：关键词将使用本地规则；请在上方保存 DeepSeek API Key")
            self.key_status_label.setStyleSheet("color:#b54708;")

    def _save_key(self) -> None:
        value = self.key_edit.text().strip()
        if not value:
            QMessageBox.information(self, "未输入", "请在输入框中填写 API Key。")
            return
        try:
            CredentialStore().set(value)
            self.key_edit.clear()
            self._refresh_key_status()
            self.statusBar().showMessage("密钥已保存（系统凭据库/DPAPI），不会写入配置文件", 6000)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))

    def _test_api(self) -> None:
        if str(self.llm_provider_combo.currentData() or "") == "local_qwen":
            self._test_qwen()
            return
        config = dict(self.settings.get("deepseek", {}) or {})
        client = DeepSeekClient(config, credential=CredentialStore())

        def job():
            return client.test_connection()

        self.statusBar().showMessage("正在测试 DeepSeek 连接…")
        self._run_task(job, self._show_api_result)

    def _show_api_result(self, result) -> None:
        ok, message = result if isinstance(result, tuple) else (False, str(result))
        QMessageBox.information(self, "模型连接", message)

    def _save_qwen_key(self) -> None:
        value = self.qwen_key_edit.text().strip()
        if not value:
            QMessageBox.information(self, "未输入", "本地千问通常不需要 API Key；如服务启用鉴权，请先填写。")
            return
        try:
            QwenCredentialStore().set(value)
            self.qwen_key_edit.clear()
            self._refresh_qwen_status()
            self.statusBar().showMessage(
                "本地千问可选 Key 已保存（系统凭据库/DPAPI），不会写入配置或日志", 6000)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))

    def _test_qwen(self) -> None:
        client = QwenClient(self._qwen_ui_config(), credential=QwenCredentialStore())

        def job():
            return client.test_connection()

        self.statusBar().showMessage("正在测试本地千问连接…")
        self._run_task(job, self._show_qwen_result)

    def _show_qwen_result(self, result) -> None:
        ok, message = result if isinstance(result, tuple) else (False, str(result))
        QMessageBox.information(self, "本地千问连接", message)

    def _cloud_adapter(self) -> MinerUCloudAdapter | LocalMinerUAdapter:
        config = dict(self.settings.get("mineru", {}) or {})
        service = str(self.mineru_service_combo.currentData() or config.get("service") or "official")
        config["service"] = service
        local = dict(config.get("local", {}) or {})
        local["base_url"] = self.local_mineru_base_edit.text().strip()
        config["local"] = local
        cloud = dict(config.get("cloud", {}) or {})
        cloud.update({
            "model_version": self.cloud_model_combo.currentData() or cloud.get("model_version", "vlm"),
            "language": self.cloud_lang_combo.currentData() or cloud.get("language", "ch"),
            "page_ranges": self.cloud_pages_edit.text().strip(),
            "is_ocr": self.cloud_ocr_check.isChecked(),
            "enable_formula": self.cloud_formula_check.isChecked(),
            "enable_table": self.cloud_table_check.isChecked(),
        })
        config["cloud"] = cloud
        if service in ("local_http", "local"):
            return LocalMinerUAdapter(config)
        return MinerUCloudAdapter(config)

    def _refresh_cloud_status(self) -> None:
        try:
            adapter = self._cloud_adapter()
            status = adapter.detect(refresh=True)
        except Exception as exc:  # noqa: BLE001
            self.cloud_status_label.setText(f"配置检测失败：{exc}")
            return
        if status.configured:
            if isinstance(adapter, LocalMinerUAdapter):
                self.cloud_status_label.setText(
                    "本地 HTTP 服务地址已填写（无需 Token）。点“检测配置”会实际探测服务；"
                    "转换时会自动选择 v1 或旧版 /tasks 接口。")
                self.cloud_status_label.setStyleSheet("color:#1a7f37;")
                return
            self.cloud_status_label.setText(
                f"已配置：Token 来源 {status.token_source}，模型 {status.model_version}")
            self.cloud_status_label.setStyleSheet("color:#1a7f37;")
            return
        self.cloud_status_label.setText(status.message or "未配置")
        self.cloud_status_label.setStyleSheet("color:#a15c00;")

    def _save_cloud_token(self) -> None:
        value = self.cloud_token_edit.text().strip()
        if not value:
            QMessageBox.information(self, "未输入", "请填写 MinerU 精准解析 API Token。")
            return
        try:
            MinerUCredentialStore().set(value)
            self.cloud_token_edit.clear()
            self._refresh_cloud_status()
            self.statusBar().showMessage(
                "MinerU Token 已保存到系统凭据库/DPAPI，不写入配置文件", 6000)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "保存失败", str(exc))

    def _check_cloud_config(self) -> None:
        adapter = self._cloud_adapter()
        if isinstance(adapter, LocalMinerUAdapter):
            self.statusBar().showMessage("正在探测本地 MinerU 服务（不提交文档）…")
            self._run_task(adapter.probe_service, self._show_local_mineru_probe)
            return
        status = adapter.detect(refresh=True)
        QMessageBox.information(
            self, "MinerU 云端配置",
            f"{status.message}\n\n本检测只验证本地配置与 Token 是否存在，不发送网络请求；"
            "实际转换时会调用 MinerU 精准解析 API。")

    def _show_local_mineru_probe(self, result) -> None:
        ok, message = result if isinstance(result, tuple) else (False, str(result))
        QMessageBox.information(
            self, "MinerU 本地 HTTP 服务",
            str(message) + "\n\n本检测只访问服务健康/协议入口，不提交任何文档内容。")

    def _detect_mineru_async(self) -> None:
        config = dict(self.settings.get("mineru", {}) or {})
        adapter = MinerUAdapter(config)

        def job():
            status = adapter.detect()
            if status.installed:
                return f"已安装：{status.kind} {status.version}（{status.executable}）"
            return f"未检测到 MinerU：{status.message or '请先安装 mineru 或 mineru-kit'}"

        self._run_task(
            job,
            lambda text: self.mineru_label.setText(str(text)),
            on_error=lambda msg: self.mineru_label.setText("检测失败：" + msg),
        )

    def _clean_logs(self) -> None:
        if QMessageBox.question(
                self, "清理日志", "将删除本程序的日志文件，是否继续？") != QMessageBox.Yes:
            return
        removed = 0
        for folder in (default_config_dir() / "logs",):
            if not folder.exists():
                continue
            shutil.rmtree(folder, ignore_errors=True)
            removed += 1
        self.statusBar().showMessage(f"已清理日志目录 {removed} 个", 5000)

    def _clean_tasks(self) -> None:
        out = Path(self.out_edit.text().strip() or ".")
        targets = []
        process_root = default_process_dir()
        if process_root.exists():
            targets.append(process_root)
        # 旧版默认路径：一并清理，避免历史缓存/台账残留在输出目录中。
        for legacy in (out / ".docclean_work", out / ".docclean_cache"):
            if legacy.exists():
                targets.append(legacy)
        if not targets:
            self.statusBar().showMessage("没有可清理的批次过程资料", 5000)
            return
        listed = "\n".join(str(p) for p in targets)
        if QMessageBox.question(
                self, "清理任务缓存",
                "将删除本程序保存的批次过程资料（转换缓存、断点台账、质检/清洗记录、"
                "转换日志、待复核索引等）：\n" + listed +
                "\n\n不会删除已生成的成果文件夹（清洗 MD、原始文件、images）或原文件。是否继续？"
        ) != QMessageBox.Yes:
            return
        for target in targets:
            shutil.rmtree(target, ignore_errors=True)
        self.statusBar().showMessage("任务缓存已清理", 5000)

    def _run_task(self, job, on_done, on_error=None) -> None:
        thread = TaskThread(job, self)
        thread.done.connect(on_done)
        thread.failed.connect(
            on_error or (lambda msg: QMessageBox.warning(self, "任务失败", msg)))
        thread.finished.connect(
            lambda: self._tasks.remove(thread) if thread in self._tasks else None)
        self._tasks.append(thread)
        thread.start()

    def closeEvent(self, event) -> None:
        """关闭窗口前停止后台线程，避免 QThread 被销毁时仍在运行。"""
        busy = bool(self.worker and self.worker.isRunning()) or any(
            t.isRunning() for t in self._tasks)
        if busy:
            answer = QMessageBox.question(
                self, "任务仍在进行",
                "后台仍有转换/质检任务在运行。\n关闭窗口将请求取消当前批次，"
                "并等待当前步骤结束。是否关闭？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            if not self.worker.wait(15000):
                QMessageBox.warning(
                    self, "仍在结束任务",
                    "当前步骤尚未结束（可能正在等待 MinerU 或网络超时）。\n"
                    "请稍候再关闭窗口，已完成文件不会丢失。")
                event.ignore()
                return
        for thread in list(self._tasks):
            if thread.isRunning() and not thread.wait(5000):
                QMessageBox.warning(
                    self, "后台操作未结束",
                    "重新质检或连接测试仍在进行，请稍候再关闭窗口。")
                event.ignore()
                return
        event.accept()
