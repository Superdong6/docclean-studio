"""界面冒烟测试：保证 MainWindow 可导入、可构造，避免语法/导入回归。"""

from __future__ import annotations

import gc
import os

import pytest


def test_main_window_constructs(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("DOCCLEAN_CONFIG_DIR", str(tmp_path / "config"))

    from PySide6.QtWidgets import QApplication

    from docclean.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    try:
        assert "文档净化工作台" in window.windowTitle()
        # 处理日志、清洗对照、渲染预览、元数据、关键词、质检报告、设置
        assert window.tabs.count() == 7
        # Config-dir caching must not leak the real user settings into a tmp fixture.
        assert window.store.path.parent == tmp_path / "config"
        assert "配置目录" in window.config_path_label.text()
        assert window.btn_open_config.text() == "打开配置目录"
        # 在线关键词不再需要“启用 DeepSeek”勾选和逐文件确认；完全离线是唯一开关。
        assert not hasattr(window, "deepseek_check")
        assert "唯一在线总开关" in window.offline_check.toolTip()
        assert window.cloud_check.isChecked()
        assert "自动上传" in window.cloud_check.toolTip()
        assert window.agent_check.isChecked()
        assert "缓存" in window.agent_check.toolTip()
        assert window.key_status_label.text()
        # 清洗对照左右两侧都有左侧行号栏。
        from docclean.ui.line_numbers import LineNumberedPlainTextEdit

        assert isinstance(window.raw_view, LineNumberedPlainTextEdit)
        assert isinstance(window.cleaned_view, LineNumberedPlainTextEdit)
        window.cleaned_view.setPlainText("a\nb\nc")
        assert window.cleaned_view.blockCount() == 3
        one_digit = window.cleaned_view.line_number_area_width()
        window.cleaned_view.setPlainText("\n".join(str(i) for i in range(120)))
        assert window.cleaned_view.blockCount() == 120
        assert window.cleaned_view.line_number_area_width() > one_digit
        assert (window.cleaned_view._line_number_area.width()
                == window.cleaned_view.line_number_area_width())
        # 实际触发绘制，确保行号栏 paintEvent 不抛异常。
        window.show()
        app.processEvents()
        assert not window.cleaned_view.grab().isNull()
        window.hide()

        # 处理期间已选中该行时，item_done 应主动刷新对照，而不是一直显示
        # “该文件尚未处理完成”。
        from docclean.models import DocumentRecord

        window.records.clear()
        window.queue.setRowCount(1)
        window.queue.setCurrentCell(0, 0)
        window.queue.selectRow(0)
        done = DocumentRecord(
            doc_id="1", source_path="x.pdf", original_name="x.pdf", suffix=".pdf",
            category="standard", security=1, title="测试标准", status="需人工复核",
            base_name="TD811-1-20250101-测试标准", raw_markdown="原始正文",
            cleaned_markdown="清洗后正文")
        window._on_event({"kind": "item_done", "index": 1, "record": done.to_dict()})
        assert window._current_record is not None
        assert window._current_record.doc_id == "1"
        assert window.cleaned_view.toPlainText() == "清洗后正文"
        assert "尚未处理完成" not in window.compare_hint.text()

        # 全局浅色主题 + 白底黑字预览（不依赖 Windows 深色模式）。
        from PySide6.QtGui import QPalette
        from docclean.ui.theme import APP_STYLESHEET

        assert app.styleSheet() == APP_STYLESHEET
        assert app.palette().color(QPalette.ColorRole.Base).name() == "#ffffff"
        assert app.palette().color(QPalette.ColorRole.Text).name() == "#172033"
        assert window.preview.palette().color(QPalette.ColorRole.Base).name() == "#ffffff"
        assert "primaryButton" in app.styleSheet()

        # DeepSeek 用量/自设预算面板：读写本地台账，不发起网络请求。
        from datetime import datetime
        from docclean.ai.usage import SHANGHAI, UsageLedger, build_usage_record

        ledger = UsageLedger(tmp_path / "usage_ledger.json")
        now = datetime.now(SHANGHAI)
        record = build_usage_record({
            "model": "deepseek-flash", "purpose": "关键词", "duration_sec": 0.5,
            "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000,
                      "total_tokens": 2_000_000},
        }, now=now)
        ledger.append(record)
        window.usage_ledger = ledger
        window.budget_spin.setValue(20.0)
        window._refresh_usage_panel()
        assert "今日" in window.usage_summary_label.text()
        assert "1 次" in window.usage_summary_label.text()
        assert "tokens" in window.usage_summary_label.text()
        assert "DeepSeek 今日 ¥" in window.usage_badge.text()
        assert "¥" in window.usage_budget_label.text()
        window.budget_spin.setValue(1.0)
        app.processEvents()
        assert "已达预算上限" in window.usage_budget_label.text()
        assert "已达上限" in window.usage_badge.text()
        window.budget_spin.setValue(0.0)
        app.processEvents()
        assert "未设预算" in window.usage_budget_label.text()
        window.offline_check.setChecked(True)
        window._refresh_balance()
        assert "完全离线" in window.balance_label.text()
        window.offline_check.setChecked(False)
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
        app.quit()
        # PySide6 在解释器退出时若仍持有 QApplication/MainWindow，会让 pytest
        # 打印完 summary 后再触发 Qt 线程存储析构中止。显式释放并回收。
        del window
        del app
        gc.collect()
