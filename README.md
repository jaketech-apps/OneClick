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

## 4. Set up
Go to Tools → Options:
1. Web UI: enable it, set the address to `127.0.0.1` and the port to `8080`, and tick **Bypass authentication for clients on localhost**.
2. Downloads: turn **Pre-allocate disk space for all files** OFF. OneClick refuses to run if it is on.
3. Click Apply. 

## 5. Run
Start `OneClick.exe` / `OneClick-x86_64.AppImage`. Set the Root directory (Browse), paste the Source link, press Save.
Other tabs unlock once a Root directory is saved.
Drive folder `A/<folder>` files are copied into `Root/<bios>` (per `locations.json`); folder `B` torrents go to qBittorrent.
Folders marked `THJ` show "Action Required": Launch runs `Root/tools/launchers/<launcher>`, Done marks it ✓.

## Files (next to the exe/AppImage)
- `Sources/`: sources
- `oneclick.log`: rotating log (1 MB × 4)
- `oneclick.json`: saved Root directory (`save_path`); optionally `host`, `port`, `sources_dir`.

Entries added by the Source tab are tagged `OneClick`. 
