"""后台线程：批量处理与一次性任务，避免阻塞界面。"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QThread, Signal

from ..batch import BatchOptions, BatchRunner


class BatchWorker(QThread):
    event = Signal(dict)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, settings, options: BatchOptions, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.options = options
        self.runner: BatchRunner | None = None

    def run(self) -> None:  # pragma: no cover - 线程入口
        try:
            self.runner = BatchRunner(self.settings, self.options,
                                      on_event=self.event.emit)
            result = self.runner.run()
            self.completed.emit(result)
        except Exception as exc:  # noqa: BLE001 - 界面必须显示原因
            self.failed.emit(str(exc))

    def cancel(self) -> None:
        if self.runner is not None:
            self.runner.cancel()


class TaskThread(QThread):
    """执行一次短任务（重质检、检测 MinerU、测试连接）。"""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable, parent=None):
        super().__init__(parent)
        self.fn = fn

    def run(self) -> None:  # pragma: no cover - 线程入口
        try:
            self.done.emit(self.fn())
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))
