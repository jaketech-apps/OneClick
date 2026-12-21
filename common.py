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


def sources_dir(cfg: dict) -> Path:
    p = Path(cfg["sources_dir"])
    return p if p.is_absolute() else APP_DIR / p


def save_path(cfg: dict) -> str | None:
    raw = str(cfg.get("save_path") or "").strip()
    if not raw:
        return None
    p = Path(raw).expanduser()
    return str(p if p.is_absolute() else APP_DIR / p)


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
