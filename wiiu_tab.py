"""WiiU tab: pick an .exe / AppImage (saved in oneclick.json as 'wiiu') and launch it."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)

from common import launch_program, save_setting

log = logging.getLogger("OneClick")

FILTER = ("Programs (*.exe)" if os.name == "nt"
          else "AppImage (*.AppImage *.appimage);;All files (*)")


class WiiUTab(QWidget):
    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg

        self.path_edit = QLineEdit(cfg.get("wiiu") or "",
                                   placeholderText=".exe or AppImage")
        self.path_edit.editingFinished.connect(self._save)
        browse = QPushButton("Browse")
        browse.clicked.connect(self._browse)
        top = QHBoxLayout()
        top.addWidget(QLabel("Program"))
        top.addWidget(self.path_edit, 1)
        top.addWidget(browse)

        launch = QPushButton("Launch")
        launch.setMinimumWidth(140)
        launch.clicked.connect(self._launch)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(launch)
        row.addStretch(1)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addLayout(row)
        lay.addStretch(1)

    def _save(self) -> str | None:
        raw = self.path_edit.text().strip()
        if not raw:
            return None
        p = str(Path(raw).expanduser().resolve())
        self.path_edit.setText(p)
        if not Path(p).is_file():
            log.error("WiiU: not found: %s", p)
            return None
        if p != self.cfg.get("wiiu"):
            try:
                save_setting("wiiu", p)
            except OSError as e:
                log.error("Could not save WiiU program: %s", e)
                return None
            self.cfg["wiiu"] = p
            log.info("WiiU program saved: %s", p)
        return p

    def _browse(self):
        f, _ = QFileDialog.getOpenFileName(self, "WiiU program", self.path_edit.text(), FILTER)
        if f:
            self.path_edit.setText(str(Path(f)))
            self._save()

    def _launch(self):
        p = self._save()
        try:
            if not p:
                typed = self.path_edit.text().strip()
                raise FileNotFoundError(f"Not found: {typed}" if typed
                                        else "Select an .exe or AppImage first")
            log.info("Launched %s", launch_program(Path(p)))
        except OSError as e:
            log.error("WiiU: %s", e)
            QMessageBox.critical(self, "OneClick", str(e))
