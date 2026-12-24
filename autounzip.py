"""Unzips finished downloads in the background.

Every complete .zip of a OneClick entry is unzipped into its console folder and then
removed, except for consoles whose emulator reads .zip directly (KEEP_ZIP). The zip is
then unselected in the sourcing app so it is not downloaded again.
"""
from __future__ import annotations

import logging
import threading
import time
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
FAIL_LIMIT = 3   # unchanged failures in a row before a zip is reported as broken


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
    def __init__(self, client_factory, on_success=None):
        self._factory = client_factory
        self._on_success = on_success     # called (from the worker thread) with the title
        self._seen: set[tuple[str, int]] = set()   # finished files already counted
        self._primed = False              # first full pass done (baseline of finished files)
        self._client = None
        self._busy = threading.Lock()
        self._fails: dict[str, tuple] = {}  # zip -> (consecutive failures, file signature)
        self._last: dict[str, tuple] = {}   # entry -> (completed bytes, state) at its last scan
        self._not_before: dict[str, float] = {}
        self._rescan: set[str] = set()      # entries with retries pending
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

    def _needs_scan(self, t: dict) -> bool:
        """An entry's file list is only fetched when something may have changed (bytes
        done or state moved), still has retries pending, or was never looked at. Listing
        a 20,000-file entry every pass is what made the app sluggish."""
        h = t["hash"]
        if h in self._rescan or h not in self._last:
            return True
        if time.monotonic() < self._not_before.get(h, 0):
            return False
        return self._last[h] != (t.get("completed"), t.get("state"))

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
            if not self._needs_scan(t):
                continue
            t0 = time.monotonic()
            files = client.torrents_files(torrent_hash=h, SIMPLE_RESPONSES=True)
            title = qbt.entry_title(t["name"], [f["name"] for f in files])
            loc = location_for(title, locations)
            unzip_here = loc is not None and loc.folder.casefold() not in KEEP_ZIP
            console_dir = Path(t["save_path"])
            removed = []
            retry = False
            for i, f in enumerate(files):
                name = f["name"].replace("\\", "/")
                if not (f["priority"] and f["progress"] >= 1):
                    continue
                idx = f.get("index", i)
                path = console_dir / name
                key = str(path)
                if not (unzip_here and name.lower().endswith(".zip")):
                    # Finished and left as it is: a success, once. What was already finished
                    # when the app started is not announced again.
                    if (h, idx) not in self._seen:
                        self._seen.add((h, idx))
                        # .bin always comes with a partner file (.cue): announce only that one
                        if self._primed and path.suffix.lower() != ".bin":
                            self._success(path.stem)
                    continue
                if not path.is_file():
                    continue
                if key not in self._undeleted:
                    if not self._unzip(path, f.get("size"), loc.folder.casefold() in OWN_FOLDER):
                        retry = retry or key in self._fails and self._fails[key][0] < FAIL_LIMIT
                        continue
                    done += 1
                    self._success(path.stem)   # only now: downloaded AND extracted
                try:
                    path.unlink()
                    self._undeleted.discard(key)
                    removed.append(idx)
                except OSError as e:
                    self._undeleted.add(key)   # retry the delete next pass
                    retry = True
                    log.debug("Cannot remove %s yet: %s", path.name, e)
            if removed:
                try:
                    qbt.apply_selection(client, h, {idx: False for idx in removed})
                    left = client.torrents_files(torrent_hash=h, SIMPLE_RESPONSES=True)
                    if not any(f["priority"] for f in left):
                        client.torrents_stop(torrent_hashes=h)
                except Exception as e:  # noqa: BLE001
                    log.warning("%s: could not unselect unzipped file(s): %s", t["name"], e)
            if retry or self._undeleted:
                self._rescan.add(h)
            else:
                self._rescan.discard(h)
            self._last[h] = (t.get("completed"), t.get("state"))
            # Leave the sourcing app alone for a while after a long listing.
            self._not_before[h] = time.monotonic() + 10 * (time.monotonic() - t0)
        self._primed = True
        return done

    def _unzip(self, path: Path, expected_size, own_folder: bool) -> bool:
        """Unzip one finished file. A zip that is not readable yet (the sourcing app is
        still writing or moving it just as the download completes) is retried on the next
        passes and only reported once it keeps failing unchanged."""
        key = str(path)
        try:
            st = path.stat()
            if expected_size is not None and st.st_size != expected_size:
                self._fails[key] = (0, None)   # still being finalised
                return False
            where = unzip_title(path, path.parent, own_folder)
        except Exception as e:  # noqa: BLE001  (bad zip, unsupported method, password, disk ...)
            try:
                st = path.stat()
                sig = (st.st_size, st.st_mtime_ns)
            except OSError:
                sig = None
            count, last = self._fails.get(key, (0, None))
            count = count + 1 if sig == last else 1
            self._fails[key] = (count, sig)
            if count == FAIL_LIMIT:
                log.error("Unzip %s: %s: %s", path.name, type(e).__name__, e)
            return False
        self._fails.pop(key, None)
        log.info("UNZIPPED %s -> %s", path.name, where)
        return True

    def _success(self, title: str) -> None:
        log.info("SUCCESS %s", title)
        if self._on_success:
            self._on_success(title)
