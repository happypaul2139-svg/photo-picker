#!/bin/zsh
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${BUILD_PYTHON:-$HOME/.local/share/uv/python/cpython-3.13.13-macos-aarch64-none/bin/python3}"
if [ ! -x "$PY" ]; then
  PY="$(command -v python3)"
fi

VENV="/tmp/shiguang-build-venv"
if [ ! -f "$VENV/pyvenv.cfg" ]; then
  "$PY" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install -q --upgrade pip
"$VENV/bin/python" -m pip install -q 'Pillow>=11.3' 'pillow-heif>=0.22' 'geonamescache>=3' 'pyinstaller>=6.10'

mkdir -p build releases
/usr/bin/clang -fobjc-arc -framework ImageCaptureCore -framework Foundation iphone.m -o build/ImageReader
chmod +x build/ImageReader

rm -rf dist "build/拾光相册助手"
"$VENV/bin/pyinstaller" \
  --noconfirm --clean --windowed --onedir \
  --name "拾光相册助手" \
  --icon "packaging/icon.icns" \
  --osx-bundle-identifier "work.liupeng.shiguang-album" \
  --add-data "index.html:." \
  --add-data "iphone.m:." \
  --add-data "build/ImageReader:." \
  --add-data "pan:pan" \
  --hidden-import "pillow_heif" \
  --hidden-import "geonamescache" \
  --hidden-import "tkinter" \
  --hidden-import "tkinter.ttk" \
  --hidden-import "save" \
  --hidden-import "oauth" \
  --hidden-import "prompt" \
  --hidden-import "native_store" \
  --hidden-import "retrieve" \
  --paths "pan" \
  --collect-all "geonamescache" \
  --collect-all "pillow_heif" \
  app.py

ARCH="$(uname -m)"
DMG="releases/ShiguangAlbum-macOS-${ARCH}.dmg"
STAGE="/tmp/shiguang-dmg-stage"
rm -rf "$STAGE" "$DMG"
mkdir -p "$STAGE"
cp -R "dist/拾光相册助手.app" "$STAGE/"
ln -s /Applications "$STAGE/Applications"

for attempt in 1 2 3; do
  if hdiutil create -volname "拾光相册助手" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null; then
    break
  fi
  [ "$attempt" -eq 3 ] && exit 1
  sleep 3
done
rm -rf "$STAGE"
ls -lh "$DMG"
