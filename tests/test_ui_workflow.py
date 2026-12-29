"""清洗对照工作流：队列、锚点定位、Markdown 编辑保存、语法着色与打开成果目录。"""

from __future__ import annotations

import gc
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def window(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DOCCLEAN_CONFIG_DIR", str(tmp_path / "config"))
    from PySide6.QtWidgets import QApplication

    from docclean.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    w = MainWindow()
    w.resize(1440, 900)
    w.show()
    app.processEvents()
    try:
        yield w
    finally:
        w.close()
        w.deleteLater()
        app.processEvents()
        gc.collect()


def _record(tmp_path: Path, doc_id: str, name: str, *, cleaned: str, raw: str = "原文草稿。"):
    from docclean.models import DocumentRecord

    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    return DocumentRecord(
        doc_id=doc_id,
        source_path=str(tmp_path / name),
        original_name=name,
        suffix=Path(name).suffix,
        category="standard",
        security=1,
        title="测试规程",
        status="需人工复核",
        base_name="TD811-1-20250101-测试规程",
        raw_markdown=raw,
        cleaned_markdown=cleaned,
        output_dir=str(out),
    )


def test_queue_columns_checkboxes_and_removal(tmp_path, monkeypatch, window):
    from PySide6.QtCore import Qt, QCoreApplication
    from PySide6.QtWidgets import QHeaderView, QMessageBox

    import docclean.ui.main_window as mw

    app = QCoreApplication.instance()
    paths = [tmp_path / name for name in ("a.txt", "b.txt", "c.txt")]
    for path in paths:
        path.write_text("正文", encoding="utf-8")
    window._add_inputs([str(p) for p in paths])
    app.processEvents()

    assert window.queue.columnCount() == 5
    assert [window.queue.horizontalHeaderItem(c).text() for c in range(5)] == [
        "选", "文件", "类别", "密级", "状态"]
    header = window.queue.horizontalHeader()
    assert header.sectionResizeMode(1) == QHeaderView.ResizeMode.Interactive
    assert window.queue.columnWidth(1) >= 300
    window.queue.setColumnWidth(1, 420)
    assert window.queue.columnWidth(1) == 420
    assert window.queue.item(0, 1).toolTip() == str(paths[0])
    assert window.queue.item(0, 1).data(Qt.ItemDataRole.UserRole) == str(paths[0])
    assert window._md_highlighter.document() is window.cleaned_view.document()

    assert window._checked_rows() == []
    window.btn_check_all.click()
    app.processEvents()
    assert window._checked_rows() == [0, 1, 2]
    assert window.queue_summary_label.text() == "共 3 项 · 已勾选 3"
    assert window.btn_check_all.text() == "取消全选"
    window.btn_check_all.click()
    app.processEvents()
    assert window._checked_rows() == []
    assert window.btn_check_all.text() == "全选"

    window.queue.item(0, 0).setCheckState(Qt.CheckState.Checked)
    window.queue.item(2, 0).setCheckState(Qt.CheckState.Checked)
    app.processEvents()
    assert window._checked_rows() == [0, 2]
    assert window.queue_summary_label.text() == "共 3 项 · 已勾选 2"

    window._batch_busy = True
    window._update_queue_controls()
    assert not window.btn_remove_checked.isEnabled()
    assert not window.btn_check_all.isEnabled()
    assert not window.btn_clear.isEnabled()
    window._toggle_all_checked()
    assert window._checked_rows() == [0, 2]
    window._batch_busy = False
    window._update_queue_controls()
    assert window.btn_remove_checked.isEnabled()

    recs = [_record(tmp_path, str(i), paths[i].name, cleaned=f"第{i}份清洗正文。")
            for i in range(3)]
    window.records = {i: rec for i, rec in enumerate(recs)}
    window.queue.selectRow(1)
    app.processEvents()
    assert window._current_record is recs[1]

    asked = []
    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *args, **kwargs: (asked.append(args[2]), QMessageBox.Yes)[1])
    window.btn_remove_checked.click()
    app.processEvents()
    assert asked and "已生成的成果文件不会删除" in asked[0]
    assert window.queue.rowCount() == 1
    assert window.pending_inputs == [str(paths[1])]
    assert list(window.records) == [0] and window.records[0] is recs[1]
    assert window._current_record is recs[1]
    assert all(p.exists() for p in paths)  # 只移出队列，不删除源文件。
    assert window.queue_summary_label.text() == "共 1 项 · 已勾选 0"
    assert "已从队列移除 2 个文件" in window.statusBar().currentMessage()

    warnings = []
    monkeypatch.setattr(mw.QMessageBox, "information",
                        lambda *args, **kwargs: warnings.append(args[2]))
    window._batch_busy = True
    window._clear_queue()
    assert window.queue.rowCount() == 1  # 批次忙时清空按钮也不可用。
    assert warnings and "请先取消当前批次" in warnings[-1]
    window._batch_busy = False
    window._clear_queue()
    app.processEvents()
    assert window.queue.rowCount() == 0
    assert window.records == {} and window.pending_inputs == []
    assert window._current_record is None
    assert window.btn_edit_md.isEnabled() is False
    assert window.queue_summary_label.text() == "共 0 项 · 已勾选 0"


def test_cleaned_markdown_cursor_scrolls_preview_to_anchor(tmp_path, window):
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtGui import QTextCursor

    app = QCoreApplication.instance()
    lines: list[str] = []
    for i in range(1, 9):
        lines += [f"## 第{i}节 测试主题", f"**测试主题{i}**",
                  f"第{i}节正文，用来检查点击 Markdown 后预览定位是否联动。", ""]
    markdown = "\n".join(lines).rstrip() + "\n"
    window.tabs.setCurrentIndex(1)
    window._load_record(_record(tmp_path, "1", "定位.txt", cleaned=markdown, raw=markdown))
    app.processEvents()

    anchors = window._md_anchor_lines
    assert len(anchors) >= 16
    assert anchors == sorted(set(anchors))
    assert anchors[0] == 1
    assert window.cleaned_view.isReadOnly()

    calls = []
    window.preview.scrollToAnchor = lambda anchor: calls.append(anchor)
    window._scroll_preview_to_line(anchors[-1] + 1000)
    assert calls[-1] == f"mdline-{anchors[-1]}"
    window._scroll_preview_to_line(0)
    assert calls[-1] == f"mdline-{anchors[0]}"
    for before, after in zip(anchors, anchors[1:]):
        if after - before > 1:
            window._scroll_preview_to_line(after - 1)
            assert calls[-1] == f"mdline-{before}"
            break

    calls.clear()
    target = anchors[len(anchors) // 2]
    block = window.cleaned_view.document().findBlockByNumber(target - 1)
    window.cleaned_view.setTextCursor(QTextCursor(block))
    app.processEvents()
    assert f"mdline-{target}" in calls


def test_markdown_editor_preview_and_save(tmp_path, monkeypatch, window):
    from PySide6.QtCore import QCoreApplication

    import docclean.ui.main_window as mw

    app = QCoreApplication.instance()
    old_md = "# 标题\n**原关键词**\n旧正文只在原文中。\n"
    new_md = "# 标题\n**原关键词**\n实时预览的新正文。\n"
    record = _record(tmp_path, "1", "编辑.txt", cleaned=old_md)
    window._load_record(record)
    app.processEvents()
    assert window.cleaned_view.isReadOnly()
    assert window.btn_edit_md.isEnabled() and not window.btn_save_md.isEnabled()
    assert window.btn_edit_md.objectName() == "editMdButton"
    assert window.btn_save_md.objectName() == "saveMdButton"

    window.btn_edit_md.click()
    app.processEvents()
    assert not window.cleaned_view.isReadOnly()
    assert window.btn_edit_md.text() == "退出编辑"
    assert not window.btn_save_md.isEnabled()
    window.cleaned_view.setPlainText(new_md)
    app.processEvents()
    assert window._dirty_markdown is True
    assert window.btn_save_md.isEnabled()
    assert window.btn_save_md.text() == "保存修改 *"
    assert window._preview_timer.isActive()
    window._preview_timer.stop()
    window._refresh_live_preview()
    app.processEvents()
    shown = window.preview.toPlainText()
    assert "实时预览的新正文" in shown
    assert "旧正文只在原文中" not in shown

    state = {}
    captured = {}

    def fake_revalidate(rec, settings, *, cleaned_override=None, note=""):
        captured.update(record=rec, settings=settings, text=cleaned_override, note=note)
        rec.cleaned_markdown = cleaned_override
        rec.status = "需人工复核"
        return SimpleNamespace(status="需人工复核")

    monkeypatch.setattr(mw, "revalidate_record", fake_revalidate)

    def run_now(_self, job, on_done, on_error=None):
        state.update(save_enabled=window.btn_save_md.isEnabled(),
                     edit_enabled=window.btn_edit_md.isEnabled(),
                     save_text=window.btn_save_md.text())
        try:
            on_done(job())
        except Exception as exc:  # pragma: no cover - 失败路径由另一个测试覆盖
            if on_error is None:
                raise
            on_error(str(exc))

    window._run_task = run_now.__get__(window, type(window))
    window.btn_save_md.click()
    app.processEvents()
    assert captured["record"] is record
    assert captured["text"] == new_md
    assert captured["note"] == "已保存 Markdown 修改"
    assert isinstance(captured["settings"], dict)
    assert state == {"save_enabled": False, "edit_enabled": False, "save_text": "正在保存…"}
    assert record.cleaned_markdown == new_md
    assert window._editing_markdown is False and window._dirty_markdown is False
    assert window.cleaned_view.isReadOnly()
    assert window.cleaned_view.toPlainText() == new_md
    assert window.btn_edit_md.isEnabled() and window.btn_edit_md.text() == "编辑 Markdown"
    assert not window.btn_save_md.isEnabled() and window.btn_save_md.text() == "保存修改"
    assert "实时预览的新正文" in window.preview.toPlainText()
    assert "已保存 Markdown 修改；结论：需人工复核" in window.statusBar().currentMessage()
    assert not window._preview_timer.isActive()


def test_markdown_highlighter_colors_without_changing_text():
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QTextDocument
    from PySide6.QtWidgets import QApplication

    from docclean.ui.markdown_highlighter import MarkdownHighlighter

    app = QApplication.instance() or QApplication([])
    text = (
        "# 一级标题\n## 二级标题\n### 三级标题\n#### 四级标题\n"
        "**测试关键词**\n"
        "![图1 观测示意图](images/文档-图1.jpg)\n"
        "参见[外部资料](https://example.invalid/doc)\n"
        "公式 $a^2+b^2=c^2$ 结束\n"
        "- 列表项\n"
        "> 引用内容\n"
        "| 列 | 值 |\n|---|---|\n| 甲 | 1 |\n"
    )
    doc = QTextDocument()
    doc.setPlainText(text)
    highlighter = MarkdownHighlighter(doc)
    highlighter.rehighlight()
    app.processEvents()

    def colors(line: int) -> set[str]:
        block = doc.findBlockByNumber(line)
        return {fmt.format.foreground().color().name()
                for fmt in block.layout().formats()
                if fmt.format.foreground().style().name != "NoBrush"}

    C = MarkdownHighlighter.COLORS
    assert C["heading1"] in colors(0)
    assert C["heading2"] in colors(1)
    assert C["heading3"] in colors(2)
    assert C["heading4"] in colors(3)
    assert C["keyword"] in colors(4)
    assert C["image"] in colors(5)
    assert C["link"] in colors(6)
    assert C["math"] in colors(7)
    assert C["list"] in colors(8)
    assert C["quote"] in colors(9)
    assert C["heading1"] != C["heading2"] != C["keyword"] != C["image"] != C["link"]
    assert doc.toPlainText() == text


def test_open_output_dir_prefers_shell_then_explorer_and_reports_failure(tmp_path, monkeypatch, window):
    import docclean.ui.main_window as mw

    if os.name != "nt":
        pytest.skip("Windows explorer.exe 路径")
    out = tmp_path / "open-results"
    out.mkdir()
    window._current_record = None
    window.out_edit.setText(str(out))
    expected = os.path.normpath(str(out.resolve()))
    warnings = []
    monkeypatch.setattr(mw.QMessageBox, "warning",
                        lambda *args, **kwargs: warnings.append(args))
    shell_paths = []
    monkeypatch.setattr(mw.os, "startfile", lambda target: shell_paths.append(target), raising=False)
    window._open_output_dir()
    assert shell_paths == [expected]
    assert warnings == []

    def no_shell(_target):
        raise OSError("Shell 打开失败")
    monkeypatch.setattr(mw.os, "startfile", no_shell)

    opened = []
    def fake_popen(args, **kwargs):
        opened.append((args, kwargs))
        return object()
    monkeypatch.setattr(mw.subprocess, "Popen", fake_popen)
    window._open_output_dir()
    assert opened and opened[0][0] == ["explorer.exe", expected]
    assert opened[0][1].get("close_fds") is True
    assert warnings == []

    def no_explorer(*args, **kwargs):
        raise OSError("Explorer 访问被拒绝")

    monkeypatch.setattr(mw.subprocess, "Popen", no_explorer)

    class FakeDesktop:
        @staticmethod
        def openUrl(_url):
            return False

    monkeypatch.setattr(mw, "QDesktopServices", FakeDesktop)
    window._open_output_dir()
    assert warnings and warnings[-1][1] == "无法自动打开"
    detail = warnings[-1][2]
    assert "请手动打开" in detail and "错误：" in detail
    assert "Explorer 访问被拒绝" in detail
    assert "Shell 打开失败" in detail
    assert "openUrl 返回 False" in detail
    assert "explorer.exe" in window._last_open_error
    assert "os.startfile" in window._last_open_error

def test_start_batch_normalizes_relative_output_dir_and_rejects_file(tmp_path, monkeypatch, window, sample_docx):
    """界面输入相对/带空格的外置目录时，传给任务的应是真实绝对路径。"""
    import shutil
    import uuid
    import docclean.ui.main_window as mw

    root = Path(__file__).resolve().parents[1]
    # 本 DSH 会话的 Python 子进程只能写工作区；这里验证纯相对路径的解析。
    # 系统真实外部目录的“选取→试写”在 test_external_output_dir.py 覆盖。
    previous_cwd = Path.cwd()
    temp_root = tmp_path / "工作根"
    temp_root.mkdir()
    out = temp_root / "相对 输出 目录"
    monkeypatch.chdir(temp_root)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    captured = {}

    class Signal:
        def connect(self, *args, **kwargs):
            pass

    class FakeWorker:
        def __init__(self, settings, options):
            captured["output_dir"] = options.output_dir
            self.event = Signal()
            self.completed = Signal()
            self.failed = Signal()
        def start(self):
            captured["started"] = True
        def isRunning(self):
            return False

    monkeypatch.setattr(mw, "BatchWorker", FakeWorker)
    window.offline_check.setChecked(True)
    window.cloud_check.setChecked(False)
    window.agent_check.setChecked(False)
    window.pending_inputs = [str(sample_docx)]
    window.out_edit.setText("相对 输出 目录")
    try:
        window._start_batch()
        assert captured.get("started") is True
        assert captured["output_dir"] == str(out.resolve())
        assert window.out_edit.text() == str(out.resolve())
        assert window.settings.get("general.output_dir") == str(out.resolve())
        assert out.is_dir()
        assert not list(out.glob(".docclean-write-test-*"))
        window._on_batch_done(SimpleNamespace(batch_id="fake"))

        # 输出目录是已有文件时应就地报错，不启动任务。
        notdir = tmp_path / "输出是文件.txt"
        notdir.write_text("保留", encoding="utf-8")
        warnings = []
        monkeypatch.setattr(mw.QMessageBox, "warning",
                            lambda *args, **kwargs: warnings.append(args))
        captured.clear()
        window.out_edit.setText(str(notdir))
        window._start_batch()
        assert captured == {} and not window._batch_busy
        assert warnings and warnings[-1][1] == "输出目录不可写"
        assert "不是文件夹" in warnings[-1][2] and "项目目录内" in warnings[-1][2]
    finally:
        window._batch_busy = False
        window.worker = None
        os.chdir(previous_cwd)




def test_start_batch_blocks_when_cloud_enabled_and_mineru_token_missing(
        tmp_path, monkeypatch, window, sample_docx):
    """云端开关开启但 Token 未配置：Word 也应阻止开始并提示，不悄悄走本地。"""
    import docclean.ui.main_window as mw

    class NotConfiguredCloud:
        def detect(self, **kwargs):
            return SimpleNamespace(configured=False, message="未配置 MinerU Token")

    warnings: list[tuple] = []
    monkeypatch.setattr(window, "_cloud_adapter", lambda: NotConfiguredCloud())
    monkeypatch.setattr(mw.QMessageBox, "warning",
                        lambda *args, **kwargs: warnings.append(args))

    def must_not_start(*args, **kwargs):
        raise AssertionError("缺少 MinerU Token 时不应启动 BatchWorker")

    monkeypatch.setattr(mw, "BatchWorker", must_not_start)
    window.offline_check.setChecked(False)
    window.cloud_check.setChecked(True)
    window.agent_check.setChecked(False)
    window.sec_combo.setCurrentIndex(window.sec_combo.findData(1))
    window.pending_inputs = [str(sample_docx)]
    out = tmp_path / "out"
    window.out_edit.setText(str(out))
    try:
        window._start_batch()
        assert warnings and warnings[-1][1] == "MinerU 云端未配置"
        message = warnings[-1][2]
        assert "Word 和 PDF" in message and "不会静默改用本地转换" in message
        assert not window._batch_busy and window.worker is None
        assert window.btn_start.isEnabled()
        assert any("已阻止开始" in line for line in window.log_view.toPlainText().splitlines())
    finally:
        window._batch_busy = False
        window.worker = None


def test_report_and_process_materials_prefer_audit_dir_with_legacy_fallback(tmp_path, monkeypatch, window):
    import docclean.ui.main_window as mw

    audit = tmp_path / "process" / "audit"
    audit.mkdir(parents=True)
    report = audit / "质检报告.md"
    report.write_text("# 新报告\n", encoding="utf-8")
    legacy = tmp_path / "legacy-result"
    legacy.mkdir()
    (legacy / "质检报告.md").write_text("# 旧报告\n", encoding="utf-8")
    rec = SimpleNamespace(audit_dir=str(audit), output_dir=str(legacy))
    window._current_record = rec
    assert window._report_path(rec) == report
    assert window.btn_materials.text() == "打开过程资料"
    assert "不放入" in window.btn_materials.toolTip()

    calls = []
    monkeypatch.setattr(window, "_open_path", lambda target: calls.append(Path(target)) or True)
    window._open_report()
    assert calls == [report]
    window._open_process_materials()
    assert calls[-1] == audit

    # 升级前的旧成果把报告放 output_dir，仍能从这两个入口读取。
    report.unlink()
    audit.rmdir()
    window._open_report()
    assert calls[-1] == legacy / "质检报告.md"
    window._open_process_materials()
    assert calls[-1] == legacy

    infos = []
    monkeypatch.setattr(mw.QMessageBox, "information", lambda *args, **kwargs: infos.append(args))
    window._current_record = SimpleNamespace(audit_dir=str(tmp_path / "missing"), output_dir=str(tmp_path / "empty"))
    window._open_report()
    window._open_process_materials()
    assert len(infos) == 2


def test_clean_tasks_removes_process_and_legacy_cache_but_never_deliverables(tmp_path, monkeypatch, window):
    import docclean.ui.main_window as mw
    from PySide6.QtWidgets import QMessageBox

    process = tmp_path / "appdata" / "process"
    (process / "work" / "b1" / "audit").mkdir(parents=True)
    (process / "work" / "b1" / "audit" / "质检报告.md").write_text("audit", encoding="utf-8")
    (process / "cache").mkdir()
    (process / "cache" / "item.bin").write_bytes(b"cache")
    out = tmp_path / "out"
    legacy_work = out / ".docclean_work"; legacy_work.mkdir(parents=True)
    (legacy_work / "old.json").write_text("{}", encoding="utf-8")
    legacy_cache = out / ".docclean_cache"; legacy_cache.mkdir()
    (legacy_cache / "old.bin").write_bytes(b"old")
    deliverable = out / "TD112-1-20250101-保留成果"
    (deliverable / "images").mkdir(parents=True)
    (deliverable / "保留.md").write_text("# 保留成果\n", encoding="utf-8")
    monkeypatch.setattr(mw, "default_process_dir", lambda: process)
    window.out_edit.setText(str(out))
    prompts = []
    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *args, **kwargs: prompts.append(args) or QMessageBox.No)
    window._clean_tasks()
    assert prompts and "不会删除" in prompts[0][2] and "成果文件夹" in prompts[0][2]
    assert process.exists() and legacy_work.exists() and legacy_cache.exists()
    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *args, **kwargs: QMessageBox.Yes)
    window._clean_tasks()
    assert not process.exists() and not legacy_work.exists() and not legacy_cache.exists()
    assert (deliverable / "保留.md").is_file() and (deliverable / "images").is_dir()


def test_provider_controls_persist_selected_local_qwen_and_http_mineru(window):
    """Switching providers changes input state and is saved to settings without secrets."""
    from PySide6.QtCore import QCoreApplication

    assert window.llm_provider_combo.currentData() == "deepseek"
    assert window.mineru_service_combo.currentData() == "official"
    assert window.qwen_base_edit.text().startswith("http://127.0.0.1:")
    assert window.local_mineru_base_edit.text().startswith("http://127.0.0.1:")
    assert window.qwen_base_edit.isEnabled() is False
    assert window.key_edit.isEnabled() is True

    window.llm_provider_combo.setCurrentIndex(
        window.llm_provider_combo.findData("local_qwen"))
    window.mineru_service_combo.setCurrentIndex(
        window.mineru_service_combo.findData("local_http"))
    window.qwen_base_edit.setText("http://127.0.0.1:18011/v1")
    window.qwen_model_edit.setText("qwen-unit-test")
    window.local_mineru_base_edit.setText("http://127.0.0.1:18093")
    QCoreApplication.processEvents()
    assert window.qwen_base_edit.isEnabled() is True
    assert window.key_edit.isEnabled() is False
    assert "当前使用本地千问" in window.qwen_status_label.text()
    # A disabled DeepSeek key box must not warn that the selected local Qwen needs a DeepSeek key.
    assert "本地/内网千问（OpenAI 兼容）" in window.offline_hint.text()
    assert "发送给 DeepSeek" not in window.offline_hint.text()
    assert "未选用" in window.key_status_label.text()
    assert "请在上方保存 DeepSeek API Key" not in window.key_status_label.text()

    window.llm_provider_combo.setCurrentIndex(window.llm_provider_combo.findData("deepseek"))
    QCoreApplication.processEvents()
    assert "发送给当前所选辅助模型：DeepSeek 官方 API" in window.offline_hint.text()
    window.llm_provider_combo.setCurrentIndex(window.llm_provider_combo.findData("local_qwen"))
    QCoreApplication.processEvents()

    window._save_settings()
    QCoreApplication.processEvents()
    saved = window.store.load().raw()
    assert saved["llm"]["provider"] == "local_qwen"
    assert saved["qwen"]["base_url"] == "http://127.0.0.1:18011/v1"
    assert saved["qwen"]["model"] == "qwen-unit-test"
    assert saved["mineru"]["service"] == "local_http"
    assert saved["mineru"]["local"]["base_url"] == "http://127.0.0.1:18093"


def test_sensitive_approval_dialog_defaults_unchecked_and_batch_gets_only_explicit_names(
        tmp_path, monkeypatch, window, sample_docx):
    """敏感文件只能由界面逐文件明确批准；默认不勾选，取消不会授予远程。"""
    from docx import Document

    import docclean.ui.main_window as mw
    from docclean.ui.remote_consent import SensitiveRemoteApprovalDialog

    secret = tmp_path / "内部资料.docx"
    document = Document()
    document.add_paragraph("内部资料")
    document.add_paragraph("本文件不得外传。")
    document.save(str(secret))

    dialog = SensitiveRemoteApprovalDialog(
        window, [(str(secret), ["强敏感性标识：内部资料", "强敏感性标识：不得外传"])],
        destinations="辅助模型：DeepSeek · https://api.deepseek.com · 模型 deepseek-flash")
    assert [box.isChecked() for _path, box in dialog.rows] == [False]
    assert dialog.approved_names == set()
    dialog.rows[0][1].setChecked(True)
    dialog._accept()
    assert dialog.approved_names == {secret.name}  # 仅文件名，不含目录

    captured: dict = {}
    seen: dict = {}

    class Signal:
        def connect(self, *args, **kwargs):
            pass

    class FakeWorker:
        def __init__(self, settings, options):
            captured["options"] = options
            self.event = Signal()
            self.completed = Signal()
            self.failed = Signal()

        def start(self):
            captured["started"] = True

        def isRunning(self):
            return False

    fake_client = SimpleNamespace(
        base_url="https://api.deepseek.com", model="deepseek-flash",
        configured=lambda: True)

    def fake_ask(parent, candidates, *, destinations):
        seen["candidates"] = candidates
        seen["destinations"] = destinations
        return {"内部资料.docx"}

    monkeypatch.setattr(mw, "BatchWorker", FakeWorker)
    monkeypatch.setattr(mw, "build_llm_client", lambda *args, **kwargs: fake_client)
    monkeypatch.setattr(mw, "ask_sensitive_remote_approval", fake_ask)
    window.offline_check.setChecked(False)
    window.cloud_check.setChecked(False)
    window.agent_check.setChecked(False)
    window.sec_combo.setCurrentIndex(window.sec_combo.findData(1))
    window._add_inputs([str(secret)])
    window.out_edit.setText(str(tmp_path / "out"))
    try:
        window._start_batch()
        assert captured.get("started") is True
        assert captured["options"].remote_sensitive_approved == {"内部资料.docx"}
        assert captured["options"].auto_online is True
        assert seen["candidates"] and "强敏感性标识：内部资料" in seen["candidates"][0][1]
        assert "强敏感性标识：不得外传" in seen["candidates"][0][1]
        assert "DeepSeek" in seen["destinations"] and "deepseek-flash" in seen["destinations"]
        assert "未勾选或取消授权的文件" in seen["destinations"]
        window._on_batch_done(SimpleNamespace(batch_id="fake-sensitive"))
    finally:
        window._batch_busy = False
        window.worker = None
