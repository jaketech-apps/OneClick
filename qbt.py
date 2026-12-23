"""qBittorrent side: connect, and add torrents with EVERY file disabled."""
from __future__ import annotations

import hashlib
import logging
import os
import time
import uuid
from pathlib import Path

import qbittorrentapi

log = logging.getLogger("OneClick")


class QbtError(Exception):
    pass


# ---------------------------------------------------------------- bencode ---
def _bdecode(data: bytes, i: int = 0):
    """Decode one bencoded value at i -> (value, end). A dict holding an
    'info' key also gets b'__info_raw__' = the exact info bytes (for hashing)."""
    c = data[i:i + 1]
    if c == b"i":
        end = data.index(b"e", i)
        return int(data[i + 1:end]), end + 1
    if c == b"l":
        i += 1
        out = []
        while data[i:i + 1] != b"e":
            v, i = _bdecode(data, i)
            out.append(v)
        return out, i + 1
    if c == b"d":
        i += 1
        out = {}
        while data[i:i + 1] != b"e":
            k, i = _bdecode(data, i)
            start = i
            v, i = _bdecode(data, i)
            out[k] = v
            if k == b"info":
                out[b"__info_raw__"] = data[start:i]
        return out, i + 1
    if c.isdigit():
        colon = data.index(b":", i)
        n = int(data[i:colon])
        return data[colon + 1:colon + 1 + n], colon + 1 + n
    raise ValueError(f"bad bencode at offset {i}")


def torrent_meta(path: Path) -> tuple[str, int, str]:
    """Return (qBittorrent torrent id, file count, name) for a .torrent file."""
    meta, _ = _bdecode(path.read_bytes())
    info = meta.get(b"info")
    raw = meta.get(b"__info_raw__")
    if not isinstance(info, dict) or raw is None:
        raise QbtError(f"{path.name}: not a valid .torrent (no info dict)")
    name = info.get(b"name", b"?").decode("utf-8", "replace")

    if b"pieces" in info:  # v1 or hybrid -> qBittorrent id is the v1 SHA-1
        thash = hashlib.sha1(raw).hexdigest()
        files = info.get(b"files")
        nfiles = (sum(1 for f in files if not _is_pad(f)) if isinstance(files, list) else 1)
    else:  # v2-only -> truncated SHA-256
        thash = hashlib.sha256(raw).hexdigest()[:40]
        nfiles = _count_v2_files(info.get(b"file tree", {}))
    return thash, nfiles, name


def _is_pad(f) -> bool:
    """BEP 47 padding file (qBittorrent hides these from its file list)."""
    return isinstance(f, dict) and b"p" in (f.get(b"attr") or b"")


def _count_v2_files(tree: dict) -> int:
    n = 0
    for k, v in tree.items():
        if k == b"" and isinstance(v, dict):
            if not _is_pad(v):
                n += 1
        elif isinstance(v, dict):
            n += _count_v2_files(v)
    return n


# -------------------------------------------------------------- client ---
def connect(host: str, port: int) -> qbittorrentapi.Client:
    client = qbittorrentapi.Client(host=host, port=port, REQUESTS_ARGS={"timeout": (5, 30)})
    try:
        client.auth_log_in()
    except qbittorrentapi.LoginFailed as e:
        raise QbtError(
            f"qBittorrent at {host}:{port} refused login. Enable "
            "'Bypass authentication for clients on localhost' in Web UI settings."
        ) from e
    except qbittorrentapi.APIConnectionError as e:
        raise QbtError(
            f"Cannot reach qBittorrent Web UI at {host}:{port}. "
            "Is qBittorrent running with the Web UI enabled?"
        ) from e
    log.info("Connected to qBittorrent %s (Web API %s) at %s:%s",
             client.app.version, client.app.web_api_version, host, port)
    return client


def preflight(client: qbittorrentapi.Client) -> None:
    prefs = client.app.preferences
    if prefs.get("preallocate_all"):
        raise QbtError(
            "qBittorrent has 'Pre-allocate disk space for all files' ON. "
            "Turn it off (Options > Downloads) - it could allocate full archives."
        )


def _find_by_tag(client, tag: str, timeout: float = 20.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = client.torrents_info(tag=tag)
        if found:
            if len(found) > 1:
                raise QbtError(f"{len(found)} torrents carry temp tag {tag}")
            return found[0]["hash"]
        time.sleep(0.25)
    raise QbtError(f"Torrent did not appear in qBittorrent within {timeout:.0f}s")


def _wait_for_files(client, thash: str, expected: int, timeout: float = 20.0) -> list:
    """File list once it has `expected` entries; `expected` is only a hint, so a
    non-empty list that stays unchanged for 2s is accepted too."""
    deadline = time.monotonic() + timeout
    last, stable_since = -1, None
    while time.monotonic() < deadline:
        files = client.torrents_files(torrent_hash=thash)
        if files and len(files) >= expected:
            return files
        if files and len(files) == last:
            if time.monotonic() - stable_since >= 2.0:
                log.warning("Expected %d files, qBittorrent lists %d; using its list",
                            expected, len(files))
                return files
        else:
            last, stable_since = len(files), time.monotonic()
        time.sleep(0.25)
    raise QbtError(f"File list of {thash} not available within {timeout:.0f}s")


def common_folder_parts(file_names: list[str]) -> list[str]:
    """'A/B/C/x', 'A/B/C/d/y' -> ['A', 'B', 'C'] (deepest folder holding all)."""
    dirs = [n.replace("\\", "/").split("/")[:-1] for n in file_names]
    if not dirs:
        return []
    common = dirs[0]
    for d in dirs[1:]:
        i = 0
        while i < min(len(common), len(d)) and common[i] == d[i]:
            i += 1
        common = common[:i]
    return common


def deepest_common_folder(file_names: list[str]) -> str | None:
    """'A/B/C/x', 'A/B/C/d/y' -> 'C'. None if the files share no folder."""
    parts = common_folder_parts(file_names)
    return parts[-1] if parts else None


# --- Wii U exception ---------------------------------------------------------
# The Wii U torrent is laid out as  <folder>/<3 subfolders>; the one whose name starts
# with 'nintendo-wii-u-u' holds a LIST folder, and LIST is the real content. The entry
# is therefore named after the dictionary title instead of its deepest folder, and only
# the files inside LIST are offered (the other subfolders stay disabled, never shown).
WIIU_ENTRY = "Nintendo - Wii U"
WIIU_FOLDER_START = "nintendo-wii-u-u"
WIIU_LIST = "LIST"


def wiiu_prefix(names: list[str]) -> str | None:
    """'<...>/nintendo-wii-u-uXYZ/LIST/' if any file sits inside such a folder, else None."""
    for n in sorted(n.replace("\\", "/") for n in names):
        parts = n.split("/")
        for i, seg in enumerate(parts[:-1]):
            if (seg.casefold().startswith(WIIU_FOLDER_START) and i + 1 < len(parts) - 1
                    and parts[i + 1] == WIIU_LIST):
                return "/".join(parts[:i + 2]) + "/"
    return None


def in_scope(names: list[str], entry: str) -> list[bool]:
    """Which files of this entry the user may pick. Everything, except for the Wii U
    torrent: only files inside LIST, plus files already moved out of it by a Run
    (those no longer start with the torrent's original top folder)."""
    names = [n.replace("\\", "/") for n in names]
    prefix = wiiu_prefix(names)
    if prefix is None:
        if entry == WIIU_ENTRY:   # every LIST file was already flattened
            return ["/" not in n for n in names]
        return [True] * len(names)
    root = prefix.split("/")[0] + "/"
    return [n.startswith(prefix) or not n.startswith(root) for n in names]


def entry_title(name: str, file_names: list[str]) -> str:
    """The title used for the dictionary lookup (Wii U is recognised by its files)."""
    return WIIU_ENTRY if wiiu_prefix(file_names) else name


SEEDING_STATES = {"uploading", "stalledUP", "queuedUP", "forcedUP"}

# Permanent tag on every entry the Source tab adds. The rest of the app only
# ever sees/touches entries carrying it; anything else in qBittorrent is ignored.
TAG = "OneClick"


def own_torrents(client: qbittorrentapi.Client) -> list:
    return client.torrents_info(tag=TAG)


def stop_seeding(client: qbittorrentapi.Client) -> list[str]:
    """Stop every OneClick entry that is seeding. Returns the names stopped."""
    seeding = [t for t in own_torrents(client) if t["state"] in SEEDING_STATES]
    if seeding:
        client.torrents_stop(torrent_hashes=[t["hash"] for t in seeding])
        for t in seeding:
            log.info("STOPPED %s (finished, was seeding)", t["name"])
    return [t["name"] for t in seeding]


def short_names(names: list[str], entry: str) -> list[str]:
    """File paths as shown to the user: relative to the entry's own folder
    ('A/B/Nintendo - Game Boy/sub/x' -> 'sub/x', flattened 'x' stays 'x').
    Falls back to stripping the deepest common folder when the entry name
    does not appear in the paths."""
    names = [n.replace("\\", "/") for n in names]
    prefix = wiiu_prefix(names)
    if prefix:
        return [n[len(prefix):] if n.startswith(prefix) else n for n in names]
    marker = f"/{entry}/"
    if any(marker in "/" + n for n in names):
        return [("/" + n).split(marker, 1)[1] if marker in "/" + n else n for n in names]
    prefix = "/".join(common_folder_parts(names))
    cut = len(prefix) + 1 if prefix else 0
    return [n[cut:] for n in names]


def _same_path(a: str, b: str) -> bool:
    norm = lambda p: os.path.normcase(os.path.normpath(p))  # noqa: E731
    return norm(a) == norm(b)


def route_and_flatten(client: qbittorrentapi.Client, thash: str, root: str,
                      locations: dict, selected: list[int]) -> Path:
    """Send the entry to Root/roms/<folder from locations.json> and rename each
    selected file to its bare name, so it lands directly in that folder.
    Raises QbtError if the entry's title has no location."""
    from common import location_for  # local import: common is GUI/CLI shared

    info = client.torrents_info(torrent_hashes=thash)
    if not info:
        raise QbtError("Entry no longer in qBittorrent")
    t = info[0]
    all_files = client.torrents_files(torrent_hash=thash)
    title = entry_title(t["name"], [f["name"] for f in all_files])
    loc = location_for(title, locations)
    if loc is None:
        raise QbtError(f"No location for '{title}' in locations.json; not started")

    dest = Path(root) / "roms" / loc.folder
    dest.mkdir(parents=True, exist_ok=True)
    if not _same_path(t["save_path"], str(dest)):
        client.torrents_set_auto_management(enable=False, torrent_hashes=thash)
        client.torrents_set_location(location=str(dest), torrent_hashes=thash)
        log.info("%s -> %s", t["name"], dest)

    files = all_files
    by_index = {f.get("index", i): f["name"].replace("\\", "/") for i, f in enumerate(files)}
    short = dict(zip(by_index, short_names(list(by_index.values()), t["name"])))
    used = {n.casefold() for n in by_index.values()}
    wanted = {}
    for idx in selected:
        name = by_index.get(idx)
        if not name or "/" not in name:
            continue
        base = name.rsplit("/", 1)[1]
        target = base
        if base.casefold() in used:
            # Name clash: keep the smallest subfolder path below the entry's folder.
            target = short[idx]
            if target == name or target.casefold() in used:
                continue
            log.warning("%s: another file already has that name; kept as %s", base, target)
        client.torrents_rename_file(torrent_hash=thash, old_path=name, new_path=target)
        used.discard(name.casefold())
        used.add(target.casefold())
        wanted[idx] = target

    # Renames are applied asynchronously; confirm before the download starts.
    deadline = time.monotonic() + 10
    while wanted and time.monotonic() < deadline:
        now = {f.get("index", i): f["name"].replace("\\", "/")
               for i, f in enumerate(client.torrents_files(torrent_hash=thash))}
        wanted = {i: n for i, n in wanted.items() if now.get(i) != n}
        if wanted:
            time.sleep(0.2)
    if wanted:
        raise QbtError(f"{len(wanted)} file(s) could not be moved out of their subfolders")
    return dest


def apply_selection(client: qbittorrentapi.Client, thash: str,
                    checked: dict[int, bool]) -> tuple[int, int]:
    """Make qBittorrent's selection match `checked` (file index -> selected).
    Checked files at priority 0 go to Normal (1); files already selected keep
    their priority. Unchecked files go to 0. Returns (n_selected, n_deselected)."""
    files = client.torrents_files(torrent_hash=thash)
    prio = {f.get("index", i): f["priority"] for i, f in enumerate(files)}
    turn_on = [i for i, on in checked.items() if on and prio.get(i) == 0]
    turn_off = [i for i, on in checked.items() if not on and prio.get(i, 0) != 0]
    if turn_on:
        client.torrents_file_priority(torrent_hash=thash, file_ids=turn_on, priority=1)
    if turn_off:
        client.torrents_file_priority(torrent_hash=thash, file_ids=turn_off, priority=0)

    after = {f.get("index", i): f["priority"]
             for i, f in enumerate(client.torrents_files(torrent_hash=thash))}
    wrong = [i for i, on in checked.items() if (after.get(i, 0) != 0) != on]
    if wrong:
        raise QbtError(f"{len(wrong)} file(s) did not take the new selection")
    return len(turn_on), len(turn_off)


def add_torrent_all_disabled(client: qbittorrentapi.Client, path: Path,
                             save_path: str | None = None) -> str:
    """Add a .torrent stopped, set every file to 'Do not download', verify,
    then rename the entry to its deepest common folder.

    Returns 'added' or 'skipped'. Raises QbtError on failure; on a failed
    verification the torrent is removed again (content files untouched).
    """
    thash, nfiles, name = torrent_meta(path)

    if client.torrents_info(torrent_hashes=thash):
        log.warning("SKIP %s: already in qBittorrent (%s), left untouched", path.name, thash)
        return "skipped"

    tag = f"oneclick-tmp-{uuid.uuid4().hex[:12]}"
    extra = {"save_path": save_path, "use_auto_torrent_management": False} if save_path else {}
    res = client.torrents_add(torrent_files=str(path), is_stopped=True, tags=[tag, TAG], **extra)
    if isinstance(res, str) and res.strip().lower().startswith("fail"):
        client.torrents_delete_tags(tags=tag)
        raise QbtError(f"qBittorrent rejected {path.name}")

    try:
        found = _find_by_tag(client, tag)
        if found != thash:
            log.debug("Computed id %s, qBittorrent id %s; using qBittorrent's", thash, found)
            thash = found
        files = _wait_for_files(client, thash, nfiles)
        ids = [f.get("index", i) for i, f in enumerate(files)]
        client.torrents_file_priority(torrent_hash=thash, file_ids=ids, priority=0)

        check = client.torrents_files(torrent_hash=thash)
        bad = [f["name"] for f in check if f.get("priority") != 0]
        if bad or len(check) != len(ids):
            raise QbtError(f"{len(bad)} file(s) still enabled, e.g. {bad[:3]}")

        client.torrents_stop(torrent_hashes=thash)  # stay stopped regardless
    except Exception as e:
        log.error("FAILED %s: %s -> removing torrent (content kept)", path.name, e)
        try:
            client.torrents_delete(torrent_hashes=thash, delete_files=False)
        except Exception as e2:  # noqa: BLE001
            log.critical("Could NOT remove %s (%s): %s. STOP IT MANUALLY.", name, thash, e2)
        raise QbtError(str(e)) from e
    finally:
        try:
            client.torrents_delete_tags(tags=tag)  # also strips it from the torrent
        except Exception as e3:  # noqa: BLE001
            log.debug("Could not delete temp tag %s: %s", tag, e3)

    names = [f["name"] for f in check]
    new_name = WIIU_ENTRY if wiiu_prefix(names) else deepest_common_folder(names)
    if new_name and new_name != name:
        try:
            client.torrents_rename(torrent_hash=thash, new_torrent_name=new_name)
            name = new_name
        except Exception as e:  # noqa: BLE001 - cosmetic, files are already safe
            log.warning("Could not rename %s to %s: %s", name, new_name, e)

    where = save_path or "qBittorrent default folder"
    log.info("ADDED %s: %d file(s), all disabled, stopped -> %s", name, len(ids), where)
    return "added"
