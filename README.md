# OneClick

## 1. Clone
```
git clone <repo-url> OneClick
cd OneClick
```

## 2. Create and activate a venv (Python 3.9+)
Windows (PowerShell):
```
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```
Linux:
```
python3 -m venv .venv
source .venv/bin/activate
```

## 3. Build
Windows → `dist\OneClick.exe`:
```
.\build_windows.ps1
```
Linux → `dist/OneClick-x86_64.AppImage`:
```
bash build_linux.sh
chmod +x dist/OneClick-x86_64.AppImage
```
The Linux AppImage needs FUSE (`sudo apt install libfuse2`).
To skip building, run from source: `pip install -r requirements.txt`, then `python app.py`.

## 4. Set up qBittorrent
Go to Tools → Options:
1. Web UI: enable it, set the address to `127.0.0.1` and the port to `8080`, and tick **Bypass authentication for clients on localhost**.
2. Downloads: turn **Pre-allocate disk space for all files** OFF. OneClick refuses to run if it is on.
3. Click Apply. Keep qBittorrent running.

## 5. Run
Start `OneClick.exe` / `OneClick-x86_64.AppImage`

## Files (next to the exe/AppImage)
- `Sources/`: downloaded .torrent files
- `oneclick.log`: rotating log (1 MB × 4)
- `oneclick.json`: optional, create it yourself to override `host`, `port`, `sources_dir`, `save_path`.
  `save_path` is where qBittorrent stores the content. Leave it unset to use qBittorrent's default folder.
  ```json
  { "save_path": "D:/Torrents" }
  ```

Entries added by the Source tab are tagged `OneClick`. The Content and Downloads tabs and the seeding auto-stop only act on tagged entries; untagged ones are never touched. Removing the tag in qBittorrent takes that entry out of OneClick's control.

Each qBittorrent entry is renamed to the deepest folder that holds all of its files (`A/B/C/...` → `C`).
