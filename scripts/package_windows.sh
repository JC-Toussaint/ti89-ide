#!/bin/sh
# Builds the Windows package (dist-windows/ti89-ide-windows.zip) from WSL.
# Needs: the Windows toolchain (scripts/build_gcc4ti_windows.sh), the Windows DLL of the
# C core (make -C emu89/core windows), and a 64-bit Python 3 for Windows (the "py" launcher).
# PyInstaller and the Python libraries are installed in a temporary Windows venv.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WTEMP="$(cmd.exe /c "echo %TEMP%" 2>/dev/null | tr -d '\r')"
WBUILD="$WTEMP\\ti89-package"
BUILD="$(wslpath -u "$WBUILD")"
VENV="$WTEMP\\ti89-package-venv"
OUT="$ROOT/dist-windows"
NAME=ti89-ide-windows

[ -f "$ROOT/gcc4ti-win/bin/tigcc.exe" ] || { echo "Run scripts/build_gcc4ti_windows.sh first"; exit 1; }
[ -f "$ROOT/emu89/core/ti89core.dll" ] || make -C "$ROOT/emu89/core" windows

echo "=== sources"
rm -rf "$BUILD"
mkdir -p "$BUILD"
cp -r "$ROOT/ide89" "$ROOT/emu89" "$BUILD/"
rm -rf "$BUILD/emu89/.venv" "$BUILD/emu89/musashi" "$BUILD/emu89/core/win"
find "$BUILD" -name "__pycache__" -prune -exec rm -rf {} +

echo "=== Python environment (Windows)"
cd /mnt/c
# (re)create the venv if it is missing or damaged (Windows may clean %TEMP%)
UVENV="$(wslpath -u "$VENV")"
if [ ! -f "$UVENV/Scripts/python.exe" ] || [ ! -f "$UVENV/pyvenv.cfg" ]; then
  rm -rf "$UVENV"
  cmd.exe /c "py -3 -m venv $VENV"
fi
cmd.exe /c "$VENV\\Scripts\\python.exe -m pip install --quiet pyinstaller pyelftools pillow pyusb libusb-package"

echo "=== PyInstaller"
cmd.exe /c "cd /d $WBUILD && $VENV\\Scripts\\python.exe -m PyInstaller --noconfirm --windowed \
  --name ti89-ide --paths ide89 --paths emu89 \
  --add-data emu89\\core\\ti89core.dll;core \
  --add-data emu89\\ti89emu\\stubs\\loadvar.bin;ti89emu\\stubs \
  --add-data ide89\\basic89\\b89rt.h;basic89 \
  ide89\\ide89.py" | tr -d '\r' | tail -3

echo "=== package"
PKG="$BUILD/dist/ti89-ide"
cp -r "$ROOT/gcc4ti-win" "$PKG/gcc4ti"
mkdir -p "$PKG/projets/exemples" "$PKG/ROM"
cp "$ROOT"/projets/exemples/*.c "$ROOT"/projets/exemples/*.s "$ROOT"/projets/exemples/*.asm "$ROOT"/projets/exemples/*.b89 \
   "$PKG/projets/exemples/"
rm -f "$PKG"/projets/exemples/*.b89.c        # C generated from the Basic89 examples
cp "$ROOT/LICENSE" "$PKG/"
# GCC4TI (GCC, binutils, TIGCC library) is free software under the GNU GPL: its license
# and where to get the corresponding sources go with the binaries.
cp "$ROOT/gcc4ti-src/gcc4ti/trunk/tigcc-linux/COPYING" "$PKG/gcc4ti/COPYING.txt"
cat > "$PKG/gcc4ti/SOURCES.txt" <<'TXT'
This folder contains a Windows build of GCC4TI 0.96 Beta 11 (GCC 4.1.2 and binutils
2.16.1 patched for the TI-68k calculators, ld-tigcc, A68k, the TIGCC library), which is
free software distributed under the GNU General Public License (see COPYING.txt).

Corresponding source code:
  - GCC4TI, including the original GCC and binutils tarballs and the patches:
    https://github.com/debrouxl/gcc4ti
  - the scripts used to build this Windows version from those sources, unmodified
    (scripts/build_gcc4ti.sh, scripts/build_gcc4ti_windows.sh):
    https://github.com/JC-Toussaint/ti89-ide
TXT
cat > "$PKG/ROM/PUT_YOUR_ROM_HERE.txt" <<'TXT'
Put the ROM image of your own TI-89 Titanium here, named ti89tv310.rom
(4 MB, AMS 3.10). It is copyrighted by Texas Instruments and is not included.
You can dump it from your calculator with TiLP.
TXT
cat > "$PKG/README.txt" <<'TXT'
TI-89 IDE for Windows
=====================

1. Put your TI-89 Titanium ROM in the ROM folder (see ROM\PUT_YOUR_ROM_HERE.txt).
2. Start ti89-ide.exe.
3. Open an example from projets\exemples, press F5 to run it, F6 to debug it.

Sending and transferring with a real calculator (USB) needs the WinUSB driver installed
with Zadig (https://zadig.akeo.ie/) on "TI-89 Titanium" (it replaces TI's driver).
Source code, documentation: https://github.com/JC-Toussaint/ti89-ide
TXT

rm -rf "$OUT/$NAME" "$OUT/$NAME.zip"
mkdir -p "$OUT"
cp -r "$PKG" "$OUT/$NAME"
cd "$OUT" && zip -qr "$NAME.zip" "$NAME"
echo "=== $OUT/$NAME.zip ($(du -h "$NAME.zip" | cut -f1))"
