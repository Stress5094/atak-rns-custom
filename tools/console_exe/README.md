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
board list, firmware and state, and exits. It needs no board, phone or browser;
CI uses it to prove the bundle is complete.

## What is inside, and what is not

Inside: the console modules, the settings/phones admin server, the tracker
flasher tools, the pyserial transport, and one firmware image.

Not inside: the firmware image for other boards, and the **TAK gateway's
Reticulum dependency**. The gateway still runs as a child process, exactly as
it does from the checkout, and needs an interpreter with `rns` and
`cryptography`:

```
set RTAK_GATEWAY_PYTHON=C:\path\to\venv\Scripts\python.exe
RTAKConsole.exe
```

The gateway scripts are bundled under `gateway/`, so that venv does not need a
checkout. Without it the board flashing, mesh view and phones page all work;
only *Start* on the TAK uplink tab will fail, with the interpreter error.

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
