from __future__ import annotations

import csv
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget

from core.csv_io import CsvCancelled
from core.firmware_replay import analyze
from ui.controllers.csv_task import run_csv_task


def choose_engine(parent: QWidget) -> str:
    # Never infer an executable from the data file or run the suggested one without selection.
    engine, _ = QFileDialog.getOpenFileName(
        parent, "仅选择自己编译的可信 ccd_replay 程序", str(Path.home()),
        "机器人回放器 (ccd_replay.exe ccd_replay)",
    )
    return engine


def compare_firmware(parent: QWidget, directory: Path) -> None:
    """Analyze an exported file without switching the current session into playback."""
    source, _ = QFileDialog.getOpenFileName(parent, "选择 EasyCCD v2 原始帧", str(directory), "CSV 文件 (*.csv)")
    if not source:
        return
    engine = choose_engine(parent)
    if not engine:
        return
    path = Path(source)
    target, _ = QFileDialog.getSaveFileName(
        parent, "另存三档对照报告", str(path.with_name(f"{path.stem}-三档对照.csv")), "CSV 文件 (*.csv)",
    )
    if not target:
        return
    try:
        summary = run_csv_task(
            parent, "三档寻线对比", lambda cancelled: analyze(path, Path(target), Path(engine), cancelled=cancelled)
        )
    except CsvCancelled:
        return
    except (OSError, ValueError, csv.Error) as exc:
        QMessageBox.critical(parent, "三档寻线对比失败", str(exc))
        return
    QMessageBox.information(parent, "三档寻线对比完成", f"{summary.describe()}\n\n报告：{target}")
