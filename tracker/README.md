# RTAK-Tracker

Firmware and host tools for the standalone RTAK tracker: a bare LoRa board
that joins the phone app's mesh with no phone attached. It reads GPS, turns a
fix into an ATAK position report, decides whether that report is worth the
airtime, beacons, and relays other nodes' frames onward.

This is one part of the `atak-rns-custom` project: it lives under `tracker/`
in that repository, alongside the Android app that bundles its firmware image
and flashes it onto boards.

## Layout

    rtak-mesh-relay/          the work area -- SINGLE SOURCE OF TRUTH
      src/                    all the logic, no RNS or Arduino types
      tests/                  host test suites
      tools/                  flasher, browser flasher, provisioning, vectors
      firmware/               the adapter + flashing/provisioning notes
      patches/                local patches to the firmware fork
    microReticulum_Firmware/  fork of attermann/microReticulum_Firmware
      meshrelay/              GENERATED copy of ../rtak-mesh-relay/src
      meshrelay_adapter.*     GENERATED copy of the adapter

`make sync-firmware` in the work area refreshes both generated copies.
`make test` builds and runs the host suites. The tests borrow the rweather
Crypto sources from the firmware's PlatformIO dependencies, so the firmware
tree has to have been fetched at least once.

## Flashing a board

From the work area:

    python3 tools/flash_web.py          # browser, localhost only
    python3 tools/esp_flash.py ...      # command line

On Windows the browser flasher needs `pip install pyserial`;
`tools/TrackerFlasher.cmd` starts it in one click. `tools/build_windows_exe.cmd`
builds a standalone `TrackerFlasher.exe` **on Windows** with the image inside
it; PyInstaller does not cross-compile.

The write uses esptool's ESP32-S3 RAM stub. The ROM-only path drops this board
about 5-6 seconds into a write. See `rtak-mesh-relay/firmware/FLASHING.md`.

## Licences

`microReticulum_Firmware` is GPL-3.0; see its `LICENSE` and `README.md` for the
upstream attribution. The relay sources in `rtak-mesh-relay` are built into
that firmware.
