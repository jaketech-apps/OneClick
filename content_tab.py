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
        # Selections survive switching consoles until Run:
        #   _scope[h]: every pickable file of entry h -> (selected in the sourcing app, size)
        #   _edits[h]: the files whose checkbox the user changed -> wanted state
        self._scope: dict[str, dict[int, tuple[bool, int]]] = {}
        self._edits: dict[str, dict[int, bool]] = {}
        self._names: dict[str, str] = {}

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
        self.total = QLabel("")
        self.total.setStyleSheet("color: #d4d4d4;")
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(self.run_btn)
        bottom.addStretch(1)

        lay = QVBoxLayout(self)
        lay.addWidget(split, 1)
        lay.addWidget(self.summary, 0, Qt.AlignHCenter)
        lay.addWidget(self.total, 0, Qt.AlignHCenter)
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
        self._names = {t["hash"]: t["name"] for t in entries}
        for d in (self._scope, self._edits):
            for h in [h for h in d if h not in self._names]:
                del d[h]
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
                h = self._hash
                self._scope[h] = {idx: (bool(f["priority"]), f["size"]) for idx, f in rows}
                edits = {i: v for i, v in self._edits.get(h, {}).items()
                         if i in self._scope[h] and self._scope[h][i][0] != v}
                if edits:
                    self._edits[h] = edits
                else:
                    self._edits.pop(h, None)
                for (idx, f), label in zip(rows, shown):
                    it = QListWidgetItem(label)
                    it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                    want = edits.get(idx, bool(f["priority"]))
                    it.setCheckState(Qt.Checked if want else Qt.Unchecked)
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

    def _on_item_changed(self, item):
        h = self._hash
        idx = item.data(INDEX)
        if h in self._scope and idx in self._scope[h]:
            want = item.checkState() == Qt.Checked
            if want == self._scope[h][idx][0]:
                self._edits.get(h, {}).pop(idx, None)
                if not self._edits.get(h):
                    self._edits.pop(h, None)
            else:
                self._edits.setdefault(h, {})[idx] = want
        self._update_state()

    def _wanted(self, h: str) -> dict[int, bool]:
        """Every pickable file of entry h -> checked, with the user's changes applied."""
        edits = self._edits.get(h, {})
        return {i: edits.get(i, b) for i, (b, _size) in self._scope.get(h, {}).items()}

    def _participants(self) -> list[str]:
        """Entries the next Run applies: the open one, then every other one with changes."""
        hs = [self._hash] if self._hash else []
        hs += [h for h in self._edits if h != self._hash and h in self._scope]
        return hs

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
        per = [sum(self._wanted(h).values()) for h in self._participants()]
        total, consoles = sum(per), sum(1 for n in per if n)
        self.total.setText(
            f"Total files selected - {total} file{'' if total == 1 else 's'}"
            + (f"  (in {consoles} consoles)" if consoles > 1 else "")
            if self._participants() else "")

    # ---------------------------------------------------------------- run --
    def _run(self):
        """Apply the open entry and every other entry with changed checkboxes."""
        if not self._hash:
            return
        parts = self._participants()
        wanted = {h: self._wanted(h) for h in parts}

        # Show the Downloads tab right away; the work below blocks this thread for a moment.
        self.started.emit()
        QApplication.processEvents()

        locations = None
        if any(any(w.values()) for w in wanted.values()):
            try:
                locations = load_locations()
            except LocationsError as e:
                log.error("Content: %s", e)
                self.aborted.emit()
                QMessageBox.critical(self, "OneClick", str(e))
                return

        applied, failed = [], []
        for h in parts:
            res = self._run_entry(h, wanted[h], locations)
            (applied if res else failed).append((h, res))
        for h, _ in applied:
            self._edits.pop(h, None)
        if not applied:
            self.aborted.emit()
            return
        cur = self.entries.currentItem()
        if cur is not None:
            self._load_files(cur)   # show the flattened names
        n, on, off, action = applied[0][1] if len(applied) == 1 else (
            sum(r[0] for _, r in applied), sum(r[1] for _, r in applied),
            sum(r[2] for _, r in applied), f"{len(applied)} consoles")
        self.summary.setText(f"Applied: {n} file(s) selected  (+{on} / -{off})  -  {action}"
                             + (f"   ({len(failed)} failed, see the log)" if failed else ""))
        self.ran.emit()

    def _run_entry(self, h: str, checked: dict[int, bool], locations):
        """Route, select and start one entry. Returns (n, on, off, action) or None."""
        name = self._names.get(h, h)
        n = sum(checked.values())
        dest = None
        if n:
            # Route first: if this fails (e.g. no location), nothing has changed yet.
            selected = [i for i, on in checked.items() if on]
            dest = self._call(lambda c: qbt.route_and_flatten(
                c, h, self._root_getter(), locations, selected))
            if dest is None:
                return None

        def apply(c):
            res = qbt.apply_selection(c, h, checked)
            # Start only with something selected; an empty selection would just seed.
            (c.torrents_start if n else c.torrents_stop)(torrent_hashes=h)
            return res

        res = self._call(apply)
        if res is None:
            return None
        on, off = res
        action = f"started -> {dest}" if n else "stopped (nothing selected)"
        log.info("CONTENT %s: %d file(s) selected (+%d / -%d), %s", name, n, on, off, action)
        return n, on, off, action
