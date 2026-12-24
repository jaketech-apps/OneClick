from __future__ import annotations

import logging
import sys
import zipfile
from pathlib import Path

import gdrive
import qbt
from common import (APP_NAME, ICON_PATH, LOCATIONS_PATH, find_launcher, find_sourcing_app,
                    launcher_candidates, LOG_PATH, LocationsError, launch_program, port_open,
                    launch_tool, load_config,
                    load_locations, save_path, save_setting, setup_logging, sources_dir)

log = setup_logging()

# Only these Folder A consoles have a zip that is unzipped after it is copied to its bios
# folder (value = subfolder it is unzipped into, "" = next to the zip). Nothing else is.
EXTRACT_ZIPS = {"ps3": "keys", "switch": ""}


def extract_zip(z: Path, into: str) -> None:
    """Unzip z into <its folder>/<into>, merging with what is there. If the zip already
    has a single top-level folder called <into>, it is unzipped next to the zip so the
    result is not <into>/<into>."""
    target = z.parent / into if into else z.parent
    with zipfile.ZipFile(z) as zf:
        tops = {n.replace("\\", "/").split("/")[0] for n in zf.namelist() if n.strip("/")}
        if into and tops == {into}:
            target = z.parent
        zf.extractall(target)
    log.info("Extracted %s -> %s", z.name, target)


def sync_folder_a(drive_root: list, root_dir: Path, on_action=None) -> tuple[int, int]:
    try:
        locations = load_locations()
    except LocationsError as e:
        log.error("Folder A skipped: %s", e)
        return 0, 1
    try:
        a = gdrive.find_subfolder(drive_root, "A")
    except gdrive.DriveError as e:
        log.warning("Folder A skipped: %s", e)
        return 0, 0

    by_folder = {loc.folder.casefold(): loc for loc in locations.values()}
    stats = {"done": 0, "failed": 0}
    written: dict[Path, str] = {}

    def put_files(files: list, here: str, dest_dir: Path) -> list[Path]:
        """Download Drive files into dest_dir. Returns the paths written."""
        if files:
            dest_dir.mkdir(parents=True, exist_ok=True)
        got = []
        for e in files:
            dest = dest_dir / gdrive.safe_filename(e.name)
            if dest in written:
                log.warning("%s: also in A/%s, overwritten by A/%s", dest.name, written[dest], here)
            try:
                n = gdrive.download_file(e.id, dest, check=False)
                written[dest] = here
                got.append(dest)
                stats["done"] += 1
                log.info("A/%s/%s -> %s  (%s bytes)", here, e.name, dest, f"{n:,}")
            except (gdrive.DriveError, OSError) as ex:
                log.error("A/%s/%s: %s", here, e.name, ex)
                stats["failed"] += 1
        return got

    def copy_files(src: gdrive.Entry, path: str, loc, rel: str = "", depth: int = 0) -> None:
        """Copy the files of A/<path>/<rel> to Root/<bios>/<rel>. Subfolders are only a
        guide to where files go: they are created on demand and merged into whatever
        already exists, never replaced."""
        items = gdrive.list_folder(src.id)
        files = [e for e in items if not e.is_folder]
        subs = [e for e in items if e.is_folder]
        here = f"{path}/{rel}".rstrip("/")
        if not loc.bios:
            if items and not rel:
                log.warning("A/%s: files but no bios path in %s; skipped", path, LOCATIONS_PATH.name)
            return
        dest_dir = root_dir / loc.bios
        if rel:
            dest_dir = dest_dir / rel
        got = put_files(files, here, dest_dir)
        # Only the zips just copied from this very folder, and only for the consoles
        # listed in EXTRACT_ZIPS; every other archive is left as it is.
        if not rel and loc.folder.casefold() in EXTRACT_ZIPS:
            for z in (g for g in got if g.suffix.lower() == ".zip"):
                try:
                    extract_zip(z, EXTRACT_ZIPS[loc.folder.casefold()])
                except (zipfile.BadZipFile, OSError) as ex:
                    log.error("Extract %s: %s", z.name, ex)
                    stats["failed"] += 1
        for sub in subs:
            if depth >= 12:
                log.warning("A/%s/%s: too deeply nested; skipped", here, sub.name)
                continue
            name = gdrive.safe_filename(sub.name)
            copy_files(sub, path, loc, f"{rel}/{name}".lstrip("/"), depth + 1)

    def walk(entries: list, prefix: str) -> None:
        loose = [e for e in entries if not e.is_folder]
        if loose:
            # Files directly inside A/wiiu where the dictionary only has 'wiiu/roms':
            # if exactly one entry lives below that folder, they belong to it.
            key = prefix.rstrip("/").casefold()
            below = [l for k, l in by_folder.items() if key and k.startswith(key + "/")]
            if len(below) == 1 and below[0].bios:
                put_files(loose, prefix.rstrip("/"), root_dir / below[0].bios)
            else:
                for e in loose:
                    log.warning("A/%s%s: file outside a known subfolder; skipped", prefix, e.name)
        for e in entries:
            if not e.is_folder:
                continue
            path = prefix + e.name
            key = path.casefold()
            loc = by_folder.get(key)
            if loc is not None:
                copy_files(e, path, loc)
                if loc.needs_action:
                    log.warning("%s: Action Required", loc.label)
                    if on_action:
                        on_action(loc)
            elif any(k.startswith(key + "/") for k in by_folder):
                walk(gdrive.list_folder(e.id), path + "/")
            else:
                log.warning("A/%s: not in %s; skipped", path, LOCATIONS_PATH.name)

    walk(gdrive.list_folder(a.id), "")
    log.info("Folder A: %d file(s) copied, %d failed", stats["done"], stats["failed"])
    return stats["done"], stats["failed"]


def run_job(cfg: dict, url: str, on_action=None) -> tuple[int, int, int]:
    """Whole workflow. Returns (added, skipped, failed)."""
    target = save_path(cfg)
    if not target:
        raise qbt.QbtError("No valid Root directory saved")
    client = qbt.connect(cfg["host"], int(cfg["port"]))
    qbt.preflight(client)

    fid, rkey = gdrive.parse_folder_url(url)
    root = gdrive.list_folder(fid, rkey)
    _, a_failed = sync_folder_a(root, Path(target), on_action)

    b = gdrive.find_subfolder(root, "B")
    entries = [e for e in gdrive.list_folder(b.id) if not e.is_folder
                and e.name.lower().endswith(".torrent")]
    log.info("Folder B: %d source file(s)", len(entries))

    dest = sources_dir(cfg)
    dest.mkdir(parents=True, exist_ok=True)

    added = skipped = 0
    failed = a_failed
    for e in entries:
        path = dest / gdrive.safe_filename(e.name)
        try:
            gdrive.download_file(e.id, path)
            log.info("Downloaded %s", path.name)
            if qbt.add_entry_all_disabled(client, path, target) == "added":
                added += 1
            else:
                skipped += 1
        except (gdrive.DriveError, qbt.QbtError, ValueError, OSError) as ex:
            log.error("%s: %s", e.name, ex)
            failed += 1
    log.info("DONE  added=%d  skipped=%d  failed=%d  -> %s", added, skipped, failed, dest)
    return added, skipped, failed


def check_seeding(cfg: dict, when: str, client=None) -> None:
    """Stop every seeding entry; never raises (used at launch and exit)."""
    try:
        client = client or qbt.connect(cfg["host"], int(cfg["port"]))
        qbt.stop_seeding(client)
    except Exception as e:  # noqa: BLE001
        log.warning("Seeding check at %s failed: %s", when, e)


# ------------------------------------------------------------------ CLI ---
def main_cli(url: str) -> int:
    cfg = load_config()
    if not save_path(cfg):
        log.error("No valid Root directory saved. Set one in the GUI first (Source tab).")
        return 1
    check_seeding(cfg, "launch")
    try:
        _, _, failed = run_job(cfg, url)
    except (qbt.QbtError, gdrive.DriveError) as e:
        log.error("%s", e)
        return 1
    finally:
        check_seeding(cfg, "exit")
    return 1 if failed else 0


# ------------------------------------------------------------------ GUI ---
def main_gui() -> int:
    from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
    from PySide6.QtGui import QColor, QFont, QIcon, QKeySequence, QPalette, QShortcut
    from PySide6.QtWidgets import (QApplication, QFileDialog, QGridLayout, QLabel, QLineEdit,
                                   QHBoxLayout, QMessageBox, QSizePolicy,
                                   QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout,
                                   QWidget)

    class LogSignal(QObject):
        line = Signal(str, int)

    class LogBridge(logging.Handler):
        def __init__(self):
            super().__init__(logging.INFO)
            self.sig = LogSignal()
            self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

        def emit(self, record):
            self.sig.line.emit(self.format(record), record.levelno)

    class Worker(QThread):
        finished_ok = Signal(bool)
        action = Signal(str, str)   # label, launcher script (queued to the GUI thread)

        def __init__(self, cfg, url):
            super().__init__()
            self.cfg, self.url = cfg, url

        def run(self):
            try:
                _, _, failed = run_job(self.cfg, self.url,
                                       lambda loc: self.action.emit(loc.label, loc.launcher))
                self.finished_ok.emit(failed == 0)
            except Exception as e:  # noqa: BLE001
                log.error("%s", e)
                log.debug("Traceback", exc_info=True)
                self.finished_ok.emit(False)

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    pal = QPalette()
    for role, c in {
        QPalette.Window: "#1e1e1e", QPalette.WindowText: "#d4d4d4",
        QPalette.Base: "#141414", QPalette.AlternateBase: "#252525",
        QPalette.Text: "#d4d4d4", QPalette.Button: "#2d2d2d",
        QPalette.ButtonText: "#d4d4d4", QPalette.Highlight: "#3a6ea5",
        QPalette.HighlightedText: "#ffffff", QPalette.ToolTipBase: "#2d2d2d",
        QPalette.ToolTipText: "#d4d4d4", QPalette.PlaceholderText: "#6a6a6a",
    }.items():
        pal.setColor(role, QColor(c))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#666666"))
    app.setPalette(pal)

    cfg = load_config()

    # sourcing app may be closed at launch: the Source tab shows its state and can start it.
    host, port = cfg["host"], int(cfg["port"])
    if port_open(host, port):
        check_seeding(cfg, "launch")
    app.aboutToQuit.connect(lambda: check_seeding(cfg, "exit"))

    app.setWindowIcon(QIcon(str(ICON_PATH)))
    win = QWidget()
    win.setWindowTitle(APP_NAME)
    win.resize(1000, 620)

    # Browser-style tab strip: darker bar, rounded tabs, active tab joins the page.
    tabs = QTabWidget(documentMode=True)
    tabs.tabBar().setExpanding(False)
    tabs.tabBar().setDrawBase(False)
    tabs.setStyleSheet("""
        QTabWidget::tab-bar { left: 6px; }
        QTabBar { background: #141414; }
        QTabBar::tab {
            background: #252525; color: #9a9a9a;
            min-width: 140px; padding: 7px 16px; margin: 6px 2px 0 0;
            border-top-left-radius: 8px; border-top-right-radius: 8px;
        }
        QTabBar::tab:hover:!selected { background: #2e2e2e; color: #d4d4d4; }
        QTabBar::tab:selected { background: #1e1e1e; color: #ffffff; }
    """)
    root = QVBoxLayout(win)
    root.setContentsMargins(0, 0, 0, 0)
    root.addWidget(tabs)

    # --- Source tab -------------------------------------------------------
    source = QWidget()
    url_edit = QLineEdit(placeholderText="Source link")
    root_edit = QLineEdit(cfg.get("save_path") or "", placeholderText="Root directory")
    browse = QPushButton("Browse")
    go = QPushButton("Save")
    go.setMinimumWidth(90)
    out = QPlainTextEdit(readOnly=True)
    out.setFont(QFont("Consolas" if sys.platform == "win32" else "Monospace", 9))
    out.setMaximumBlockCount(5000)

    form = QGridLayout()
    form.addWidget(QLabel("Source"), 0, 0)
    form.addWidget(url_edit, 0, 1, 1, 2)
    form.addWidget(QLabel("Root"), 1, 0)
    form.addWidget(root_edit, 1, 1)
    form.addWidget(browse, 1, 2)
    form.addWidget(go, 0, 3, 2, 1)   # spans both rows
    go.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
    form.setColumnStretch(1, 1)
    # Sourcing app status:  ● running / not running        [Launch Sourcing App]
    qb_dot = QLabel("●")
    qb_text = QLabel("")
    qb_launch = QPushButton("Launch Sourcing App")
    qb_row = QHBoxLayout()
    qb_row.addWidget(qb_dot)
    qb_row.addWidget(qb_text)
    qb_row.addStretch(1)
    qb_row.addWidget(qb_launch)

    actions = QVBoxLayout()            # "PS3: Action Required  [Launch] [Done]" rows
    actions.setSpacing(2)
    lay = QVBoxLayout(source)
    lay.addLayout(form)
    lay.addLayout(qb_row)
    lay.addLayout(actions)
    lay.addWidget(out, 1)
    tabs.addTab(source, "Source")

    qb_state = {"up": None}

    def refresh_qb():
        up = port_open(host, port)
        color = "#6fcf7f" if up else "#f48771"
        qb_dot.setStyleSheet(f"color: {color}; font-size: 16px;")
        qb_text.setText("Sourcing app running" if up else "Sourcing app not running")
        qb_launch.setEnabled(not up)
        if up and qb_state["up"] is False:   # just came up: stop anything that is seeding
            check_seeding(cfg, "sourcing app start")
        qb_state["up"] = up

    def launch_qb():
        exe = find_sourcing_app()
        if exe is None:
            log.error("Sourcing app executable not found; start it manually")
            QMessageBox.warning(win, APP_NAME, "Sourcing app executable not found; start it manually.")
            return
        try:
            launch_program(exe)
            log.info("Launched %s", exe)
        except OSError as e:
            log.error("Sourcing app: %s", e)

    qb_launch.clicked.connect(launch_qb)
    qb_timer = QTimer(win)
    qb_timer.timeout.connect(refresh_qb)
    qb_timer.start(2000)
    refresh_qb()

    def clear_actions():
        while actions.count():
            item = actions.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def add_action(label: str, launcher: str):
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        text = QLabel(f"{label}: Action Required")
        text.setStyleSheet("color: #d7ba7d; font-weight: bold;")
        text.setMinimumWidth(200)   # keeps Launch/Done aligned across rows
        launch = QPushButton("Launch")
        finish = QPushButton("Done")
        if not launcher:
            launch.setEnabled(False)
            launch.setToolTip(f"No launcher set for {label} in {LOCATIONS_PATH.name}")
        else:
            found = find_launcher(cfg["save_path"], launcher)
            launch.setToolTip(str(found or launcher_candidates(cfg["save_path"], launcher)[0]))

        def do_launch():
            try:
                path = launch_tool(cfg["save_path"], launcher)
                log.info("Launched %s", path)
            except OSError as e:
                log.error("%s: %s", label, e)

        def do_done():
            text.setText(f"{label}: Action Required  ✓")
            text.setStyleSheet("color: #6fcf7f; font-weight: bold;")

        launch.clicked.connect(do_launch)
        finish.clicked.connect(do_done)
        h.addWidget(text)
        h.addWidget(launch)
        h.addWidget(finish)
        h.addStretch(1)
        actions.addWidget(row)

    def pick_root():
        d = QFileDialog.getExistingDirectory(win, "Root directory", root_edit.text() or "")
        if d:
            root_edit.setText(str(Path(d)))
    browse.clicked.connect(pick_root)

    # --- Content tab ------------------------------------------------------
    from content_tab import ContentTab
    content = ContentTab(lambda: qbt.connect(cfg["host"], int(cfg["port"])),
                         lambda: cfg["save_path"])
    tabs.addTab(content, "Content")
    tabs.currentChanged.connect(lambda i: tabs.widget(i) is content and content.refresh())

    # --- Downloads tab (polls itself while visible) ------------------------
    from downloads_tab import DownloadsTab
    from autounzip import AutoUnzip      # unzips finished downloads, in the background
    from success_tab import SuccessFeed, SuccessTab
    success = SuccessTab()
    feed = SuccessFeed()
    feed.title.connect(success.add)      # emitted from the unzip thread, shown on the GUI thread
    unzipper = AutoUnzip(lambda: qbt.connect(cfg["host"], int(cfg["port"])), feed.title.emit)
    unzipper.start(win)
    downloads = DownloadsTab(lambda: qbt.connect(cfg["host"], int(cfg["port"])))
    tabs.addTab(downloads, "Downloads")
    tabs.addTab(success, "Success")
    def run_started():                  # Content > Run: jump to Downloads at once
        downloads.status.setText("Applying selection ...")
        tabs.setCurrentWidget(downloads)
    content.started.connect(run_started)
    content.aborted.connect(lambda: tabs.setCurrentWidget(content))
    content.ran.connect(downloads.refresh)   # show the started entry immediately

    # --- ps3dec tab (needs the 'Sony - PlayStation 3' entry) ---------------
    import ps3_tab
    ps3 = ps3_tab.Ps3Tab(cfg)
    ps3_index = tabs.addTab(ps3, "ps3dec")
    app.aboutToQuit.connect(ps3.shutdown)

    for i in range(tabs.count()):  # Ctrl+1, Ctrl+2, ... (locked tabs ignored)
        QShortcut(QKeySequence(f"Ctrl+{i + 1}"), win,
                  activated=lambda i=i: tabs.isTabEnabled(i) and tabs.setCurrentIndex(i))

    def ps3_present() -> bool:
        try:
            return ps3_tab.has_entry(qbt.connect(cfg["host"], int(cfg["port"])))
        except Exception as e:  # noqa: BLE001
            log.debug("PS3 entry check failed: %s", e)
            return False

    def set_unlocked(on: bool):
        for i in range(1, tabs.count()):
            if i == ps3_index:
                continue
            tabs.setTabEnabled(i, on)
            tabs.setTabToolTip(i, "" if on else "Set a Root directory first")
        update_ps3_lock()

    def update_ps3_lock():
        if ps3.worker:   # never lock a running decrypt
            return
        root_ok = save_path(cfg) is not None
        on = root_ok and ps3_present()
        tabs.setTabEnabled(ps3_index, on)
        tabs.setTabToolTip(ps3_index, "" if on else (
            f"Needs the '{ps3_tab.PS3_ENTRY}' entry" if root_ok else "Set a Root directory first"))

    tabs.currentChanged.connect(lambda _i: update_ps3_lock())
    set_unlocked(save_path(cfg) is not None)

    colors = {logging.WARNING: "#d7ba7d", logging.ERROR: "#f48771", logging.CRITICAL: "#ff4040"}

    def append(text, level):
        c = colors.get(level, "#d4d4d4")
        out.appendHtml(f'<span style="color:{c}; white-space:pre">'
                       f'{text.replace("&", "&amp;").replace("<", "&lt;")}</span>')

    bridge = LogBridge()
    bridge.sig.line.connect(append, Qt.QueuedConnection)
    log.addHandler(bridge)

    state = {}

    def busy(on: bool):
        for w in (go, browse, url_edit, root_edit):
            w.setEnabled(not on)

    def save():
        if state.get("w"):
            return
        # 1) Root directory: must be an existing folder; saved to oneclick.json.
        raw = root_edit.text().strip()
        root = Path(raw).expanduser() if raw else None
        if root is None or not root.is_absolute() or not root.is_dir():
            log.error("Root directory must be an existing folder: %s", raw or "(empty)")
            return
        root = str(root.resolve())
        root_edit.setText(root)
        if root != cfg.get("save_path"):
            try:
                save_setting("save_path", root)
            except OSError as e:
                log.error("Could not save Root directory: %s", e)
                return
            cfg["save_path"] = root
            log.info("Root directory saved: %s", root)
        set_unlocked(True)

        # 2) Source link (optional): run sourcing into the Root directory.
        url = url_edit.text().strip()
        if not url:
            return
        busy(True)
        clear_actions()
        w = Worker(cfg, url)
        w.finished_ok.connect(done)
        w.action.connect(add_action)
        state["w"] = w
        w.start()

    def done(ok):
        state.pop("w").wait()
        busy(False)
        update_ps3_lock()   # the PS3 entry may have just been added
        append("OK" if ok else f"Finished with errors - see {LOG_PATH}",
               logging.INFO if ok else logging.ERROR)

    go.clicked.connect(save)

    win.show()
    url_edit.setFocus()

    try:
        locs = load_locations()
        log.info("Locations: %d mapping(s) from %s", len(locs), LOCATIONS_PATH.name)
    except LocationsError as e:
        log.error("%s", e)
        QMessageBox.warning(win, APP_NAME, str(e))
    return app.exec()


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("-psn")]
    return main_cli(args[0]) if args else main_gui()


if __name__ == "__main__":
    sys.exit(main())
