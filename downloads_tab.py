"""Downloads tab: accordion of sourcing app entries with live progress."""
from __future__ import annotations

import logging

from PySide6.QtCore import QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QPushButton, QStyledItemDelegate, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

import qbt
from content_tab import human

log = logging.getLogger("OneClick")

POLL_MS = 5000
KEY = Qt.UserRole            # entry hash / file index
PROGRESS = Qt.UserRole + 1   # 0.0 .. 1.0
PLACEHOLDER = "__placeholder__"

COL_NAME, COL_PROGRESS, COL_SIZE, COL_STATUS = range(4)

STATES = {
    "downloading": "Downloading", "forcedDL": "Downloading", "metaDL": "Metadata",
    "stalledDL": "Stalled", "queuedDL": "Queued", "checkingDL": "Checking",
    "checkingUP": "Checking", "checkingResumeData": "Checking",
    "stoppedDL": "Stopped", "pausedDL": "Stopped", "stoppedUP": "Stopped",
    "pausedUP": "Stopped", "uploading": "Seeding", "forcedUP": "Seeding",
    "stalledUP": "Seeding", "queuedUP": "Queued", "moving": "Moving",
    "error": "Error", "missingFiles": "Missing files",
}


ROW_HEIGHT = 26


class RowDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        s.setHeight(max(s.height(), ROW_HEIGHT))
        return s


class ProgressDelegate(RowDelegate):
    def paint(self, painter, option, index):
        value = index.data(PROGRESS)
        if value is None:
            return super().paint(painter, option, index)
        value = min(max(float(value), 0.0), 1.0)
        r = QRectF(option.rect.adjusted(3, 4, -3, -4))
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#2d2d2d"))
        painter.drawRoundedRect(r, 3, 3)
        if value > 0:
            fill = QRectF(r.x(), r.y(), r.width() * value, r.height())
            painter.setBrush(QColor("#4e9a5b" if value >= 1 else "#3a6ea5"))
            painter.drawRoundedRect(fill, 3, 3)
        painter.setPen(QColor("#e8e8e8"))
        painter.drawText(r, Qt.AlignCenter, f"{value * 100:.1f}%")
        painter.restore()


class DownloadsTab(QWidget):
    def __init__(self, client_factory):
        super().__init__()
        self._client_factory = client_factory
        self._client = None

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Progress", "Size", "Status"])
        self.tree.setItemDelegate(RowDelegate(self.tree))
        self.tree.setItemDelegateForColumn(COL_PROGRESS, ProgressDelegate(self.tree))
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(COL_NAME, Qt.AscendingOrder)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(COL_NAME, QHeaderView.Stretch)
        for col, w in ((COL_PROGRESS, 180), (COL_SIZE, 90), (COL_STATUS, 200)):
            h.setSectionResizeMode(col, QHeaderView.Interactive)
            self.tree.setColumnWidth(col, w)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)   # Ctrl / Shift
        self.tree.itemClicked.connect(self._toggle)
        self.tree.itemExpanded.connect(self._load_files)
        self.tree.itemSelectionChanged.connect(self._update_buttons)

        self.status = QLabel("")
        self.status.setStyleSheet("color: #9a9a9a;")

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setMinimumWidth(140)
        self.stop_btn.setToolTip("Pause the highlighted console(s). A highlighted title pauses its console.")
        self.stop_btn.clicked.connect(self._stop)
        self.resume_btn = QPushButton("Resume")
        self.resume_btn.setMinimumWidth(140)
        self.resume_btn.setToolTip("Start the highlighted console(s) again. A highlighted title starts its console.")
        self.resume_btn.clicked.connect(self._resume)
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.setMinimumWidth(140)
        self.remove_btn.setToolTip("Unselect the highlighted titles (a highlighted console: all its titles). "
                                   "Files already on disk are kept.")
        self.remove_btn.clicked.connect(self._remove)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.resume_btn)
        buttons.addWidget(self.stop_btn)
        buttons.addWidget(self.remove_btn)
        buttons.addStretch(1)

        lay = QVBoxLayout(self)
        lay.addWidget(self.tree, 1)
        lay.addLayout(buttons)
        lay.addWidget(self.status)
        self._update_buttons()

        self.timer = QTimer(self, interval=POLL_MS)
        self.timer.timeout.connect(self.refresh)

    # ----------------------------------------------------- tab visibility --
    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()
        self.timer.start()

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    # ------------------------------------------------------------ helpers --
    def _call(self, fn):
        """fn(client); reconnect once on failure; errors go to the status line."""
        for attempt in (1, 2):
            try:
                if self._client is None:
                    self._client = self._client_factory()
                return fn(self._client)
            except Exception as e:  # noqa: BLE001
                self._client = None
                if attempt == 2:
                    log.debug("Downloads poll failed", exc_info=True)
                    self.status.setText(f"Sourcing app unreachable: {e}")
        return None

    def _top_items(self):
        return {self.tree.topLevelItem(i).data(COL_NAME, KEY): self.tree.topLevelItem(i)
                for i in range(self.tree.topLevelItemCount())}

    # ------------------------------------------------------------ refresh --
    def refresh(self):
        def poll(c):
            qbt.stop_seeding(c)  # finished entries are stopped, never left seeding
            return qbt.own_entries(c)

        entries = self._call(poll)
        if entries is None:
            return
        self.tree.setSortingEnabled(False)
        items = self._top_items()
        seen = set()
        for t in entries:
            h = t["hash"]
            seen.add(h)
            it = items.get(h)
            if it is None:
                it = QTreeWidgetItem(self.tree)
                it.setData(COL_NAME, KEY, h)
                it.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                ph = QTreeWidgetItem(it, ["Loading..."])
                ph.setData(COL_NAME, KEY, PLACEHOLDER)
            it.setText(COL_NAME, t["name"])
            it.setData(COL_PROGRESS, PROGRESS, float(t["progress"]))
            it.setText(COL_SIZE, human(t["size"]))
            state = STATES.get(t["state"], t["state"])
            if state == "Downloading" and t.get("dlspeed"):
                state += f"  {human(t['dlspeed'])}/s"
                if 0 < t.get("eta", 0) < 8640000:
                    state += f"  ETA {_eta(t['eta'])}"
            it.setText(COL_STATUS, state)

        for h, it in items.items():
            if h not in seen:
                self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))

        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.isExpanded():
                self._load_files(it)
        self.tree.setSortingEnabled(True)

        active = sum(1 for t in entries if STATES.get(t["state"]) == "Downloading")
        self.status.setText(f"{len(entries)} entries, {active} downloading  -  refresh every "
                            f"{POLL_MS // 1000}s")
        self.tree.viewport().update()

    def _toggle(self, item, _col):
        # A plain click opens/closes a console; Ctrl/Shift clicks only select.
        if item.parent() is None and not (QApplication.keyboardModifiers()
                                          & (Qt.ControlModifier | Qt.ShiftModifier)):
            item.setExpanded(not item.isExpanded())

    # ------------------------------------------------------- stop / remove --
    def _real_selection(self):
        return [it for it in self.tree.selectedItems()
                if it.data(COL_NAME, KEY) != PLACEHOLDER]

    def _update_buttons(self):
        on = bool(self._real_selection())
        self.resume_btn.setEnabled(on)
        self.stop_btn.setEnabled(on)
        self.remove_btn.setEnabled(on)

    def _selected_consoles(self):
        """(hashes, names) of every highlighted console and of each highlighted title's
        console (the sourcing app starts/pauses a whole entry, never a single file)."""
        hashes, names = [], []
        for it in self._real_selection():
            top = it if it.parent() is None else it.parent()
            h = top.data(COL_NAME, KEY)
            if h not in hashes:
                hashes.append(h)
                names.append(top.text(COL_NAME))
        return hashes, names

    def _resume(self):
        """Start the highlighted consoles again. One with no title selected is left
        stopped: starting it would only seed."""
        hashes, names = self._selected_consoles()
        if not hashes:
            return

        def go(c):
            started, empty = [], []
            for h, n in zip(hashes, names):
                if any(f["priority"] for f in c.torrents_files(torrent_hash=h)):
                    started.append((h, n))
                else:
                    empty.append(n)
            if started:
                c.torrents_start(torrent_hashes=[h for h, _ in started])
            return started, empty

        res = self._call(go)
        if res is None:
            return
        started, empty = res
        for _, n in started:
            log.info("RESUMED %s (Downloads tab)", n)
        self.refresh()
        if empty:
            self.status.setText("Nothing selected, not started: " + ", ".join(empty)
                                + "  (use the Content tab)")

    def _stop(self):
        """Pause every highlighted console, and the console of every highlighted title
        (the sourcing app can only pause a whole entry, not a single file)."""
        hashes, names = self._selected_consoles()
        if not hashes:
            return
        if self._call(lambda c: c.torrents_stop(torrent_hashes=hashes)) is None and self._client is None:
            return
        for n in names:
            log.info("STOPPED %s (Downloads tab)", n)
        self.refresh()

    def _remove(self):
        """Unselect (priority 0) the highlighted titles; a highlighted console unselects
        all of its titles. Downloaded data stays on disk."""
        per_entry: dict[str, dict] = {}   # hash -> {"name": str, "idx": set[int]}
        whole = []
        for it in self._real_selection():
            if it.parent() is None:
                h = it.data(COL_NAME, KEY)
                slot = per_entry.setdefault(h, {"name": it.text(COL_NAME), "idx": set()})
                whole.append(slot)
                for i in range(it.childCount()):
                    k = it.child(i).data(COL_NAME, KEY)
                    if k != PLACEHOLDER:
                        slot["idx"].add(k)
            else:
                top = it.parent()
                slot = per_entry.setdefault(top.data(COL_NAME, KEY),
                                            {"name": top.text(COL_NAME), "idx": set()})
                slot["idx"].add(it.data(COL_NAME, KEY))
        total = sum(len(s["idx"]) for s in per_entry.values())
        if not total:
            return
        if whole and QMessageBox.question(
                self, "OneClick",
                f"Unselect all {total} title(s) of {len(whole)} console(s)?\n"
                "Files already downloaded stay on disk.") != QMessageBox.Yes:
            return

        def apply(c):
            for h, s in per_entry.items():
                if not s["idx"]:
                    continue
                qbt.apply_selection(c, h, {i: False for i in s["idx"]})
                left = [f for f in c.torrents_files(torrent_hash=h) if f["priority"]]
                if not left:      # nothing selected any more: do not leave it running/seeding
                    c.torrents_stop(torrent_hashes=h)
            return True

        try:
            if self._client is None:
                self._client = self._client_factory()
            apply(self._client)
        except Exception as e:  # noqa: BLE001
            self._client = None
            log.error("Remove: %s", e)
            QMessageBox.critical(self, "OneClick", str(e))
            return
        for s in per_entry.values():
            if s["idx"]:
                log.info("REMOVED %d title(s) from %s (Downloads tab)", len(s["idx"]), s["name"])
        self.refresh()

    def _load_files(self, item):
        if item.parent() is not None:
            return
        h = item.data(COL_NAME, KEY)
        files = self._call(lambda c: c.torrents_files(torrent_hash=h))
        if files is None:
            return
        selected = [(f.get("index", i), f) for i, f in enumerate(files) if f["priority"]]

        existing = {item.child(i).data(COL_NAME, KEY): item.child(i)
                    for i in range(item.childCount())}
        wanted = {idx for idx, _ in selected}
        for key, ch in existing.items():
            if key not in wanted:
                item.removeChild(ch)

        if not selected:
            ch = QTreeWidgetItem(item, ["No files selected  (use the Content tab)"])
            ch.setData(COL_NAME, KEY, PLACEHOLDER)
            ch.setFlags(Qt.NoItemFlags)
            return

        shown = dict(zip((f.get("index", i) for i, f in enumerate(files)),
                         qbt.short_names([f["name"] for f in files], item.text(COL_NAME))))
        for idx, f in selected:
            ch = existing.get(idx)
            if ch is None:
                ch = QTreeWidgetItem(item)
                ch.setData(COL_NAME, KEY, idx)
            ch.setText(COL_NAME, shown[idx])
            ch.setData(COL_PROGRESS, PROGRESS, float(f["progress"]))
            ch.setText(COL_SIZE, human(f["size"]))
            ch.setText(COL_STATUS, "Done" if f["progress"] >= 1 else "")


def _eta(sec: int) -> str:
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"
