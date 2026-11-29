# Flashing a tracker from the app

The goal: plug a bare Heltec board into the handset and get a working tracker,
with no laptop in the field. Four steps, and only one of them is new work.

    1. write flash          ESP32 ROM bootloader over USB   tools/esp_flash.py
    2. firmware hash         one KISS frame, command 0x58    tools/esp_flash.py
    3. radio settings        KISS, as rnodeconf --tnc does   app already does this
    4. network key + name    provisioning, namespace 110     tools/provision.py

## Why this is possible without any secret

It was worth checking before writing a line, because the answer could have been
"no". A flashed RNode only brings its radio up if `device_init()` succeeds, and
that returns `device_init_done && fw_signature_validated`. Only the **firmware
hash** feeds `fw_signature_validated`: `device_validate_partitions()` compares
the running partition's SHA-256 against a target held in EEPROM. The
public-key **device signature** is loaded and validated separately, into
`dev_signature_validated`, which is *not* part of that return.

So commissioning a board needs no signing key. Had it needed one, this feature
would have meant shipping the key that makes a device authentic inside an APK,
and the answer would have been no.

The hash is not even computed: an ESP application image carries its own SHA-256
as its last 32 bytes. `esp_image_sha256()` reads it and checks it against the
image contents. Verified against the real toolchain -- it reproduces the value
PlatformIO prints (`efc492df...` for the 2026-11-22 build).

A board commissioned this way reports its device signature as unverified to
`rnodeconf --info`, because nothing signed it. It runs, relays and tracks
regardless.

## Proven on the bench, over the real protocol

`tools/esp_flash.py` speaks the ROM bootloader directly: SLIP framing, SYNC,
`SPI_ATTACH`, `SPI_SET_PARAMS`, compressed `FLASH_DEFL_*`, `SPI_FLASH_MD5`, and
the reset sequences. Confirmed on the v4:

    entering download mode (the USB device re-enumerates here)
    synced; chip ESP32-S3 (magic 0x00000009)
    flash attached; md5 of the first 64 KiB: 36c4538e7893641d65f7d5e2f5a0ec77

**A stub is now uploaded, and the reason is measured.** The first version was
ROM-only, on the argument that the stub is a per-chip blob and the baud rate it
buys is decorative on the USB-Serial-JTAG part. That changed on 28 November:
two full writes died about 5-6 seconds in -- the laptop at the first 1 KiB
block, the phone at **193/1201 blocks** -- and the board dropped off USB each
time. esptool's stub wrote the same image in **10.9 seconds**. The ESP32-S3
stub is embedded in `tools/esp_stub.py` (esptool 4.11.0, GPL-2.0-or-later) and uploaded
after sync; `--no-stub` keeps the old path for other chips and comparisons.
The stub writes **compressed** `FLASH_DEFL_*` blocks, exactly as esptool does.
Two things learned on 2026-11-28 the hard way:

* **Do not run the ROM's `SPI_ATTACH`/`SPI_SET_PARAMS` before uploading the
  stub.** esptool does not, and on this board those commands leave the flash
  controller in a state where the stub's first write hangs forever — the
  laptop reproduced it with the project's tool after esptool had flashed the
  same image successfully.
* **A lost block ACK must restart the whole write, not resend the block.**
  `handle_flash_data()` in the stub writes at a stateful `fs.next_write`
  pointer and ignores `seq`; re-sending a block writes it again at the next
  address and shifts everything after it. That produced a complete-looking
  write whose MD5 did not match. A fresh `FLASH_BEGIN` resets the pointer.

The stub's MD5 reply is 16 raw bytes rather than 32 hex characters;
`write_image()` and `flash_md5()` branch on that.

**Nothing in the module imports pyserial or knows what a /dev path is.** The
caller injects a transport with `read/write/set_dtr/set_rts`. On the laptop that
is pyserial; under Chaquopy it is the app's existing USB serial layer, which
already drives RNodes over USB host. Same code both ends, proven on the bench
before any Android work exists -- the pattern the fm_* modules used, for the
same reason.

## What the Android side still has to do

1. **Handle the re-enumeration.** This is the one genuinely awkward part and it
   is specific to a native-USB part. Entering download mode makes the app
   firmware's own USB CDC device disappear and the ROM's USB-Serial-JTAG device
   appear in its place, with Espressif's VID/PID (0x303A/0x1001). The
   `UsbDeviceConnection` in hand goes dead and the phone must request
   permission for the *new* device. `enter_download_mode()` is a named step
   rather than something hidden inside `sync()` precisely so this seam is
   visible to the caller.
2. **DTR and RTS over USB host.** These are CDC `SET_CONTROL_LINE_STATE`
   control transfers, not data writes. The reset sequences are the only thing
   in the flasher that needs them.

   **Deassert DTR BEFORE pulsing RTS, and get the order right.** DTR drives
   GPIO0 and RTS drives EN. Pulsing EN while DTR is still asserted makes the
   chip sample GPIO0 low as it comes out of reset, so it boots **straight back
   into the ROM bootloader**. `hard_reset()` originally toggled RTS alone and
   did exactly that: the board sat in download mode on the same
   `/dev/ttyACM0`, looking identical to a board whose firmware will not start.

   What makes this expensive to diagnose is that **SLIP and KISS both frame
   with 0xC0**, so the ROM's replies parse as plausible-looking KISS. A
   chip-detect-magic reply (`c0 01 13 04 00 09 ...`) came out of `rnodeconf` as
   "Radio reporting frequency is 319.029257 MHz", and 0x13040009 is indeed
   319,029,257. An hour went into that on 2026-11-23 before the bytes were
   decoded by hand. **A nonsense frequency, or a 14-byte reply starting
   `c0 01`, means download mode -- not bad firmware.**
3. **Where the image comes from.** Bundling it as an APK asset is the only
   option that works in a field with no network, which is the whole point;
   it costs ~2 MB per board variant and ties a firmware release to an app
   release. The alternative is a download, which fails exactly when it is
   needed.
4. **Refuse the wrong board.** ~~`chip_name()` returns "unknown" for a magic it
   does not recognise rather than assuming compatibility.~~ **HALF OF THIS WAS
   MISSING, fixed 2026-11-28.** An unknown magic was refused, but `CHIP_MAGIC`
   knows five parts, so a recognised WRONG one was not: an S3 image went onto a
   C3, an S2 or an ESP32 without a word, and Heltec sells boards on several of
   them. `commission()` now reads the chip the image was built for out of its
   own header (`esp_image_header_t.chip_id`, offset 12, confirmed as 0x0009 on
   the real build) and refuses a mismatch, naming both parts. Writing nothing
   is checked by tools/test_esp_flash.py, not just the return code.

## Flashing from a laptop: a browser UI

    python3 tools/flash_web.py        # opens http://127.0.0.1:8713/

Pick a port, pick an image, press Flash, watch the progress bar. It reuses
`esp_flash.commission()` directly -- the same proven orchestration the CLI
runs, with `log` and `progress` callbacks threaded through -- so the words in
the browser are the words in a terminal transcript and a bug report can be
matched against either.

**Linux runs on a bare `python3`; Windows needs pyserial.** The server is
stdlib `http.server` on both. On Linux the serial side can also be stdlib --
`esp_flash.PosixSerialPort`, termios and `TIOCMBIS`/`TIOCMBIC` for DTR/RTS --
so nothing has to be installed. Windows has no termios, so it uses pyserial,
which is the transport proven on hardware anyway:

    pip install pyserial
    python tools\flash_web.py

The page then lists **COM ports**, Espressif native-USB first, and offers the
image bundled in the app beside any PlatformIO build. The page, the token and
the protocol are identical on both; only the transport changes. `open_port()`
prefers pyserial wherever it is installed, so the laptop's proven path is the
same on either OS.

The write is not instant: the browser UI reports progress every 64 blocks, so
the bar moves in steps and a full write plus the five hash sends can take a few
minutes. That is normal, not a hang — do not press Flash again while it runs.
This was not gold-plating: on this machine the system interpreter has GTK
bindings but no pyserial, a venv had pyserial but no GTK, and tkinter could not
load at all (`libtk8.6.so` absent). A browser needs no toolkit, and the Windows
path only needs the one package that is already required for a real port.

**It binds to 127.0.0.1 and there is no option to change that.** The page
overwrites firmware; it has no business being reachable from the network. A
page on another origin can still POST to localhost without being able to read
the reply, so a one-shot token is generated at startup and embedded in the
page -- a cross-origin request cannot read it, so it cannot start a flash.

**The image list is filtered, and the reason is worth knowing.** The build
directory also holds `bootloader.bin` and `partitions.bin`, which belong at
0x0 and 0x8000; writing either to the app offset produces a board that fails
its own image check. `esp_image_sha256()` does **not** protect against this --
**bootloader.bin passes it**, being a perfectly valid ESP image with the same
0xE9 magic. So `is_app_image()` also checks the basename against a deny list
and imposes a 64 KiB floor (the bootloader is ~15 KB). The browser chooses by
INDEX into that server-side list, so it can never name an arbitrary path.

Progress matters more than it looks: the write takes about two minutes, and a
run with no feedback invites someone to assume it has hung and unplug the
board -- which is the brick this whole tool exists to avoid. The UI shows a
"do not unplug" warning for exactly as long as the write is running.

`tools/fw_update.py --methods` prints the same capability table as a terminal
command, and `--selftest` on all three tools runs without a board attached.

### Windows: one-click launcher and standalone exe

On a Windows machine with Python 3, double-click `tools\TrackerFlasher.cmd`.
It installs pyserial into the user site-packages if it is missing, then starts
the page and opens the browser.

For a machine with **no Python**, build the standalone exe **on Windows**:

    tools\build_windows_exe.cmd
    # or: powershell -ExecutionPolicy Bypass -File tools\build_windows_exe.ps1

It produces `tools\dist\TrackerFlasher.exe` with
`rnode_firmware_heltec32v4pa.bin` inside it. The exe needs no Python install and
no repo checkout: double-click it and the page opens. Pass
`-Image C:\path\to\rnode_firmware_heltec32v4pa.bin` if the default layout has no
built image.

**PyInstaller does not cross-compile.** This Linux machine cannot produce that
exe; the scripts must be run on Windows. It has not been built or tested here,
and Windows SmartScreen may warn because it is unsigned (More info -> Run
anyway). The launcher needs Python; the exe does not.

## The refusals are tested, and that is new

`--selftest` covers SLIP, the checksum and the hash frame. It does not cover the
refusals, which are the part that matters in a field with no laptop, and
`commission()` as a whole had never run without a board at all.

`tools/test_esp_flash.py` (run by `make test`) drives the real `commission()`
against a fake ROM bootloader that speaks the actual protocol -- SLIP framing,
the command header, the status bytes after the response data, compressed writes
decompressed into a flash map, and the in-RAM stub upload. 78 checks. The ones
worth knowing about:

* An unrecognised chip, and a recognised chip the image is not for, each refuse
  with **nothing written to flash and no hash sent** -- asserted against the
  fake's flash map, not inferred from a return code.
* A bootloader-sized valid image passes the digest check and is still refused as
  an app image, so the two guards are shown to be independent rather than
  assumed to be.
* The stub upload is checked at its load addresses, the stub's own flash BEGIN
  is checked for 1 KiB raw blocks, and a stub that never says `OHAI` stops
  before any flash write.
* An image whose appended digest does not match its bytes is refused before the
  port is opened. That is the failure that boots a board with its radio off
  while every other diagnostic reads healthy.
* The hash frame is sent five times, every copy identical, and carries the
  image's own digest.
* `hard_reset()` releases DTR before touching RTS, with every DTR change before
  any RTS change. Getting that backwards is what put a board back in download
  mode and cost an hour on 2026-11-23.
* The detect table and the image table spell chip names identically. They are
  keyed on different numbers and compared by name, so a spelling drift would
  refuse every flash onto that part with a message that reads like nonsense.

Checked by mutation: dropping the new wrong-chip refusal fails 6 checks,
dropping the bootloader name list fails 4, dropping the unknown-magic branch
fails 1 (the new check catches most of that case too, which is why it is only
one).

## Update methods: USB is the default, and that is a decision

`tools/fw_update.py` owns the choice. The two families are not interchangeable:

| method | works today | recovers a brick | no cable | transfer (1.98 MB) |
|---|---|---|---|---|
| **usb** (default) | **yes** | **yes** | no | ~2 min |
| wifi | no | no | yes | ~4 s |
| ble | no | no | yes | ~79 s |
| lora | no | no | yes | **~42 min solid / ~7 h at 10% duty** |

**USB drives the ESP32's own ROM bootloader.** The running firmware is not
involved and does not need to work, so it is the only method that can recover a
board that is bricked, half-flashed, or failing its integrity check -- which is
exactly the state a bad update creates. It needs physical access.

**WiFi/BLE/LoRa are OTA**: the RUNNING FIRMWARE receives the image and writes it
to the inactive app slot. A board whose firmware will not boot cannot be
rescued that way. They need no cable, which is the entire point.

So USB is the default, wireless is strictly opt-in (`--enable wifi`), and USB
remains the recovery path whatever else is turned on. Enabling a wireless
update path is a decision about how this device can be taken over, not a
convenience setting, so it is never on by default.

### LoRa is refused for whole images, with the arithmetic

At this project's measured 6.25 kbps (SF8/250 kHz, "Short Slow"), a 1.98 MB
image is **42 minutes of solid airtime** -- on the shared medium that carries
the position reports the system exists to deliver. Held to a 10% duty so the
mesh stays usable, it is **7 hours**, before any retransmission. An update that
saturates the mesh has broken the thing it was updating. `fw_update.py` refuses
it and prints those numbers rather than starting a transfer nobody would
finish. A delta or compressed-patch scheme could change this; a whole image
cannot.

### The hash trap applies to OTA too

A board flashed without being handed its new image's hash boots with its radio
off while reporting itself healthy (see below). OTA replaces the running image,
so **an OTA that does not also deliver the new hash produces that failure
remotely, on a board that can no longer be reached with a cable.** The hash has
to be written before the boot partition is switched. This is the main reason
the OTA receiver is not a small job.

## What remains for the phone

The flashing protocol is shared: `esp_flash.py` talks to a transport with
`read/write/set_dtr/set_rts/close`, and `fw_update.AndroidUsbTransport` wraps
the app's USB layer behind exactly that. The laptop and the phone run the same
proven code.

**DTR/RTS is done.** `BulkOnlyCdcDriver.kt` had `setDTR`/`setRTS` as empty
no-ops, which made phone flashing impossible: those are the only things that
put the chip into download mode and take it out. They now issue a real CDC
`SET_CONTROL_LINE_STATE` (bmRequestType 0x21, bRequest 0x22, DTR=bit0,
RTS=bit1) addressed to the communications interface, remembering both bits
because one transfer carries both -- setting one alone would clear the other,
and clearing DTR at the wrong moment is the difference between booting the new
firmware and dropping back into the bootloader. The old comment claiming the S3
has "no CDC control endpoint" was wrong: it has no configurable baud rate, but
it does honour SET_CONTROL_LINE_STATE, which is how esptool resets it.
**Compiles** (`./gradlew compileDebugKotlin`, BUILD SUCCESSFUL), but is **NOT
yet exercised on a phone** -- a control transfer that compiles is not a control
transfer the device accepted. The two things to confirm on hardware are that
the S3 honours SET_CONTROL_LINE_STATE at all, and that the interface number
chosen by `findControlInterfaceNumber()` is the one it wants.

Note for anyone building here: `local.properties` pointed at
`/home/user/AI-Projects/android-sdk`, a path from another machine, so gradle
failed with "SDK location not found" before compiling anything. The SDK on this
machine is at `/home/user/AI-Projects/android-sdk` (compileSdk 34 available,
plus the NDK). That file is machine-local and should not be copied between
machines.

Still to do:

1. ~~**Handle the re-enumeration.**~~ **DONE, and easier than expected.** I had
   written here that the ROM's device appears "in its place with Espressif's
   VID/PID", implying the id CHANGES. **Measured 2026-11-23, it does not.**
   `udevadm` reports this board as `303a:1001`, "USB JTAG/serial debug unit",
   in NORMAL FIRMWARE MODE as well as in the ROM, because the firmware uses
   the hardware USB Serial/JTAG peripheral rather than a TinyUSB CDC. Same
   vendor and product id in both modes.

   That matters because `device_filter.xml` can then cover both with one
   entry (12346/4097, added), which is what lets Android offer "always open
   with this app" -- and that file's own note records the measurement that
   makes this necessary: on 2026-10-14 a board that re-enumerated "stayed
   offline behind a prompt until someone tapped OK". A flash re-enumerates
   TWICE, so without standing permission it would stop twice, mid-write.

   The connection in hand still dies at each transition, so the flasher takes
   a *factory* rather than a port: `commission(..., port_factory=...)` is
   called once per stage and re-acquires the device as it is now.
2. **Where the image comes from.** Bundling it as an APK asset is the only
   option that works in a field with no network, which is the whole point; it
   costs ~2 MB per board variant and ties a firmware release to an app
   release. The alternative is a download, which fails exactly when it is
   needed.
3. **Refuse the wrong board.** ~~`chip_name()` returns "unknown" for a magic it
   does not recognise rather than assuming compatibility.~~ **HALF OF THIS WAS
   MISSING, fixed 2026-11-28.** An unknown magic was refused, but `CHIP_MAGIC`
   knows five parts, so a recognised WRONG one was not: an S3 image went onto a
   C3, an S2 or an ESP32 without a word, and Heltec sells boards on several of
   them. `commission()` now reads the chip the image was built for out of its
   own header (`esp_image_header_t.chip_id`, offset 12, confirmed as 0x0009 on
   the real build) and refuses a mismatch, naming both parts. Writing nothing
   is checked by tools/test_esp_flash.py, not just the return code.
4. ~~**UI and progress.**~~ **DONE.** A Flash tab, off by default behind
   Advanced settings, with a progress bar driven by the real block count, a
   log pane carrying the same words the CLI prints, a confirmation naming the
   board, and `FLAG_KEEP_SCREEN_ON` for the duration. A 2-minute write with no
   feedback invites someone to assume it has hung and unplug the board, which
   is the brick this is all trying to avoid.

## The phone side as it stands

| piece | state |
|---|---|
| `BulkOnlyCdcDriver` DTR/RTS | implemented, compiles |
| `device_filter.xml` Espressif ids | added (12346/4097) |
| `TrackerFlashUi.kt` Flash tab | implemented, compiles |
| Advanced settings toggle | implemented, off by default |
| `tracker_flash.py` + flasher in the APK | verified present in `assets/chaquopy/app.imy` |
| exercised on a phone | **NO** |

**Nothing here has touched a phone yet.** It compiles and the modules ship,
which is not the same as working: the two things most likely to be wrong are
whether the S3 honours `SET_CONTROL_LINE_STATE` at all, and whether
`findControlInterfaceNumber()` picks the interface it wants.

The protocol code is NOT duplicated: `tracker_flash.py` drives the same
`esp_flash.py` the laptop runs, copied under `app/src/main/python` because
Chaquopy ships only what is there. `make sync-app-python` refreshes the copies
and `rtak-tracker/rtak-mesh-relay/tools/` stays the source of truth -- a phone-only
divergence in a ROM bootloader protocol is exactly the bug nobody would find
until a board was bricked in the field.

**A sixth navigation destination exceeds Material's 3-5 guidance**, which this
project's own nav comment cites. Accepted because the tab does not exist unless
it is deliberately enabled, so the ordinary five is what anyone sees who has
not gone looking.

**Where the image comes from: DECIDED 2026-11-28, it is bundled.** The tab
still reads a `.bin` from the app's external files directory
(`Android/data/<pkg>/files/firmware/`, no storage permission needed) or from the
system file picker, and a file put there deliberately still wins -- choosing to
drop one in is a clearer statement of intent than the default. But the app now
carries an image of its own, which is what makes the feature work in a field
with no signal, and that was the entire point of flashing from a handset.

`make bundle-firmware` copies the built image into `app/src/main/assets/firmware/`
and writes `MANIFEST.txt` beside it. The image is validated BEFORE it is copied,
by the flasher's own rules: a valid app image, an appended digest that matches
its contents, and not the bootloader or the partition table. `make check-bundle`
re-validates whatever is bundled, so a stale or truncated asset is a failed
check rather than a brick in somebody's hand.

Kotlin extracts it once into the cache, because the flasher reads a path and an
asset is not one, and replaces a cached copy of the wrong size rather than
trusting it. The content is validated again on the Python side before anything
reaches a board, so the size check is the cheap guard and not the only one.

**Measured cost, 2026-11-28:** the image is 1,983,760 bytes and the debug APK
holds it at **1,459,819 bytes** -- assets are stored deflated, so quoting the
file size overstates the cost by about a third. Its SHA-256 inside the built APK
is byte-identical to the manifest's. The standing cost is the one that matters:
a firmware release is now an app release.

## The hash frame must be sent more than once

`esp_flash.py commission` writes flash and then hands the board its own hash,
because those two steps belong together: a board flashed WITHOUT the hash boots,
answers on every interface, reports `Device mode: TNC` from EEPROM -- and never
transmits, because `device_init()` failed and the radio was never started.

The handler accumulates the frame byte-by-byte in the serial callback and acts
on the 32nd byte. There is no handshake, so a frame that arrives before the
firmware is processing serial is simply lost. A single send six seconds after
the reset did nothing at all and the board came up `op_mode: 17` with its radio
off -- measured, not hypothetical. It is now sent five times across the boot
window; re-sending is idempotent because `device_save_firmware_hash()` only
hard-resets when the running image is not yet validated.

Give it time, too: a provisioning timeout five seconds after a reset means
nothing. The board needs the boot plus however long its USB CDC takes to come
back; ~30 s before concluding anything.

If it still will not answer, the decisive check is KISS `CMD_HASHES` (0x60)
with sub-byte 0x01 (the hash the EEPROM expects) and 0x02 (the hash computed
from the running image). **If those two match, the integrity check passed** and
whatever is wrong is somewhere else -- which is how the download-mode case
above was finally separated from a genuine hash failure.

**How to verify, and this is the only honest check:** the provisioning
subsystem starts only on the healthy path, so `provision.py info` answering is
the proof the hash took. `rnodeconf --info` is NOT -- it reports
`Device mode: TNC` out of EEPROM whether or not the radio ever came up.

## Updating a board that already works

Only the app partition at `0x10000` needs writing; bootloader (`0x0`),
partition table (`0x8000`) and `boot_app0` (`0xe000`) are unchanged by a
firmware update. A blank board needs all four.

Over-the-air updating is a different feature and a better fit for the field
case, since the partition table has `app0`/`app1` OTA slots already. It cannot
commission a blank board, so it does not replace this.
