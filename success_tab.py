"""Success tab: one green line for every title that finished downloading (and unzipping)."""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QPlainTextEdit, QVBoxLayout, QWidget


class SuccessFeed(QObject):
    """Thread-safe entry point: emit(title) from any thread, the tab shows it."""
    title = Signal(str)


class SuccessTab(QWidget):
    def __init__(self):
        super().__init__()
        self.out = QPlainTextEdit(readOnly=True)
        self.out.setFont(QFont("Consolas", 10))
        self.out.setMaximumBlockCount(5000)
        lay = QVBoxLayout(self)
        lay.addWidget(self.out)

    def add(self, title: str) -> None:
        esc = title.replace("&", "&amp;").replace("<", "&lt;")
        self.out.appendHtml(
            f'<span style="white-space:pre"><span style="color:#6a6a6a">{time.strftime("%H:%M:%S")}'
            f'</span>  <span style="color:#6fcf7f">{esc} successfully added</span></span>')
