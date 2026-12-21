# Builds dist\OneClick.exe  (run on Windows, inside the venv)
# Native tools log to stderr, so rely on exit codes, not ErrorActionPreference=Stop.
if (Get-Process OneClick -ErrorAction SilentlyContinue) { throw "Close OneClick.exe first (file is locked)." }
python -m pip install -q --disable-pip-version-check -r requirements.txt pyinstaller
if ($LASTEXITCODE) { throw "pip install failed" }
python -m PyInstaller --noconfirm --clean --onefile --windowed --name OneClick app.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }
if (-not (Test-Path dist\locations.json)) { Copy-Item locations.json dist\ }  # never overwrite edits
Write-Host "Built dist\OneClick.exe"
