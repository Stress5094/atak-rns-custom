"""Flashing a tracker from the phone.

The protocol code is NOT reimplemented here. `esp_flash.py` is the same file
the laptop runs, copied in because Chaquopy only ships what is under
app/src/main/python. The laptop tool's copy is the source of truth; this
one is refreshed from it. A phone-specific reimplementation of a ROM
bootloader protocol would be a second thing to keep correct, and the laptop
one is the one proven on hardware.

Only two things differ on a phone:

  * **The port.** There is no /dev path. Kotlin owns the USB device, the
    permission grant and the endpoints, and hands over an object with
    read/write/setDtr/setRts/close -- see fw_update.AndroidUsbTransport.
  * **Acquiring it repeatedly.** The board re-enumerates on the way into the
    ROM bootloader (it becomes Espressif's 0x303A/0x1001) and again on the way
    back out, so the connection in hand dies twice during one flash. Hence a
    FACTORY rather than a port: every stage asks Kotlin for the device as it
    is now.
"""

import esp_flash
import fw_update


class _Args(object):
    """What esp_flash.commission expects, without argparse."""

    def __init__(self, image_path, app_offset):
        # Only used in messages on this path; the real port comes from the
        # factory below.
        self.port = "usb"
        self.spec = ["%s=%s" % (app_offset, image_path)]
        self.app_offset = app_offset
        # The ROM-only path drops this board about 5-6 s into a write. The
        # app carries the ESP32-S3 stub, so use it; --no-stub is the laptop
        # comparison, not something the phone needs.
        self.stub = True


def inspect_image(path):
    """What the UI should say about an image BEFORE offering to write it.

    Returns a dict rather than raising, because "this file is not a firmware
    image" is a thing to show on screen, not a crash.
    """
    import os
    out = {"path": path, "name": os.path.basename(path), "ok": False,
           "size": 0, "hash": "", "why": ""}
    try:
        out["size"] = os.path.getsize(path)
        with open(path, "rb") as f:
            raw = f.read()
        out["hash"] = esp_flash.esp_image_sha256(raw).hex()
    except Exception as e:
        out["why"] = "%s: %s" % (type(e).__name__, e)
        return out
    # The hash alone is not enough: bootloader.bin passes it, and writing the
    # bootloader to the app offset produces a board that fails its own image
    # check. Name and size are what separate them.
    if not fw_update.is_app_image(path):
        out["why"] = ("not an application image (the bootloader and partition "
                      "table pass the hash check but belong at 0x0 and 0x8000)")
        return out
    out["ok"] = True
    return out


def flash(factory, image_path, app_offset="0x10000", log=None, progress=None):
    """Write `image_path` to the attached board and hand it its own hash.

    `factory.open()` must return a FRESH port each call (see the module note).
    `log.log(str)` and `progress.progress(seq, blocks)` are called from this
    thread, so the caller marshals them onto the UI thread itself.

    Returns 0 on success, non-zero otherwise -- the same codes the CLI exits
    with, so a failure here and a failure on a laptop are the same failure.
    """
    def port_factory():
        return fw_update.AndroidUsbTransport(factory.open())

    emit = (lambda m: log.log(m)) if log is not None else None
    prog = ((lambda seq, blocks: progress.progress(seq, blocks))
            if progress is not None else None)

    info = inspect_image(image_path)
    if not info["ok"]:
        if emit:
            emit("error: %s" % (info["why"] or "unusable image"))
        return 2
    if emit:
        emit("image %s, %d bytes, hash %s"
             % (info["name"], info["size"], info["hash"]))

    return esp_flash.commission(_Args(image_path, app_offset),
                                log=emit, progress=prog,
                                port_factory=port_factory)
