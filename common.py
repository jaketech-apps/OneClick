"""Shared paths, config and logging."""
from __future__ import annotations

import json
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP_NAME = "OneClick"


def app_dir() -> Path:
    """Folder the user sees the program in (exe / AppImage / script)."""
    appimage = os.environ.get("APPIMAGE")  # set by the AppImage runtime
    if appimage:
        return Path(appimage).resolve().parent
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = app_dir()
CONFIG_PATH = APP_DIR / "oneclick.json"
LOG_PATH = APP_DIR / "oneclick.log"

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8080,
    "sources_dir": "Sources",  # relative to APP_DIR, or absolute
    "save_path": "",           # where qBittorrent stores content; "" = qBittorrent default
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except Exception as e:  # noqa: BLE001
        logging.getLogger(APP_NAME).warning("Ignoring bad config %s: %s", CONFIG_PATH, e)
    return cfg


def save_setting(key: str, value) -> None:
    """Write one key into oneclick.json, keeping whatever else is in it."""
    data = {}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            data = {}
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    data[key] = value
    CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def sources_dir(cfg: dict) -> Path:
    p = Path(cfg["sources_dir"])
    return p if p.is_absolute() else APP_DIR / p


def save_path(cfg: dict) -> str | None:
    """The Root directory (absolute), or None if unset or not an existing folder."""
    raw = str(cfg.get("save_path") or "").strip()
    if not raw:
        return None
    p = Path(raw).expanduser()
    p = p if p.is_absolute() else APP_DIR / p
    return str(p) if p.is_dir() else None


LOCATIONS_PATH = APP_DIR / "locations.json"


class LocationsError(Exception):
    pass


def load_locations() -> dict[str, str]:
    """Read locations.json: {"entry title": "relative/folder"}. Missing file -> {}.
    Raises LocationsError with a precise message on any mistake."""
    try:
        text = LOCATIONS_PATH.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise LocationsError(f"{LOCATIONS_PATH.name} line {e.lineno} col {e.colno}: {e.msg}") from e
    if not isinstance(data, dict):
        raise LocationsError(f"{LOCATIONS_PATH.name} must be one {{...}} object of title: folder")

    out, seen = {}, {}
    for title, folder in data.items():
        if not isinstance(folder, str) or not folder.strip():
            raise LocationsError(f"{LOCATIONS_PATH.name}: '{title}' needs a folder name")
        folder = folder.strip().replace("\\", "/").strip("/")
        parts = folder.split("/")
        if Path(folder).is_absolute() or ":" in folder or ".." in parts or "" in parts:
            raise LocationsError(f"{LOCATIONS_PATH.name}: '{title}' -> '{folder}' must be a "
                                 "plain relative folder (no drive, no '..')")
        key = title.strip().casefold()
        if key in seen:
            raise LocationsError(f"{LOCATIONS_PATH.name}: '{title}' duplicates '{seen[key]}'")
        seen[key] = title
        out[title.strip()] = folder
    return out


def location_for(title: str, locations: dict[str, str]) -> str | None:
    """Exact title (case-insensitive) first; else the longest key contained in
    the title, so 'Game Boy Color' never falls into 'Game Boy'."""
    t = title.strip().casefold()
    for k, v in locations.items():
        if k.casefold() == t:
            return v
    hits = [k for k in locations if k.casefold() in t]
    return locations[max(hits, key=len)] if hits else None


def setup_logging() -> logging.Logger:
    log = logging.getLogger(APP_NAME)
    if log.handlers:
        return log
    log.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")

    console = logging.StreamHandler()  # no-op stream in windowed exe is fine
    console.setLevel(logging.INFO)
    console.setFormatter(fmt)
    if sys.stderr is not None:
        log.addHandler(console)

    try:
        fh = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except OSError as e:
        log.warning("File logging disabled (%s): %s", LOG_PATH, e)
    return log
