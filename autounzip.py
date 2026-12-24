"""Unzips finished downloads in the background.

Every complete .zip of a OneClick entry is unzipped into its console folder and then
removed, except for consoles whose emulator reads .zip directly (KEEP_ZIP). The zip is
then unselected in the sourcing app so it is not downloaded again.
"""
from __future__ import annotations

import logging
import threading
import zipfile
from pathlib import Path

import qbt
from common import LocationsError, load_locations, location_for

log = logging.getLogger("OneClick")

# Dictionary folders whose games stay as .zip (NES, SNES, N64, NDS, Genesis, Arcade).
KEEP_ZIP = {"nes", "snes", "n64", "nds", "genesis", "arcade"}
# Always unzipped into a folder of their own (an "app folder" per title).
OWN_FOLDER = {"psvita"}

POLL_SECONDS = 10


def unzip_title(zip_path: Path, console_dir: Path, own_folder: bool) -> Path:
    """Unzip into console_dir and return where the content went:
    - a zip that is one top-level folder: that folder lands in console_dir as it is;
    - a zip with a single file (and not own_folder): the file lands in console_dir;
    - anything else: console_dir/<zip name>/ (keeps loose files of many titles apart)."""
    with zipfile.ZipFile(zip_path) as zf:
        members = [n.replace("\\", "/") for n in zf.namelist() if n.strip("/")]
        files = [n for n in members if not n.endswith("/")]
        tops = {n.split("/")[0] for n in members}
        one_folder = len(tops) == 1 and all("/" in n for n in files) and bool(files)
        if one_folder or (len(files) == 1 and not own_folder):
            target = console_dir
        else:
            target = console_dir / zip_path.stem
        target.mkdir(parents=True, exist_ok=True)
        zf.extractall(target)   # also strips '..' and absolute member paths
    return target


class AutoUnzip:
    def __init__(self, client_factory):
        self._factory = client_factory
        self._client = None
        self._busy = threading.Lock()
        self._bad: set[str] = set()       # zips that failed once; not retried every tick
        self._undeleted: set[str] = set() # extracted, zip still locked by the sourcing app
        self._timer = None

    def start(self, parent=None):
        from PySide6.QtCore import QTimer
        self._timer = QTimer(parent, interval=POLL_SECONDS * 1000)
        self._timer.timeout.connect(self.kick)
        self._timer.start()

    def kick(self):
        """Run one pass in a thread unless the previous one is still going."""
        if self._busy.locked():
            return
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        if not self._busy.acquire(blocking=False):
            return
        try:
            if self._client is None:
                self._client = self._factory()
            self.process(self._client)
        except Exception as e:  # noqa: BLE001  (sourcing app closed, etc.)
            self._client = None   # reconnect on the next pass
            log.debug("Auto unzip pass skipped: %s", e)
        finally:
            self._busy.release()

    def process(self, client) -> int:
        """One pass; returns how many zips were unzipped."""
        try:
            locations = load_locations()
        except LocationsError:
            return 0
        done = 0
        for t in qbt.own_entries(client):
            if not t.get("completed"):
                continue
            h = t["hash"]
            files = client.torrents_files(torrent_hash=h)
            title = qbt.entry_title(t["name"], [f["name"] for f in files])
            loc = location_for(title, locations)
            if loc is None or loc.folder.casefold() in KEEP_ZIP:
                continue
            console_dir = Path(t["save_path"])
            removed = []
            for i, f in enumerate(files):
                name = f["name"].replace("\\", "/")
                if not (f["priority"] and f["progress"] >= 1 and name.lower().endswith(".zip")):
                    continue
                path = console_dir / name
                key = str(path)
                if key in self._bad or not path.is_file():
                    continue
                if key not in self._undeleted:
                    try:
                        where = unzip_title(path, path.parent,
                                            loc.folder.casefold() in OWN_FOLDER)
                    except (zipfile.BadZipFile, OSError) as e:
                        log.error("Unzip %s: %s", path.name, e)
                        self._bad.add(key)
                        continue
                    log.info("UNZIPPED %s -> %s", path.name, where)
                    done += 1
                try:
                    path.unlink()
                    self._undeleted.discard(key)
                    removed.append(f.get("index", i))
                except OSError as e:
                    self._undeleted.add(key)   # retry the delete next pass
                    log.debug("Cannot remove %s yet: %s", path.name, e)
            if removed:
                try:
                    qbt.apply_selection(client, h, {idx: False for idx in removed})
                    if not any(f["priority"] for f in client.torrents_files(torrent_hash=h)):
                        client.torrents_stop(torrent_hashes=h)
                except Exception as e:  # noqa: BLE001
                    log.warning("%s: could not unselect unzipped file(s): %s", t["name"], e)
        return done
