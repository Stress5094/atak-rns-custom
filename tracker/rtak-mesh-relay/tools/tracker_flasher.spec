# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for a standalone Windows tracker flasher.

Build it with build_windows_exe.ps1 (or .cmd) on Windows. PyInstaller does not
cross-compile: a Linux machine cannot produce this exe.

TRACKER_FIRMWARE is the app image to bundle. flash_web.py also looks for a
firmware/*.bin beside the exe, so an image can be supplied without rebuilding.
"""
import os

HERE = os.environ.get("TRACKER_TOOLS", os.getcwd())
FW = os.environ.get("TRACKER_FIRMWARE", "")
datas = [(FW, "firmware")] if FW and os.path.exists(FW) else []
# The stdlib POSIX transport is never used on Windows and cannot be bundled
# there; excluding it keeps the build from failing on missing termios.
excludes = ["termios", "tty", "fcntl"] if os.name == "nt" else []

a = Analysis(
    [os.path.join(HERE, "flash_web.py")],
    pathex=[HERE],
    binaries=[],
    datas=datas,
    hiddenimports=["serial", "serial.tools.list_ports"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TrackerFlasher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
