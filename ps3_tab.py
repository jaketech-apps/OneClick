from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout,
                               QWidget)

import qbt
from content_tab import human
from common import (LOCATIONS_PATH, LocationsError, child_env, load_locations,
                    location_for, save_setting)

log = logging.getLogger("OneClick")

PS3_ENTRY = "Sony - PlayStation 3"
PS3DEC_ARGS = ["--auto", "--tc", "64"]
OUT_SUFFIX = "_decrypted.iso"   
MIN_RATIO = 0.9   # decrypted image must be at least 90% of the original's size


class Ps3Error(Exception):
    pass


def has_entry(client) -> bool:
    return any(t["name"].strip().casefold() == PS3_ENTRY.casefold()
               for t in qbt.own_entries(client))


def is_decrypted(p: Path) -> bool:
    return "decrypt" in p.name.casefold()


def ps3_folder(root: str) -> Path:
    try:
        loc = location_for(PS3_ENTRY, load_locations())
    except LocationsError as e:
        raise Ps3Error(str(e)) from e
    if loc is None:
        raise Ps3Error(f"No location for '{PS3_ENTRY}' in {LOCATIONS_PATH.name}")
    return Path(root) / "roms" / loc.folder


def bios_dir(root: str) -> Path:
    try:
        loc = location_for(PS3_ENTRY, load_locations())
    except LocationsError as e:
        raise Ps3Error(str(e)) from e
    if loc is None or not loc.bios:
        raise Ps3Error(f"No bios path for '{PS3_ENTRY}' in {LOCATIONS_PATH.name}")
    d = Path(root) / loc.bios
    if not (d / "keys").is_dir():
        raise Ps3Error(f"Keys folder not found: {d / 'keys'}")
    return d


def list_isos(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted((p for p in folder.iterdir()
                   if p.is_file() and p.suffix.casefold() == ".iso"),
                  key=lambda p: p.name.casefold())


def check_exe(exe: str) -> Path:
    p = Path(exe or "").expanduser()
    if not exe or not p.is_file():
        raise Ps3Error(f"ps3dec not found: {exe or '(not set)'}")
    if os.name != "nt" and not os.access(p, os.X_OK):
        raise Ps3Error(f"ps3dec is not executable (chmod +x {p})")
    return p


def output_for(iso: Path) -> Path:
    return iso.with_name(iso.name + OUT_SUFFIX)


def _sig(p: Path):
    try:
        st = p.stat()
        return st.st_mtime_ns, st.st_size
    except FileNotFoundError:
        return None


def decrypt_one(exe: Path, iso: Path, cwd: Path, on_line=None, on_proc=None) -> Path:
    iso = iso.resolve()
    out = output_for(iso)
    before = _sig(out)   # a leftover from an earlier run must be rewritten to count

    kwargs = {"cwd": cwd, "env": child_env(), "stdin": subprocess.DEVNULL,
              "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    proc = subprocess.Popen([str(exe), str(iso), *PS3DEC_ARGS], **kwargs)
    if on_proc:
        on_proc(proc)

    buf = b""
    while True:   # progress bars use \r, so split on both \r and \n
        chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(4096)
        if not chunk:
            break
        buf += chunk
        *lines, buf = buf.replace(b"\r", b"\n").split(b"\n")
        for raw in lines:
            line = raw.decode("utf-8", "replace").strip()
            if line and on_line:
                on_line(line)
    rc = proc.wait()
    if rc != 0:
        raise Ps3Error(f"ps3dec exited with code {rc}; original kept")

    after = _sig(out)
    if after is None or after == before:
        raise Ps3Error(f"{out.name} was not written; original kept")
    orig, new = iso.stat().st_size, after[1]
    if new < orig * MIN_RATIO:
        raise Ps3Error(f"{out.name} is only {new:,} of {orig:,} bytes; original kept")
    iso.unlink()
    return out


class DecryptWorker(QThread):
    status = Signal(str)
    file_done = Signal()
    finished_all = Signal(int, int)   # ok, failed

    def __init__(self, exe: Path, isos: list[Path], cwd: Path):
        super().__init__()
        self.exe, self.isos, self.cwd = exe, isos, cwd
        self.proc = None
        self.cancelled = False

    def cancel(self):
        self.cancelled = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def run(self):
        ok = failed = 0
        total = len(self.isos)
        for n, iso in enumerate(self.isos, 1):
            if self.cancelled:
                break
            head = f"{n}/{total}  {iso.name}"
            self.status.emit(head)
            log.info("ps3dec %s", head)
            last = [0.0]

            def line(text, head=head):
                log.debug("ps3dec: %s", text)
                if time.monotonic() - last[0] > 0.3:   # throttle progress updates
                    last[0] = time.monotonic()
                    self.status.emit(f"{head}  -  {text[:120]}")

            try:
                out = decrypt_one(self.exe, iso, self.cwd, line,
                                  lambda p: setattr(self, "proc", p))
                log.info("ps3dec OK: %s -> %s (original deleted)", iso.name, out.name)
                ok += 1
            except (Ps3Error, OSError) as e:
                log.error("ps3dec %s: %s", iso.name, e)
                failed += 1
            self.file_done.emit()
        self.finished_all.emit(ok, failed)


class Ps3Tab(QWidget):
    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self.worker = None

        self.exe_edit = QLineEdit(cfg.get("ps3dec") or "",
                                  placeholderText="ps3dec  (target/release/ps3dec"
                                  + (".exe)" if os.name == "nt" else ")"))
        self.exe_edit.editingFinished.connect(self._save_exe)
        browse = QPushButton("Browse")
        browse.clicked.connect(self._browse)
        top = QHBoxLayout()
        top.addWidget(QLabel("ps3dec"))
        top.addWidget(self.exe_edit, 1)
        top.addWidget(browse)

        self.header = QLabel("")
        self.header.setStyleSheet("color: #9a9a9a;")
        self.list = QListWidget()
        self.list.setFixedHeight(200)   # scrolls; never grows the window
        self.list.setSelectionMode(QListWidget.SingleSelection)
        self.list.itemSelectionChanged.connect(self._update_delete)

        self.run_btn = QPushButton("Decrypt All")
        self.run_btn.setMinimumWidth(140)
        self.run_btn.clicked.connect(self._decrypt_all)
        self.delete_btn = QPushButton("Delete .iso")
        self.delete_btn.setMinimumWidth(140)
        self.delete_btn.setToolTip("Permanently delete the highlighted .iso (asks first)")
        self.delete_btn.clicked.connect(self._delete_selected)
        self.delete_btn.setEnabled(False)
        run_row = QHBoxLayout()
        run_row.addStretch(1)
        run_row.addWidget(self.run_btn)
        run_row.addWidget(self.delete_btn)
        run_row.addStretch(1)
        self.status = QLabel("")
        self.status.setStyleSheet("color: #9a9a9a;")

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.header)
        lay.addWidget(self.list)
        lay.addLayout(run_row)
        lay.addWidget(self.status, 0, Qt.AlignHCenter)
        lay.addStretch(1)

    # ------------------------------------------------------------- helpers --
    def _root(self) -> str:
        return self.cfg.get("save_path") or ""

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    def _save_exe(self):
        raw = self.exe_edit.text().strip()
        if not raw:
            return
        p = str(Path(raw).expanduser().resolve())
        self.exe_edit.setText(p)
        if not Path(p).is_file():
            log.error("ps3dec not found: %s", p)
            return
        if p != self.cfg.get("ps3dec"):
            try:
                save_setting("ps3dec", p)
            except OSError as e:
                log.error("Could not save ps3dec path: %s", e)
                return
            self.cfg["ps3dec"] = p
            log.info("ps3dec saved: %s", p)

    def _browse(self):
        start = self.exe_edit.text() or ""
        f, _ = QFileDialog.getOpenFileName(self, "ps3dec", start)
        if f:
            self.exe_edit.setText(str(Path(f)))
            self._save_exe()

    # ---------------------------------------------------------------- list --
    def refresh(self):
        self.list.clear()
        try:
            folder = ps3_folder(self._root())
        except Ps3Error as e:
            self.header.setText(str(e))
            self.run_btn.setEnabled(False)
            return
        isos = list_isos(folder)
        enc = [p for p in isos if not is_decrypted(p)]
        for p in isos:
            it = QListWidgetItem(p.name)
            it.setData(Qt.UserRole, str(p))
            it.setForeground(QColor("#6fcf7f" if is_decrypted(p) else "#f48771"))
            self.list.addItem(it)
        self.header.setText(f"{folder}   -   {len(isos)} .iso: {len(isos) - len(enc)} "
                            f"decrypted, {len(enc)} encrypted"
                            + ("" if folder.is_dir() else "   (folder does not exist)"))
        self.run_btn.setEnabled(bool(enc) and self.worker is None)
        self._update_delete()

    # -------------------------------------------------------------- delete --
    def _update_delete(self):
        self.delete_btn.setEnabled(bool(self.list.selectedItems()) and self.worker is None)

    def _delete_selected(self):
        items = self.list.selectedItems()
        if not items or self.worker:
            return
        path = Path(items[0].data(Qt.UserRole))
        try:
            folder = ps3_folder(self._root())
        except Ps3Error as e:
            QMessageBox.critical(self, "OneClick", str(e))
            return
        # Only .iso files that sit directly in the PS3 folder can be deleted from here.
        if path.parent != folder or path.suffix.casefold() != ".iso":
            log.error("Delete refused, not an .iso in %s: %s", folder, path)
            return
        try:
            size = human(path.stat().st_size)
        except OSError as e:
            QMessageBox.critical(self, "OneClick", f"{path.name}: {e}")
            self.refresh()
            return
        box = QMessageBox(QMessageBox.Warning, "Delete .iso",
                          f"Permanently delete this file?\n\n{path.name}  ({size})\n\n"
                          "It does not go to the Recycle Bin.",
                          QMessageBox.Yes | QMessageBox.No, self)
        box.setDefaultButton(QMessageBox.No)
        if box.exec() != QMessageBox.Yes:
            return
        try:
            path.unlink()
        except OSError as e:
            log.error("Delete %s: %s", path.name, e)
            QMessageBox.critical(self, "OneClick", f"Could not delete {path.name}:\n{e}")
            return
        log.info("DELETED %s", path)
        self.status.setText(f"Deleted {path.name}")
        self.refresh()

    # ------------------------------------------------------------- decrypt --
    def _decrypt_all(self):
        if self.worker:
            return
        try:
            exe = check_exe(self.cfg.get("ps3dec") or self.exe_edit.text().strip())
            cwd = bios_dir(self._root())   # --auto reads <that folder>/keys
            isos = [p for p in list_isos(ps3_folder(self._root())) if not is_decrypted(p)]
        except Ps3Error as e:
            log.error("Decrypt All: %s", e)
            QMessageBox.critical(self, "OneClick", str(e))
            return
        if not isos:
            return
        log.info("Decrypt All: %d encrypted .iso", len(isos))
        self._busy(True)
        w = DecryptWorker(exe, isos, cwd)
        w.status.connect(self.status.setText)
        w.file_done.connect(self.refresh)
        w.finished_all.connect(self._finished)
        self.worker = w
        w.start()

    def _finished(self, ok, failed):
        self.worker.wait()
        self.worker = None
        self._busy(False)
        self.refresh()
        msg = f"Decrypt All: {ok} decrypted, {failed} failed"
        log.info(msg)
        self.status.setText(msg + ("" if not failed else "  -  originals kept, see the log"))

    def _busy(self, on: bool):
        self.exe_edit.setEnabled(not on)
        self.run_btn.setEnabled(not on)
        self.delete_btn.setEnabled(False if on else bool(self.list.selectedItems()))

    def shutdown(self):
        """App exit: stop ps3dec; the current original is kept (partial output stays)."""
        if self.worker:
            self.worker.cancel()
            self.worker.wait(10000)
