"""Shared paths, config and logging."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import NamedTuple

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
LOGS_DIR = APP_DIR / "logs"
LOG_PATH = LOGS_DIR / "oneclick.log"

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8080,
    "sources_dir": "Sources",  # relative to APP_DIR, or absolute
    "save_path": "",           # where sourcing app stores content; "" = sourcing app default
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


def _resource_dir() -> Path:
    """Where bundled data lives: PyInstaller's unpack folder, else the source folder."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


# The dictionary is built into the exe / AppImage (see the build scripts); there is no
# external copy to keep next to it. Edit locations.json in the repo and rebuild.
LOCATIONS_PATH = _resource_dir() / "locations.json"
ICON_PATH = _resource_dir() / "OneClickIcon.ico"


class LocationsError(Exception):
    pass


class Location(NamedTuple):
    folder: str   # relative folder under the Root directory, e.g. "gc"
    bios: str     # second field, relative to Root: "/bios/dc" -> "bios/dc"; "" if blank
    extra: str    # third field, e.g. "THJ"; "" if blank
    launcher: str = ""  # fourth field: script in Root/tools/launchers, e.g. "rpcs3.sh"

    @property
    def needs_action(self) -> bool:
        return self.extra.upper() == "THJ"

    @property
    def label(self) -> str:
        """Short display name: 'ps3' -> 'PS3', 'xbox360/roms' -> 'XBOX360'."""
        return self.folder.split("/")[0].upper()


def load_locations() -> dict[str, Location]:
    """Read locations.json: {"entry title": ["folder", "bios", "extra", "launcher"]}.
    Missing trailing fields (or a plain "folder" string) count as "".
    Raises LocationsError with a precise message on any mistake."""
    try:
        text = LOCATIONS_PATH.read_text(encoding="utf-8-sig")
    except FileNotFoundError as e:
        raise LocationsError(f"Built-in {LOCATIONS_PATH.name} is missing; rebuild the app") from e
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise LocationsError(f"{LOCATIONS_PATH.name} line {e.lineno} col {e.colno}: {e.msg}") from e
    if not isinstance(data, dict):
        raise LocationsError(f"{LOCATIONS_PATH.name} must be one {{...}} object of title: folder")

    out, seen = {}, {}
    for title, value in data.items():
        if isinstance(value, str):
            value = [value]
        if (not isinstance(value, list) or not 1 <= len(value) <= 4
                or not all(isinstance(v, str) for v in value)):
            raise LocationsError(f"{LOCATIONS_PATH.name}: '{title}' must be "
                                 '["folder", "bios", "extra", "launcher"] (blanks are "")')
        folder, bios, extra, launcher = (value + ["", "", ""])[:4]
        launcher = launcher.strip()
        if launcher and (launcher in (".", "..") or any(c in launcher for c in '/\\:')):
            raise LocationsError(f"{LOCATIONS_PATH.name}: '{title}' launcher '{launcher}' must "
                                 "be a plain file name (it lives in Root/tools/launchers)")
        if not folder.strip():
            raise LocationsError(f"{LOCATIONS_PATH.name}: '{title}' needs a folder name")
        folder = _rel_folder(title, folder)
        bios = _rel_folder(title, bios) if bios.strip() else ""
        key = title.strip().casefold()
        if key in seen:
            raise LocationsError(f"{LOCATIONS_PATH.name}: '{title}' duplicates '{seen[key]}'")
        seen[key] = title
        out[title.strip()] = Location(folder, bios, extra.strip(), launcher)
    return out


LAUNCHERS_SUBDIR = Path("tools", "launchers")


def child_env() -> dict:
    """Environment for external programs: when frozen, undo the bundle's
    library/Qt paths so the child uses the system's."""
    env = os.environ.copy()
    if getattr(sys, "frozen", False):
        orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if orig is not None:
            env["LD_LIBRARY_PATH"] = orig
        else:
            env.pop("LD_LIBRARY_PATH", None)
        for k in ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
            env.pop(k, None)
    return env


# The dictionary names launchers as on Linux ('rpcs3.sh'). Windows EmuDeck ships the
# same names with another extension, so try these in order there.
WINDOWS_LAUNCHER_EXTS = (".ps1", ".bat", ".cmd", ".exe")


def launcher_candidates(root: str, script: str) -> list[Path]:
    """Files that may hold this launcher on the current OS, best first."""
    base = Path(root) / LAUNCHERS_SUBDIR
    if os.name != "nt":
        return [base / script]
    stem = Path(script).stem
    return [base / (stem + ext) for ext in WINDOWS_LAUNCHER_EXTS]


def find_launcher(root: str, script: str) -> Path | None:
    for p in launcher_candidates(root, script):
        if p.is_file():
            return p
    return None


def launch_tool(root: str, script: str) -> Path:
    """Start the launcher for <script> from Root/tools/launchers, detached.
    Output goes to logs/launch_<name>.log. Returns the script path."""
    path = find_launcher(root, script)
    if path is None:
        names = ", ".join(p.name for p in launcher_candidates(root, script))
        raise FileNotFoundError(
            f"Launcher not found in {Path(root) / LAUNCHERS_SUBDIR} (tried {names})")
    return launch_program(path)


def launch_program(path: Path) -> Path:
    """Start an exe / AppImage / script detached, in its own folder, with the
    system environment. .sh runs through bash, .ps1 through PowerShell and
    .bat/.cmd through cmd. Output goes to logs/launch_<name>.log."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Not found: {path}")
    ext = path.suffix.lower()
    script = False
    if ext == ".sh":
        bash = shutil.which("bash")
        if not bash:
            raise FileNotFoundError(f"bash not found; needed to run {path.name}")
        cmd = [bash, str(path)]
    elif ext == ".ps1":
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            raise FileNotFoundError(f"PowerShell not found; needed to run {path.name}")
        cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(path)]
        script = True
    elif ext in (".bat", ".cmd"):
        cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/c", str(path)]
        script = True
    else:
        if os.name != "nt" and not os.access(path, os.X_OK):
            raise PermissionError(f"Not executable (chmod +x {path})")
        cmd = [str(path)]

    LOGS_DIR.mkdir(exist_ok=True)
    out = open(LOGS_DIR / f"launch_{path.stem}.log", "wb")   # overwritten on each launch
    kwargs = {"cwd": path.parent, "env": child_env(), "stdin": subprocess.DEVNULL,
              "stdout": out, "stderr": subprocess.STDOUT}
    if os.name == "nt":
        # Scripts need a console host (hidden); plain programs run detached.
        kwargs["creationflags"] = ((subprocess.CREATE_NO_WINDOW if script
                                    else subprocess.DETACHED_PROCESS)
                                   | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(cmd, **kwargs)
    finally:
        out.close()  # the child keeps its own handle
    return path


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    """True when something accepts connections on host:port (sourcing app is up)."""
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def find_sourcing_app() -> Path | None:
    """Locate the sourcing app executable, or None."""
    found = shutil.which("qbittorrent")
    if found:
        return Path(found)
    if os.name == "nt":
        for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                p = Path(base) / "qBittorrent" / "qbittorrent.exe"
                if p.is_file():
                    return p
    return None


def _rel_folder(title: str, raw: str) -> str:
    """'/bios/dc' -> 'bios/dc'. Must stay inside the Root directory."""
    p = raw.strip().replace("\\", "/").strip("/")
    parts = p.split("/")
    if not p or ":" in p or ".." in parts or "" in parts or "." in parts:
        raise LocationsError(f"{LOCATIONS_PATH.name}: '{title}' -> '{raw}' must be a "
                             "plain relative folder (no drive, no '..')")
    return p


def location_for(title: str, locations: dict[str, Location]) -> Location | None:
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
        LOGS_DIR.mkdir(exist_ok=True)
        fh = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except OSError as e:
        log.warning("File logging disabled (%s): %s", LOG_PATH, e)
    return log
