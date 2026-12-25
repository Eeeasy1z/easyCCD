from __future__ import annotations

from threading import Event, Thread
from typing import Callable, TypeVar

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

T = TypeVar("T")


class _CloseGuard(QObject):
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Close:
            event.ignore()
            return True
        return False


class _TaskDialog(QDialog):
    def __init__(self, parent, title: str) -> None:
        super().__init__(parent)
        self.cancelled = Event()
        self.setWindowTitle(title)
        self.setModal(True)
        layout = QVBoxLayout(self)
        self.label = QLabel("正在处理文件，请稍候…", self)
        layout.addWidget(self.label)
        progress = QProgressBar(self)
        progress.setRange(0, 0)
        layout.addWidget(progress)
        self.button = QPushButton("取消", self)
        self.button.clicked.connect(self.reject)
        layout.addWidget(self.button)

    def reject(self) -> None:
        self.cancelled.set()
        self.label.setText("正在取消，请稍候…")
        self.button.setEnabled(False)

    def closeEvent(self, event) -> None:
        self.reject()
        event.ignore()


def run_csv_task(parent: QWidget, title: str, operation: Callable[[Callable[[], bool]], T]) -> T:
    """Run in a worker while a modal event loop keeps the parent alive.

    The dialog stays open until the worker has stopped, including on cancellation.
    """
    dialog = _TaskDialog(parent, title)
    result: list[T] = []
    errors: list[BaseException] = []
    cancelled = dialog.cancelled.is_set

    def work() -> None:
        try:
            result.append(operation(cancelled))
        except BaseException as exc:
            errors.append(exc)

    worker = Thread(target=work, name="csv-file-task")
    timer = QTimer(dialog)

    def poll() -> None:
        if not worker.is_alive():
            timer.stop()
            dialog.accept()

    timer.timeout.connect(poll)
    guard = _CloseGuard(parent)
    parent.installEventFilter(guard)
    try:
        worker.start()
        timer.start(30)
        dialog.exec()
        if worker.is_alive():
            dialog.cancelled.set()
        worker.join()
    finally:
        parent.removeEventFilter(guard)
        guard.deleteLater()
        dialog.deleteLater()
    if errors:
        raise errors[0]
    return result[0]
