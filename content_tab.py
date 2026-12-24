"""Content tab: pick files of a sourcing app entry and push the selection."""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QSplitter,
                               QVBoxLayout, QWidget)

import qbt
from common import LocationsError, load_locations

log = logging.getLogger("OneClick")

INDEX = Qt.UserRole          # file index in the entry
SIZE = Qt.UserRole + 1       # file size in bytes
HASH = Qt.UserRole           # entry hash (left list)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return ""


class ContentTab(QWidget):
    started = Signal()   # Run was clicked: the app switches to Downloads at once
    aborted = Signal()   # ...but nothing could be started: back to this tab
    ran = Signal()       # Run finished successfully

    def __init__(self, client_factory, root_getter):
        super().__init__()
        self._client_factory = client_factory
        self._root_getter = root_getter   # -> current Root directory
        self._client = None
        self._hash = None

        # Left: entries
        self.entries = QListWidget()
        self.entries.setSortingEnabled(True)
        self.entries.currentItemChanged.connect(self._load_files)

        # Right: ........ [filter]
        # No bulk "check all": selecting everything could fill/brick a drive.
        self.filter = QLineEdit(placeholderText="Filter  (all words, any order)")
        self.filter.setClearButtonEnabled(True)
        self.filter.setFixedWidth(280)
        self.filter.textChanged.connect(self._apply_filter)
        bar = QHBoxLayout()
        bar.addStretch(1)
        bar.addWidget(self.filter)

        self.files = QListWidget()
        self.files.itemChanged.connect(self._on_item_changed)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addLayout(bar)
        rl.addWidget(self.files, 1)

        split = QSplitter()
        split.addWidget(self.entries)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([260, 560])

        # Bottom: centered Run + summary
        self.run_btn = QPushButton("Run")
        self.run_btn.setMinimumWidth(140)
        self.run_btn.clicked.connect(self._run)
        self.summary = QLabel("")
        self.summary.setStyleSheet("color: #9a9a9a;")
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(self.run_btn)
        bottom.addStretch(1)

        lay = QVBoxLayout(self)
        lay.addWidget(split, 1)
        lay.addWidget(self.summary, 0, Qt.AlignHCenter)
        lay.addLayout(bottom)

        QShortcut(QKeySequence("F5"), self, activated=self.refresh)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.filter.setFocus)
        self._update_state()

    # ------------------------------------------------------------ helpers --
    def _qbt(self):
        if self._client is None:
            self._client = self._client_factory()
        return self._client

    def _call(self, fn):
        """Run fn(client); on failure reconnect once, then report."""
        try:
            return fn(self._qbt())
        except Exception:  # noqa: BLE001
            self._client = None
            try:
                return fn(self._qbt())
            except Exception as e:  # noqa: BLE001
                log.error("Content: %s", e)
                QMessageBox.critical(self, "OneClick", str(e))
                return None

    def _items(self):
        return [self.files.item(i) for i in range(self.files.count())]

    # ----------------------------------------------------------- entries --
    def refresh(self):
        entries = self._call(lambda c: qbt.own_entries(c))
        if entries is None:
            return
        keep = self._hash
        self.entries.blockSignals(True)
        self.entries.clear()
        for t in entries:
            it = QListWidgetItem(t["name"])
            it.setData(HASH, t["hash"])
            self.entries.addItem(it)
        self.entries.blockSignals(False)
        for i in range(self.entries.count()):
            if self.entries.item(i).data(HASH) == keep:
                self.entries.setCurrentRow(i)  # reloads files
                return
        self._hash = None
        self.files.clear()
        self._update_state()

    def _load_files(self, item, _prev=None):
        self.files.blockSignals(True)
        self.files.clear()
        self._hash = item.data(HASH) if item else None
        if self._hash:
            files = self._call(lambda c: c.torrents_files(torrent_hash=self._hash))
            if files:
                keep = qbt.in_scope([f["name"] for f in files], item.text())
                rows = [(f.get("index", i), f) for i, f in enumerate(files) if keep[i]]
                shown = qbt.short_names([f["name"] for _, f in rows], item.text())
                for (idx, f), label in zip(rows, shown):
                    it = QListWidgetItem(label)
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                    it.setCheckState(Qt.Checked if f["priority"] else Qt.Unchecked)
                    it.setData(INDEX, idx)
                    it.setData(SIZE, f["size"])
                    self.files.addItem(it)
        self.files.blockSignals(False)
        self._apply_filter()

    # -------------------------------------------------------------- files --
    def _apply_filter(self):
        words = self.filter.text().lower().split()
        for it in self._items():
            name = it.text().lower()
            it.setHidden(not all(w in name for w in words))
        self._update_state()

    def _on_item_changed(self, _item):
        self._update_state()

    def _update_state(self):
        items = self._items()
        visible = [it for it in items if not it.isHidden()]
        sel = [it for it in items if it.checkState() == Qt.Checked]
        size = sum(it.data(SIZE) or 0 for it in sel)
        self.summary.setText(
            f"{len(sel)} of {len(items)} file(s) selected  -  {human(size)}"
            + (f"   ({len(visible)} shown)" if len(visible) != len(items) else "")
            if items else "")
        self.run_btn.setEnabled(self._hash is not None and bool(items))

    # ---------------------------------------------------------------- run --
    def _run(self):
        if not self._hash:
            return
        name = self.entries.currentItem().text()
        checked = {it.data(INDEX): it.checkState() == Qt.Checked for it in self._items()}
        n = sum(checked.values())
        h = self._hash
        dest = None

        # Show the Downloads tab right away; the work below blocks this thread for a moment.
        self.started.emit()
        QApplication.processEvents()

        if n:
            # Route first: if this fails (e.g. no location), nothing has changed yet.
            try:
                locations = load_locations()
            except LocationsError as e:
                log.error("Content: %s", e)
                self.aborted.emit()
                QMessageBox.critical(self, "OneClick", str(e))
                return
            selected = [i for i, on in checked.items() if on]
            dest = self._call(lambda c: qbt.route_and_flatten(
                c, h, self._root_getter(), locations, selected))
            if dest is None:
                self.aborted.emit()
                return

        def apply(c):
            res = qbt.apply_selection(c, h, checked)
            # Start only with something selected; an empty selection would just seed.
            (c.torrents_start if n else c.torrents_stop)(torrent_hashes=h)
            return res

        res = self._call(apply)
        if res is None:
            self.aborted.emit()
            return
        on, off = res
        action = f"started -> {dest}" if n else "stopped (nothing selected)"
        log.info("CONTENT %s: %d file(s) selected (+%d / -%d), %s", name, n, on, off, action)
        self._load_files(self.entries.currentItem())  # show the flattened names
        self.summary.setText(f"Applied: {n} file(s) selected  (+{on} / -{off})  -  {action}")
        self.ran.emit()
