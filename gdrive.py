"""Minimal public Google Drive folder reader (stdlib only, no API key).

Lists a folder through Drive's `embeddedfolderview` page and downloads files
through the `usercontent` download endpoint.
"""
from __future__ import annotations

import html
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("OneClick")

UA = "Mozilla/5.0 (OneClick)"
TIMEOUT = 30


class DriveError(Exception):
    pass


@dataclass
class Entry:
    id: str
    name: str
    is_folder: bool


def parse_folder_url(url: str) -> tuple[str, str | None]:
    """Return (folder_id, resource_key) from a folder link or a bare ID."""
    url = url.strip()
    if re.fullmatch(r"[\w-]{10,}", url):
        return url, None
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    m = re.search(r"/folders/([\w-]+)", parsed.path)
    fid = m.group(1) if m else (qs.get("id") or [None])[0]
    if not fid:
        raise DriveError(f"Could not find a folder ID in: {url}")
    return fid, (qs.get("resourcekey") or [None])[0]


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read()
    except Exception as e:  # noqa: BLE001
        raise DriveError(f"HTTP request failed: {url} ({e})") from e


_ENTRY_RE = re.compile(
    r'id="entry-([\w-]+)".*?<a href="([^"]+)".*?class="flip-entry-title">(.*?)</div>',
    re.S,
)


def list_folder(folder_id: str, resource_key: str | None = None) -> list[Entry]:
    q = {"id": folder_id}
    if resource_key:
        q["resourcekey"] = resource_key
    page = _get("https://drive.google.com/embeddedfolderview?" + urllib.parse.urlencode(q))
    text = page.decode("utf-8", "replace")
    entries = [
        Entry(fid, html.unescape(title).strip(), "/folders/" in href)
        for fid, href, title in _ENTRY_RE.findall(text)
    ]
    if not entries and "flip-entry" not in text:
        raise DriveError(
            "Folder is empty, not public, or Drive changed its page format "
            f"(folder id {folder_id})."
        )
    log.debug("Drive folder %s: %d entries", folder_id, len(entries))
    return entries


def find_subfolder(entries: list[Entry], name: str) -> Entry:
    for e in entries:
        if e.is_folder and e.name == name:
            return e
    for e in entries:  # tolerate case differences
        if e.is_folder and e.name.lower() == name.lower():
            return e
    names = ", ".join(e.name for e in entries if e.is_folder) or "none"
    raise DriveError(f"Subfolder '{name}' not found (folders present: {names})")


def download_file(file_id: str, dest: Path) -> None:
    url = "https://drive.usercontent.google.com/download?" + urllib.parse.urlencode(
        {"id": file_id, "export": "download", "confirm": "t"}
    )
    data = _get(url)
    if data[:1] != b"d":  # every .torrent is a bencoded dict
        raise DriveError(f"Download of {dest.name} did not return a torrent (got HTML/quota page?)")
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(dest)


def safe_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "unnamed.torrent"
