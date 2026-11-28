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

UNVERIFIED AT RUNTIME: on this laptop `/dev/gpiochip0` is permission-denied, so
`bind_linux_gpios()` returns at the `gpiod_chip_open` check before reaching the
patched lines. The patch fixes compilation; the label lookup itself has not
executed. It would on a Pi, or with the user added to a group owning gpiochip0.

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

## Rebuilding the fork from scratch

Everything the fork needs lives here, so `../microReticulum_Firmware` is
re-clonable:

    git clone https://github.com/attermann/microReticulum_Firmware.git
    cd microReticulum_Firmware
    git checkout -b meshrelay
    git apply ../rtak-mesh-relay/patches/0001-pinmap-libgpiod-2.x.patch
    git apply ../rtak-mesh-relay/patches/0002-meshrelay-build-and-hooks.patch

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
