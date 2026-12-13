# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for RTAKConsole.exe -- the full web console on Windows.

Build it with build_console_exe.ps1 (or .cmd) on Windows, or let the
`console-exe` GitHub workflow do it. PyInstaller does not cross-compile: a
Linux machine cannot produce this exe.

What is bundled
---------------
- the launcher and every module the console imports (settings server, phones
  admin page, mesh view, TAK uplink manager)
- the tracker flasher tools, because the console's "Tracker boards" tab calls
  `flash_web` directly
- one firmware image, at `firmware/*.bin`; `flash_web.images()` also looks
  beside the exe, so a newer image can be dropped there later
- the gateway scripts, at `gateway/`, for the TAK uplink child process. That
  child still needs an interpreter with `rns` and `cryptography`
  ($RTAK_GATEWAY_PYTHON); the launcher points it at the bundled copy.

TAK uplink runs as the same exe with `--gateway`, so Reticulum (rns) itself is
bundled. That is what removes the "install Python, then pip install rns" step
on Windows. The gateway scripts are still shipped as data for the
RTAK_GATEWAY_PYTHON override path.

RTAK_ROOT and TRACKER_FIRMWARE come from the build script or CI. The fallbacks
make `python -m PyInstaller rtak_console.spec` work from the repo root too.
"""
import importlib.util
import os

from PyInstaller.utils.hooks import collect_all

ROOT = os.environ.get("RTAK_ROOT") or os.path.abspath(
    os.path.join(SPECPATH, "..", ".."))
APP_PY = os.path.join(ROOT, "app", "src", "main", "python")
TRACKER_TOOLS = os.path.join(ROOT, "tracker", "rtak-mesh-relay", "tools")
LAUNCHER = os.path.join(SPECPATH, "rtak_console_launcher.py")

# The firmware to carry inside the exe. The app's bundled image is the normal
# choice; the PlatformIO output is preferred when it exists, as in the flasher
# build script.
FW = os.environ.get("TRACKER_FIRMWARE", "")
if not FW or not os.path.exists(FW):
    for candidate in (
        os.path.join(ROOT, "tracker", "microReticulum_Firmware", ".pio",
                     "build", "heltec_wifi_lora_32_V4",
                     "rnode_firmware_heltec32v4pa.bin"),
        os.path.join(ROOT, "app", "src", "main", "assets", "firmware",
                     "rnode_firmware_heltec32v4pa.bin"),
    ):
        if os.path.exists(candidate):
            FW = candidate
            break
if not FW or not os.path.exists(FW):
    raise SystemExit(
        "Firmware image not found. Set TRACKER_FIRMWARE, or pass -Image to "
        "build_console_exe.ps1.")

datas = [(FW, "firmware")]

# The TAK gateway runs as a child process under a Python that has Reticulum.
# Ship the scripts so that interpreter does not also need a checkout.
GATEWAY_FILES = (
    "tak_rns.py", "tak_gateway.py", "mesh.py", "mesh_view.py", "peers.py",
    "relay.py", "eligibility.py", "tx_policy.py", "cot_codec.py",
    "compact_zdict.py", "airtime.py",
)
for name in GATEWAY_FILES:
    path = os.path.join(APP_PY, name)
    if not os.path.exists(path):
        raise SystemExit("Gateway file missing: %s" % path)
    datas.append((path, "gateway"))

# Modules that the console reaches through a runtime sys.path insertion or a
# lazy import, which PyInstaller's static analysis cannot be relied on to see.
hiddenimports = [
    "settings_server", "settings_net", "settings_share", "settings_web",
    "rtak_console", "tak_uplink", "tracker_status", "port_locks",
    "radio", "coverage", "overture_tiles",
    "flash_web", "esp_flash", "esp_stub", "fw_update", "provision",
    "passphrase_gen", "mesh",
    "serial", "serial.tools", "serial.tools.list_ports",
    # The gateway modules, reached from the launcher's --gateway branch.
    "tak_rns", "tak_gateway", "mesh_view", "peers", "relay",
    "eligibility", "tx_policy", "cot_codec", "compact_zdict", "airtime",
]

# The TAK gateway needs Reticulum. Bundling it is what makes the Windows exe
# work with no Python install and no RTAK_GATEWAY_PYTHON. RNS is pure Python
# (cryptography and pyserial are its only dependencies, both already here),
# but it loads interface modules dynamically, so collect the whole package.
if importlib.util.find_spec("RNS") is None:
    raise SystemExit(
        "Reticulum (rns) is not installed in the build environment. "
        "Install it first: pip install rns")
rns_datas, rns_binaries, rns_hidden = collect_all("RNS")
datas += rns_datas
hiddenimports += rns_hidden

# Windows has no termios; flash_web falls back to pyserial there. Excluding
# these keeps the build from failing on the missing POSIX module. Keep them on
# a Linux test build, where flash_web uses its stdlib transport.
excludes = ["tkinter"]
if os.name == "nt":
    excludes += ["termios", "tty", "fcntl", "pwd", "grp"]

a = Analysis(
    [LAUNCHER],
    pathex=[APP_PY, TRACKER_TOOLS, SPECPATH],
    binaries=rns_binaries,
    datas=datas,
    hiddenimports=hiddenimports,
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
    name="RTAKConsole",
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
