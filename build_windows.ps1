# Builds dist\OneClick.exe  (run on Windows)
$ErrorActionPreference = "Stop"
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name OneClick app.py
Write-Host "Built dist\OneClick.exe"
