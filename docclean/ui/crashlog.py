"""界面崩溃与关键事件日志（写入配置目录，便于排查闪退）。"""

from __future__ import annotations

import faulthandler
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

from ..config.defaults import APP_NAME, APP_VERSION
from ..config.settings import default_config_dir
from ..utils import redact_secrets

_STREAM = None
_LOCK = threading.Lock()


def log_path() -> Path:
    return default_config_dir() / "logs" / "ui.log"


def _write(text: str) -> None:
    global _STREAM
    if _STREAM is None:
        return
    with _LOCK:
        try:
            _STREAM.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {text}\n")
            _STREAM.flush()
        except Exception:
            pass


def note(message: str) -> None:
    """记录界面关键动作；失败不影响界面。"""
    _write(redact_secrets(str(message)))


def install() -> None:
    """安装 Python/Qt 异常、faulthandler 和关键事件日志。"""
    global _STREAM
    if _STREAM is not None:
        return
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _STREAM = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        _STREAM = None
        return
    try:
        faulthandler.enable(_STREAM, all_threads=True)
    except Exception:
        pass
    _write(f"启动 {APP_NAME} {APP_VERSION}；Python {sys.version.split()[0]}")

    def _hook(exc_type, exc, tb):
        try:
            _write("未捕获异常：\n" + "".join(
                traceback.format_exception(exc_type, exc, tb)))
        finally:
            sys.__excepthook__(exc_type, exc, tb)

    def _thread_hook(args):
        try:
            _write("线程异常：\n" + "".join(
                traceback.format_exception(args.exc_type, args.exc_value,
                                           args.exc_traceback)))
        finally:
            threading.__excepthook__(args)

    sys.excepthook = _hook
    threading.excepthook = _thread_hook
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler

        def _qt_handler(mode, _context, message):
            if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg,
                        QtMsgType.QtFatalMsg):
                _write(f"Qt: {message}")

        qInstallMessageHandler(_qt_handler)
    except Exception:
        pass
