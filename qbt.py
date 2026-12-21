"""qBittorrent side: connect, and add torrents with EVERY file disabled."""
from __future__ import annotations

import hashlib
import logging
import time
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
        nfiles = len(info[b"files"]) if b"files" in info else 1
    else:  # v2-only -> truncated SHA-256
        thash = hashlib.sha256(raw).hexdigest()[:40]
        nfiles = _count_v2_files(info.get(b"file tree", {}))
    return thash, nfiles, name


def _count_v2_files(tree: dict) -> int:
    n = 0
    for k, v in tree.items():
        if k == b"" and isinstance(v, dict):
            if v.get(b"attr", b"").find(b"p") < 0:  # skip padding files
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


def _wait_for_files(client, thash: str, nfiles: int, timeout: float = 20.0) -> list:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if client.torrents_info(torrent_hashes=thash):
            files = client.torrents_files(torrent_hash=thash)
            if len(files) >= nfiles:
                return files
        time.sleep(0.25)
    raise QbtError(f"Torrent {thash} did not appear in qBittorrent within {timeout:.0f}s")


def add_torrent_all_disabled(client: qbittorrentapi.Client, path: Path) -> str:
    """Add a .torrent stopped, set every file to 'Do not download', verify.

    Returns 'added' or 'skipped'. Raises QbtError on failure; on a failed
    verification the torrent is removed again (content files untouched).
    """
    thash, nfiles, name = torrent_meta(path)

    if client.torrents_info(torrent_hashes=thash):
        log.warning("SKIP %s: already in qBittorrent (%s), left untouched", path.name, thash)
        return "skipped"

    res = client.torrents_add(torrent_files=str(path), is_stopped=True)
    if isinstance(res, str) and res.strip().lower().startswith("fail"):
        raise QbtError(f"qBittorrent rejected {path.name}")

    try:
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
        raise QbtError(f"{path.name}: {e}") from e

    log.info("ADDED %s: %d file(s), all disabled, stopped", name, len(ids))
    return "added"
