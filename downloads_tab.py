"""Downloads tab: accordion of qBittorrent entries with live progress."""
from __future__ import annotations

import logging

from PySide6.QtCore import QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QHeaderView, QLabel, QStyledItemDelegate, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

import qbt
from content_tab import human

log = logging.getLogger("OneClick")

POLL_MS = 5000
KEY = Qt.UserRole            # torrent hash / file index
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
        self.tree.itemClicked.connect(self._toggle)
        self.tree.itemExpanded.connect(self._load_files)

        self.status = QLabel("")
        self.status.setStyleSheet("color: #9a9a9a;")

        lay = QVBoxLayout(self)
        lay.addWidget(self.tree, 1)
        lay.addWidget(self.status)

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
                    self.status.setText(f"qBittorrent unreachable: {e}")
        return None

    def _top_items(self):
        return {self.tree.topLevelItem(i).data(COL_NAME, KEY): self.tree.topLevelItem(i)
                for i in range(self.tree.topLevelItemCount())}

    # ------------------------------------------------------------ refresh --
    def refresh(self):
        def poll(c):
            qbt.stop_seeding(c)  # finished entries are stopped, never left seeding
            return qbt.own_torrents(c)

        torrents = self._call(poll)
        if torrents is None:
            return
        self.tree.setSortingEnabled(False)
        items = self._top_items()
        seen = set()
        for t in torrents:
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

        active = sum(1 for t in torrents if STATES.get(t["state"]) == "Downloading")
        self.status.setText(f"{len(torrents)} entries, {active} downloading  -  refresh every "
                            f"{POLL_MS // 1000}s")
        self.tree.viewport().update()

    def _toggle(self, item, _col):
        if item.parent() is None:
            item.setExpanded(not item.isExpanded())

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

        prefix = _common_prefix([f["name"] for f in files])
        for idx, f in selected:
            ch = existing.get(idx)
            if ch is None:
                ch = QTreeWidgetItem(item)
                ch.setData(COL_NAME, KEY, idx)
            ch.setText(COL_NAME, f["name"].replace("\\", "/")[len(prefix):])
            ch.setData(COL_PROGRESS, PROGRESS, float(f["progress"]))
            ch.setText(COL_SIZE, human(f["size"]))
            ch.setText(COL_STATUS, "Done" if f["progress"] >= 1 else "")


def _common_prefix(names: list[str]) -> str:
    parts = qbt.common_folder_parts(names)
    return "/".join(parts) + "/" if parts else ""


def _eta(sec: int) -> str:
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"
