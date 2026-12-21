#!/usr/bin/env bash
# Builds dist/OneClick-x86_64.AppImage  (run on Linux x86_64)
set -euo pipefail
cd "$(dirname "$0")"

python3 -m pip install -r requirements.txt pyinstaller
python3 -m PyInstaller --noconfirm --clean --onedir --windowed --name OneClick app.py

APPDIR=build/OneClick.AppDir
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin"
cp -a dist/OneClick/. "$APPDIR/usr/bin/"

cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/bin/OneClick" "$@"
EOF
chmod +x "$APPDIR/AppRun"

cat > "$APPDIR/oneclick.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=OneClick
Exec=OneClick
Icon=oneclick
Categories=Network;
Terminal=false
EOF

# 64x64 dark-gray placeholder icon
python3 - "$APPDIR/oneclick.png" <<'EOF'
import struct, sys, zlib
w = h = 64
raw = b"".join(b"\x00" + b"\x2d\x2d\x2d" * w for _ in range(h))
chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
       + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
open(sys.argv[1], "wb").write(png)
EOF

TOOL=build/appimagetool
if [ ! -x "$TOOL" ]; then
  curl -fsSL -o "$TOOL" \
    https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
  chmod +x "$TOOL"
fi
ARCH=x86_64 "$TOOL" --appimage-extract-and-run "$APPDIR" dist/OneClick-x86_64.AppImage
[ -f dist/locations.json ] || cp locations.json dist/   # never overwrite edits
echo "Built dist/OneClick-x86_64.AppImage"
