# Local patches to microReticulum_Firmware

Kept here so they survive a re-clone. Apply with:

    cd ../microReticulum_Firmware
    git apply ../rtak-mesh-relay/patches/0001-pinmap-libgpiod-2.x.patch

## 0001-pinmap-libgpiod-2.x.patch

`native/PinMap.cpp` called `gpiod_chip_label()`, removed in libgpiod 2.x, so
`pio run -e native` would not compile against any libgpiod the distro ships.
The inconsistency is upstream's: portduino's own `LinuxGPIOPin.h` already
requires 2.x (`#define gpiod_line gpiod_line_request`), so 1.x was never an
option for this build. Patch uses the 2.x chip-info API instead.

**VERIFIED 2026-11-28, with a caveat.** `tools/gpio_label_check.sh` interposes a
fake libgpiod (`tools/gpiod_fake.c`) with `LD_PRELOAD`, which drives the real
compiled code path with no root and no hardware. It checks that the chip is
opened, the info object requested, the label read off it, the info freed BEFORE
the chip is closed, that neither handle is mixed up, that the label survives to
reach the log line, that a second different label also comes through (so the
first was not a constant), and that the error path the patch added reports the
failure and still closes the chip.

**Also verified against the real library, 2026-11-28.** The remaining doubt was
whether the SYSTEM libgpiod returns a sensible label for a real chip, which a
fake cannot answer. It does:

    [pinmap] bound Linux GPIOs on /dev/gpiochip1 (label=pinctrl-rtak-sim)

That is the real library, no interposition, reading a chip created by
`tools/gpio_sim_setup.sh` -- a gpio-sim chip, which is real as far as libgpiod
is concerned and wired to nothing. The label came out of configfs, so our code
could not have supplied it, and the check asserts it exactly along with the
absence of any `[fake]` line.

A SIMULATED chip on purpose. The only real gpiochip on this bench laptop is its
own AMD platform controller (`AMDI0030:00`), i.e. motherboard pins; it stayed
root-only mode 600 throughout, and `tools/99-gpio-sim.rules` cannot match it
because the rule narrows on a `gpio-sim` DEVPATH. `make gpio-check` falls back
to saying the real library is unexercised, and how to fix that, when no
simulated chip is up.

Worth sending upstream.

## 0002-meshrelay-build-and-hooks.patch

Three lines in `platformio.ini` (`+<meshrelay/*.cpp>` in build_src_filter,
`-Imeshrelay` in the global build_flags) and three in `RNode_Firmware.ino`
(the include, `meshrelay_setup()` after `reticulum.start()`,
`meshrelay_loop()` after `reticulum.loop()`).

The module itself is NOT in this patch -- `make sync-firmware` copies it from
the work area, which stays the single source of truth.

(0002 also carries the `meshrelay_register_provisioning()` call, which must sit
immediately before `init_provisioning()` -- Provisioner::begin() is what loads
persisted values back, so a namespace registered after it never sees its own
stored config.)

## 0003-build-path-privacy.patch

The framework's assertions embed `__FILE__`, which put **39 copies of this
machine's home directory into the firmware image** -- and a text-based privacy
sweep never found them, because grep skips binaries. `-ffile-prefix-map` maps
PlatformIO's core directory to `/piocore`, so a path becomes
`/piocore/packages/framework-arduinoespressif32/cores/esp32/HWCDC.cpp`: still
readable in a crash log, with no username in it.

Verified 2026-11-28 after a clean rebuild: 0 occurrences of `/home/`, 39 of
`/piocore`, image 624 bytes smaller. One mapping is enough, because `core_dir`
contains `packages_dir`; mapping both left the narrower one doing nothing.

It needs a CLEAN rebuild to take effect -- the flag only affects objects
compiled after it, and the framework archive is built once and cached.

## 0004-pinmap-degrade-not-abort.patch

`bind_linux_gpios()` catches exceptions so an unbindable pin is left as a
Portduino sim. portduino's `getLine()` ends in `assert(0)` when no chip matches
the label, which ABORTS rather than throwing, so that catch could never run for
the commonest failure -- a typo in `gpio_chip` would kill a field node instead
of starting it with simulated pins. The patch pre-flights the label against
`/dev/gpiochip*` and degrades instead.

Checked by `make gpio-check`, which has a case making the probe and the scan
disagree; removing the pre-flight fails exactly three of its checks.

## Rebuilding the fork from scratch

Everything the fork needs lives here, so `../microReticulum_Firmware` is
re-clonable:

    git clone https://github.com/attermann/microReticulum_Firmware.git
    cd microReticulum_Firmware
    git checkout -b meshrelay
    git apply ../rtak-mesh-relay/patches/0001-pinmap-libgpiod-2.x.patch
    git apply ../rtak-mesh-relay/patches/0002-meshrelay-build-and-hooks.patch
    git apply ../rtak-mesh-relay/patches/0003-build-path-privacy.patch
    git apply ../rtak-mesh-relay/patches/0004-pinmap-degrade-not-abort.patch

Then add these three lines to `.git/info/exclude`, so the generated copies stay
untracked:

    /meshrelay/
    /meshrelay_adapter.cpp
    /meshrelay_adapter.h

Finally, from this directory, `make sync-firmware`.

The two integration edits are also committed on the fork's `meshrelay` branch
(`master` is left tracking upstream). The generated copies are excluded there
rather than committed: this directory is the single source of truth, and a
second versioned copy is exactly what INTEGRATION.md warns against.
`.git/info/exclude` does not survive a re-clone, which is why its lines are
repeated above.

## 0005-raw-lora-frames.patch

Raw LoRa frames (2026-12-14): mesh frames sent and received with no RNS
HEADER_1. Two hooks in the firmware proper; everything else is in the adapter
(`meshrelay_on_raw`, `meshrelay_set_raw_sender`, the "LoRa Raw TX" field).

- `RNode_Firmware.ino`, `kiss_write_packet`: every LoRa arrival is offered to
  `meshrelay_on_raw` BEFORE RNS. A bare mesh frame (first byte 0xFE/0xFF) is
  consumed there; anything else goes to `lora_interface.handle_incoming` as
  before. Host mode is unaffected: the frame still goes to the serial port
  untouched, which is what a phone's radio needs.
- `LoRaInterface.h`: a public `send_raw()`, because `send_outgoing()` is
  protected on both the impl and the `RNS::Interface` wrapper. It is the same
  queue push an RNS packet uses.

**VERIFIED 2026-12-14** on the host suites and by building the V4 and native
envs. NOT yet on a tracker: no V4 was on the bench.
