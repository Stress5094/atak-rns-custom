# RTAKConsole.exe

A single-file Windows build of the laptop web console: the tracker board
flasher, the mesh view, the TAK uplink controls and the phones admin page, on
one keyed localhost address.

This directory is packaging only. The console itself is
`app/src/main/python/rtak_console.py`; the flasher is
`tracker/rtak-mesh-relay/tools/flash_web.py`. A change to either shows up in
the next build.

## Build it on Windows

With Python 3 on PATH:

```
tools\console_exe\build_console_exe.cmd
```

or:

```
powershell -ExecutionPolicy Bypass -File tools\console_exe\build_console_exe.ps1
```

The script creates `.venv-console-exe`, installs PyInstaller, `cryptography`
and `pyserial`, bundles `app\src\main\assets\firmware\rnode_firmware_heltec32v4pa.bin`,
builds `dist\RTAKConsole.exe`, then runs the bundle selftest.

Useful options:

```
build_console_exe.ps1 -Image C:\path\to\other.bin   # bundle a different image
build_console_exe.ps1 -Python C:\Python311\python.exe
build_console_exe.ps1 -SkipSelftest
```

**PyInstaller does not cross-compile.** A Linux machine cannot produce this
exe. Build it on Windows, or use the CI artifact below.

## Build it automatically

`.github/workflows/console-exe.yml` builds the exe on `windows-latest` on every
push or pull request that touches:

- `app/src/main/python/**` (the console and everything it imports)
- `tracker/rtak-mesh-relay/tools/**` (the flasher and provisioning)
- `app/src/main/assets/firmware/**` (the bundled image)
- `tools/console_exe/**` (this build)

The workflow runs the selftest and uploads `RTAKConsole-windows` as an
artifact. It is not a release: tags still publish only the APK. Use
*Actions → console-exe → Run workflow* to build one on demand.

## Run it

Double-click `RTAKConsole.exe`. It starts the phones server (TCP 47812) and the
console (TCP 47813), prints the address with its key, and opens the browser.
The state directory is `%USERPROFILE%\.rtak-settings-server`.

Command-line options match `settings_server.py serve`:

```
RTAKConsole.exe --name "Team console" --lan
RTAKConsole.exe --no-browser
RTAKConsole.exe --state D:\rtak-state
RTAKConsole.exe --selftest
```

`--selftest` starts the server on ephemeral ports, asks its own API for the
board list, firmware and state, then re-runs the exe in gateway mode to prove
the bundled Reticulum imports. It needs no board, phone or browser; CI uses it
to prove the bundle is complete.

## What is inside

The console modules, the settings/phones admin server, the tracker flasher
tools, the pyserial transport, one firmware image, and **Reticulum (`rns`)**.

That last one matters. The TAK gateway is still a child process, but when the
console is frozen and no override is set, the child is the exe itself:

```
RTAKConsole.exe --gateway --host ... --rnode-port COM5 ...
```

So a clean Windows machine needs no Python install, no `pip install rns`, and
no `RTAK_GATEWAY_PYTHON`. Only the mission settings in the page are needed:
TAK server, passphrase, node id, and the RNode's COM port.

To use a different Reticulum build, set an override and the bundled scripts
under `gateway/` are used instead:

```
set RTAK_GATEWAY_PYTHON=C:\path\to\venv\Scripts\python.exe
RTAKConsole.exe
```

Not inside: firmware images for other boards. Replace the one image with
`-Image`, or drop a `.bin` beside the exe as below.

## Redistributing

The build copies `LICENSE`, `THIRD-PARTY-NOTICES.md` and
`licenses\RETICULUM.txt` into `dist\` beside the exe, and the CI artifact
contains all of them. Keep them together: the exe bundles Reticulum, whose
licence conditions travel with any copy. See
[THIRD-PARTY-NOTICES.md](../../THIRD-PARTY-NOTICES.md).

## Updating or installing an RNode

The **RNode firmware** tab downloads the latest firmware from
[markqvist/RNode_Firmware](https://github.com/markqvist/RNode_Firmware). Pick
the serial port, then one of:

- **Update to latest** — `rnodeconf --update --force-update <port>`. The board
  must already be provisioned and in normal (host-controlled) mode.
- **Install firmware** — `rnodeconf --autoinstall <port>` with the board model
  and frequency band chosen on the page. This is for a blank board: it flashes
  the band's firmware and writes a fresh EEPROM. For an already-provisioned
  board tick **Wipe the EEPROM first** to force a full reinstall; that replaces
  the board's serial number and keys.

The band picks the hardware range and therefore which 433 MHz or 868/915 MHz
image is written (for example a Heltec v4 is 868/915/923 MHz). It does not
store a channel: RNode normal mode takes frequency, bandwidth, spreading
factor and coding rate from the host, so the app sets the channel after
installation.

The console does not bundle an RNode image or the `rnodeconf` entry point.
Install it with `pip install rns`, or point `RTAK_RNODECONF` at the executable.
The page shows the latest release version fetched from GitHub and says when
`rnodeconf` is missing. Flashing can take a few minutes; do not unplug the
board until it finishes. A first install also needs a working internet
connection, because `rnodeconf` downloads the firmware package and its own
`esptool`.

## Updating the firmware without rebuilding

Drop a `.bin` into a `firmware\` folder beside `RTAKConsole.exe`.
`flash_web.images()` checks beside the exe before the bundled copy, so the
newer image is picked up on the next launch.

## Notes

- The exe is unsigned, so SmartScreen may warn: *More info → Run anyway*.
- One file, so the first launch extracts to a temporary directory and takes a
  few seconds longer than later work inside it.
- The console binds `127.0.0.1` only. The phones server is separate and is
  reachable on the network, as `settings_server.py serve` is.
- The admin socket is a Unix-domain socket inside the state directory. Windows
  10/11 supports those; the CI selftest is what proves it on a real Windows
  runner.
