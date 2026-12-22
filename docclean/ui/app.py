"""PySide6 应用入口。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from ..config.defaults import APP_ID, APP_NAME
from .crashlog import install as install_crash_log
from .main_window import MainWindow
from .theme import apply_light_theme


def main(argv: list[str] | None = None) -> int:
    argv = list(argv if argv is not None else sys.argv)
    install_crash_log()
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(APP_ID)
    apply_light_theme(app)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
