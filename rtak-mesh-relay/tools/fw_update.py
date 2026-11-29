#!/usr/bin/env python3
"""Firmware update: one flashing core, several delivery methods.

USB IS THE DEFAULT AND THAT IS A DESIGN DECISION, not an accident of what got
built first. The two families of method are not interchangeable:

  * **USB** drives the ESP32's own ROM bootloader. The running firmware is not
    involved and does not need to be working, so this is the ONLY method that
    can recover a board that has been bricked, half-flashed, or had its
    integrity check fail. It needs physical access and a cable.

  * **WiFi / BLE / LoRa** are OTA: the RUNNING FIRMWARE receives the image and
    writes it to the inactive app slot. That means a board whose firmware does
    not boot cannot be rescued this way -- the very situation an update is most
    likely to create. They need no cable, which is the whole point.

So: USB by default, wireless strictly opt-in, and USB stays the recovery path
whatever else is enabled.

WHAT IS AND IS NOT IMPLEMENTED
------------------------------
The USB path is implemented and proven on hardware (see esp_flash.py and
firmware/FLASHING.md). The wireless paths are DECLARED here, with their policy
and their costs, but they cannot work yet: the firmware has no OTA receiver.
`esp_ota_ops.h` is included in Device.h only for
`esp_ota_get_running_partition()` when hashing. Writing that receiver is the
remaining work, and this module refuses those methods with that reason rather
than failing obscurely at transfer time.

THE HASH TRAP APPLIES TO OTA TOO
--------------------------------
A board flashed without being handed its new image's hash boots with its radio
off while reporting itself healthy -- see firmware/FLASHING.md. OTA changes the
running image, so an OTA that does not also deliver the new hash produces
exactly that failure, remotely, on a board you can no longer reach with a
cable. The hash must be written BEFORE the boot partition is switched.
"""

import os
import sys


def _esp_image_sha256(raw):
    # Imported lazily so fw_update stays importable (for its policy and its
    # self-test) on a machine where esp_flash's own imports are unavailable.
    import esp_flash
    return esp_flash.esp_image_sha256(raw)


# -- methods ----------------------------------------------------------------

METHOD_USB = "usb"
METHOD_WIFI = "wifi"
METHOD_BLE = "ble"
METHOD_LORA = "lora"

ALL_METHODS = (METHOD_USB, METHOD_WIFI, METHOD_BLE, METHOD_LORA)
DEFAULT_METHOD = METHOD_USB

# Practical throughputs, not headline figures. LoRa is this project's own
# measured 6.25 kbps at SF8/250 kHz ("Short Slow"); the others are rounded
# real-world rates and are labelled as estimates wherever they are reported.
LINK_BPS = {
    METHOD_USB: 115200,
    METHOD_WIFI: 4_000_000,
    METHOD_BLE: 200_000,
    METHOD_LORA: 6250,
}

# How much of the channel an update may take. LoRa is a SHARED medium carrying
# the position reports this whole system exists to deliver, so an update that
# saturates it has broken the thing it was updating.
LORA_MAX_DUTY = 0.10

# Beyond this, a LoRa update is refused as impractical rather than attempted.
# 10 minutes of a 10%-duty channel is already a long time to degrade a mesh.
LORA_MAX_SECONDS = 600.0


class Capability(object):
    """What a method can do. Stated rather than assumed."""

    def __init__(self, name, needs_cable, needs_running_firmware,
                 can_recover_brick, implemented, note=""):
        self.name = name
        self.needs_cable = needs_cable
        self.needs_running_firmware = needs_running_firmware
        self.can_recover_brick = can_recover_brick
        self.implemented = implemented
        self.note = note


CAPABILITIES = {
    METHOD_USB: Capability(
        METHOD_USB, needs_cable=True, needs_running_firmware=False,
        can_recover_brick=True, implemented=True,
        note="ESP32 ROM bootloader; the recovery path"),
    METHOD_WIFI: Capability(
        METHOD_WIFI, needs_cable=False, needs_running_firmware=True,
        can_recover_brick=False, implemented=False,
        note="OTA; needs a firmware receiver that does not exist yet"),
    METHOD_BLE: Capability(
        METHOD_BLE, needs_cable=False, needs_running_firmware=True,
        can_recover_brick=False, implemented=False,
        note="OTA; slow but workable, same missing receiver"),
    METHOD_LORA: Capability(
        METHOD_LORA, needs_cable=False, needs_running_firmware=True,
        can_recover_brick=False, implemented=False,
        note="OTA; impractical for whole images, see airtime_estimate()"),
}


def airtime_estimate(n_bytes, method, duty=1.0):
    """Seconds to move n_bytes over this method's link at `duty` occupancy."""
    bps = LINK_BPS.get(method)
    if not bps:
        raise ValueError("unknown method %r" % (method,))
    if not 0.0 < duty <= 1.0:
        raise ValueError("duty must be in (0, 1], not %r" % (duty,))
    return (n_bytes * 8.0) / bps / duty


class UpdateRefused(Exception):
    """A method was asked for that cannot or should not be used."""


def choose_method(requested=None, enabled=(), image_len=None):
    """Resolve the method to use, or raise UpdateRefused saying why not.

    `enabled` is the set of wireless methods an operator has deliberately
    turned on. Absent from it, a wireless method is refused even if asked for:
    enabling remote firmware updates is a decision about how a device can be
    taken over, not a convenience setting.
    """
    method = (requested or DEFAULT_METHOD).lower()
    if method not in CAPABILITIES:
        raise UpdateRefused(
            "unknown method %r; known methods are %s"
            % (method, ", ".join(ALL_METHODS)))

    cap = CAPABILITIES[method]
    if method == METHOD_USB:
        return method              # always available, always permitted

    if method not in enabled:
        raise UpdateRefused(
            "%s updates are not enabled on this device. USB is the default and "
            "the only method enabled out of the box, because a wireless update "
            "path is a way to replace the firmware without touching the "
            "hardware. Enable it explicitly if that is what you want."
            % method)

    if method == METHOD_LORA and image_len:
        secs = airtime_estimate(image_len, METHOD_LORA, LORA_MAX_DUTY)
        if secs > LORA_MAX_SECONDS:
            full = airtime_estimate(image_len, METHOD_LORA, 1.0)
            raise UpdateRefused(
                "refusing a %d-byte image over LoRa: %.0f min of solid airtime, "
                "or %.1f h at a %d%% duty that leaves the mesh usable. LoRa "
                "carries the position reports this system exists to deliver, so "
                "an update that saturates it has broken the thing it is "
                "updating. Use USB, WiFi or BLE."
                % (image_len, full / 60.0, secs / 3600.0, LORA_MAX_DUTY * 100))

    if not cap.implemented:
        raise UpdateRefused(
            "%s updates are enabled but NOT IMPLEMENTED: the firmware has no "
            "OTA receiver yet, so there is nothing on the far end to accept the "
            "image. Use USB. (%s)" % (method, cap.note))
    return method


# Images that live in the same build directory but must NEVER be written to
# the app offset. Offering them is not a cosmetic problem: the bootloader and
# the partition table belong at 0x0 and 0x8000, and putting either at 0x10000
# produces a board that fails its own image check.
NOT_APP_IMAGES = frozenset((
    "bootloader.bin", "partitions.bin", "partition-table.bin",
    "boot_app0.bin", "ota_data_initial.bin",
))

# An app image is hundreds of kilobytes. The bootloader is ~15 KB, so a floor
# well above it is a second, independent guard.
MIN_APP_IMAGE_BYTES = 64 * 1024


def is_app_image(path):
    """Is this plausibly an APPLICATION image?

    esp_image_sha256() is not sufficient on its own, and that is the point of
    this function: **bootloader.bin passes it.** It is a perfectly valid ESP
    image with the same 0xE9 magic, so the validator that protects against
    garbage does not protect against writing the bootloader over the app. The
    name and the size do.
    """
    if os.path.basename(path) in NOT_APP_IMAGES:
        return False
    try:
        if os.path.getsize(path) < MIN_APP_IMAGE_BYTES:
            return False
        with open(path, "rb") as f:
            _esp_image_sha256(f.read())
    except Exception:
        return False
    return True


# -- transports -------------------------------------------------------------
#
# EspFlasher talks to a port object, nothing more. That seam is what lets the
# same proven ROM-bootloader code run on a laptop and on a phone.
#
# A transport must provide:
#     read(n) -> bytes        up to n bytes, may be short, may be b""
#     write(b)                all of b, flushed
#     set_dtr(bool)           GPIO0 on an ESP32
#     set_rts(bool)           EN on an ESP32
#     close()
#
# set_dtr/set_rts are NOT optional and must not be silent no-ops. They are how
# the chip is put into download mode and taken out again, and a transport that
# accepts them and does nothing produces a board that looks bricked: it sits in
# the ROM bootloader answering SLIP, which shares 0xC0 framing with KISS, so
# every diagnostic misreads it. That is precisely the state the Android CDC
# driver would have produced -- its setDTR/setRTS were empty.


class AndroidUsbTransport(object):
    """Phone-side transport, delegating to the app's USB layer.

    Constructed with a Kotlin object (through Chaquopy) exposing the same five
    operations. Kept deliberately thin: the host app owns device permission,
    the re-enumeration into the ROM's 0x303A/0x1001 device, and the endpoint
    plumbing, because all three need Android APIs that have no business in the
    flashing protocol.
    """

    def __init__(self, bridge):
        missing = [m for m in ("read", "write", "setDtr", "setRts", "close")
                   if not hasattr(bridge, m)]
        if missing:
            raise ValueError(
                "USB bridge is missing %s; a transport that cannot assert "
                "DTR/RTS cannot enter or leave download mode"
                % ", ".join(missing))
        self._b = bridge

    def read(self, n):
        return bytes(self._b.read(n) or b"")

    def write(self, b):
        self._b.write(bytes(b))

    def set_dtr(self, v):
        self._b.setDtr(bool(v))

    def set_rts(self, v):
        self._b.setRts(bool(v))

    def close(self):
        try:
            self._b.close()
        except Exception:
            pass


def describe_methods(image_len=None):
    """Human-readable capability table, for a CLI or a settings screen."""
    rows = []
    for m in ALL_METHODS:
        c = CAPABILITIES[m]
        if image_len:
            duty = LORA_MAX_DUTY if m == METHOD_LORA else 1.0
            secs = airtime_estimate(image_len, m, duty)
            t = ("%.0f s" % secs) if secs < 120 else ("%.0f min" % (secs / 60))
            if m == METHOD_LORA:
                t += " @%d%% duty" % (LORA_MAX_DUTY * 100)
        else:
            t = "-"
        rows.append((
            m + (" (default)" if m == DEFAULT_METHOD else ""),
            "yes" if c.implemented else "NO",
            "yes" if c.can_recover_brick else "no",
            "no" if c.needs_cable else "yes",
            t, c.note))
    return rows


def selftest():
    bad = 0

    def ok(cond, what):
        nonlocal bad
        if not cond:
            bad += 1
            print("  FAIL %s" % what)

    # Default and USB
    ok(choose_method() == METHOD_USB, "default is usb")
    ok(choose_method("USB") == METHOD_USB, "method name is case-insensitive")
    ok(choose_method(METHOD_USB, enabled=()) == METHOD_USB,
       "usb needs no enabling")

    # Wireless is refused unless enabled...
    for m in (METHOD_WIFI, METHOD_BLE, METHOD_LORA):
        try:
            choose_method(m)
            ok(False, "%s refused when not enabled" % m)
        except UpdateRefused as e:
            ok("not enabled" in str(e), "%s refusal explains itself" % m)

    # ...and then refused again because there is no receiver.
    for m in (METHOD_WIFI, METHOD_BLE):
        try:
            choose_method(m, enabled=(m,))
            ok(False, "%s refused as unimplemented" % m)
        except UpdateRefused as e:
            ok("NOT IMPLEMENTED" in str(e),
               "%s says it is unimplemented, not just broken" % m)

    # Unknown method
    try:
        choose_method("telepathy")
        ok(False, "unknown method refused")
    except UpdateRefused as e:
        ok("unknown method" in str(e), "unknown method names itself")

    # Airtime arithmetic
    # 3125 bytes is 25000 bits, which is exactly 4 s at 6250 bps. Chosen so
    # the check is exact rather than nearly exact.
    ok(abs(airtime_estimate(3125, METHOD_LORA) - 4.0) < 1e-9,
       "25000 bits over 6250 bps is 4 s")
    ok(abs(airtime_estimate(3125, METHOD_LORA, 0.5) - 8.0) < 1e-9,
       "half duty takes twice as long")
    for duty in (0.0, -1.0, 1.5):
        try:
            airtime_estimate(100, METHOD_LORA, duty)
            ok(False, "duty %r refused" % duty)
        except ValueError:
            ok(True, "duty %r refused" % duty)
    try:
        airtime_estimate(100, "smoke-signal")
        ok(False, "unknown method refused by airtime_estimate")
    except ValueError:
        ok(True, "unknown method refused by airtime_estimate")

    # A real image over LoRa is refused WITH NUMBERS. ~1.98 MB is this
    # project's actual image size.
    try:
        choose_method(METHOD_LORA, enabled=(METHOD_LORA,), image_len=1981536)
        ok(False, "a whole image over LoRa is refused")
    except UpdateRefused as e:
        s = str(e)
        ok("min of solid airtime" in s, "LoRa refusal quantifies the cost")
        ok("broken the thing it is updating" in s,
           "LoRa refusal says why it matters")
    # A tiny payload is NOT refused on airtime grounds -- it still fails on the
    # missing receiver, which is the honest reason.
    try:
        choose_method(METHOD_LORA, enabled=(METHOD_LORA,), image_len=256)
        ok(False, "tiny LoRa payload still refused")
    except UpdateRefused as e:
        ok("NOT IMPLEMENTED" in str(e),
           "a small image fails on the receiver, not on airtime")

    # A transport that cannot assert DTR/RTS must be rejected at construction,
    # not discovered when a board will not leave the bootloader.
    class Dumb(object):
        def read(self, n): return b""
        def write(self, b): pass
        def close(self): pass
    try:
        AndroidUsbTransport(Dumb())
        ok(False, "a transport without DTR/RTS is rejected")
    except ValueError as e:
        ok("setDtr" in str(e), "and the error names what is missing")

    class Good(object):
        def __init__(self): self.dtr = self.rts = None; self.out = b""
        def read(self, n): return b"\xc0"
        def write(self, b): self.out += bytes(b)
        def setDtr(self, v): self.dtr = v
        def setRts(self, v): self.rts = v
        def close(self): pass
    g = Good()
    t = AndroidUsbTransport(g)
    t.write(b"hi"); t.set_dtr(True); t.set_rts(False)
    ok(g.out == b"hi", "bytes reach the bridge")
    ok(g.dtr is True and g.rts is False, "line state reaches the bridge")
    ok(t.read(1) == b"\xc0", "bytes come back")

    # Capability table
    ok(CAPABILITIES[METHOD_USB].can_recover_brick,
       "usb is the recovery path")
    ok(not any(CAPABILITIES[m].can_recover_brick
               for m in (METHOD_WIFI, METHOD_BLE, METHOD_LORA)),
       "no OTA method can rescue a board that will not boot")
    ok(len(describe_methods(1981536)) == len(ALL_METHODS),
       "every method is described")

    print("fw_update self-test: %d failures" % bad)
    return 1 if bad else 0


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(
        description="Update a tracker's firmware. USB by default.")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--method", default=DEFAULT_METHOD, choices=ALL_METHODS,
                   help="delivery method (default: %s)" % DEFAULT_METHOD)
    p.add_argument("--enable", action="append", default=[],
                   metavar="METHOD",
                   help="deliberately permit a wireless method")
    p.add_argument("--port", default="/dev/ttyACM0")
    p.add_argument("--image", help="path to the app image (.bin)")
    p.add_argument("--app-offset", default="0x10000")
    p.add_argument("--methods", action="store_true",
                   help="list the methods and what each can do")
    a = p.parse_args(argv)

    if a.selftest:
        return selftest()

    image_len = None
    if a.image:
        import os
        image_len = os.path.getsize(a.image)

    if a.methods:
        rows = describe_methods(image_len)
        print("%-16s %-6s %-9s %-8s %-18s %s"
              % ("method", "works", "recovers", "no cable", "transfer", "note"))
        for r in rows:
            print("%-16s %-6s %-9s %-8s %-18s %s" % r)
        return 0

    try:
        method = choose_method(a.method, enabled=tuple(a.enable),
                               image_len=image_len)
    except UpdateRefused as e:
        sys.stderr.write("refused: %s\n" % e)
        return 2

    if not a.image:
        sys.stderr.write("error: --image is required to flash\n")
        return 2

    if method == METHOD_USB:
        # Delegate to the proven path rather than reimplementing it.
        import esp_flash
        return esp_flash.main(["--port", a.port, "commission",
                               "%s=%s" % (a.app_offset, a.image),
                               "--app-offset", a.app_offset])

    sys.stderr.write("internal error: %s passed policy but has no "
                     "implementation\n" % method)
    return 2


if __name__ == "__main__":
    sys.exit(main())
