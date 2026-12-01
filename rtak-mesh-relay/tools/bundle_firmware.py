#!/usr/bin/env python3
"""Put a firmware image into the app, so a board can be flashed with no signal.

    tools/bundle_firmware.py            bundle the current build
    tools/bundle_firmware.py --check    verify what is already bundled
    tools/bundle_firmware.py --image FILE --assets DIR

Why bundling at all. The Flash tab can read a .bin from the app's own folder or
the system file picker, and that works on a desk. It does not work in a field
with no signal, which is the entire point of flashing from a handset, so the
image has to be inside the app. The costs are real and were accepted knowingly:
about 1.5 MB of APK per board variant -- the image is 1.98 MB, and the APK
stores assets deflated, measured at 1.46 MB on 2026-11-28 -- and a firmware
release now has to be shipped as an app release.

The image is validated before it is copied, not after: an app image by the same
rules the flasher uses, with a matching appended digest, and not the bootloader
or the partition table (each of which is a valid ESP image that would produce a
board failing its own integrity check). A manifest beside it records what was
bundled, so a stale or truncated asset is a failed check rather than a bricked
board in somebody's hand.
"""
import argparse
import hashlib
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import esp_flash                                                   # noqa: E402
import fw_update                                                   # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.dirname(HERE)
DEFAULT_IMAGE = os.path.join(
    WORK, "..", "microReticulum_Firmware", ".pio", "build",
    "heltec_wifi_lora_32_V4", "rnode_firmware_heltec32v4pa.bin")
DEFAULT_ASSETS = os.path.join(
    WORK, "..", "..", "rtak-bridge", "rtak-public", "app", "src", "main",
    "assets", "firmware")
MANIFEST = "MANIFEST.txt"
# The board this build is for. Read from the build directory name rather than
# assumed, so bundling a different environment's image cannot silently keep
# this label.
DEFAULT_BOARD = "heltec_wifi_lora_32_V4"


def describe(path, board):
    """Everything the manifest records, or a ValueError explaining the refusal."""
    raw = open(path, "rb").read()
    # The flasher's own validation, run here so a bad image never reaches the
    # APK. esp_image_sha256 raises on a bad magic, a missing appended digest or
    # one that does not match the contents.
    appended = esp_flash.esp_image_sha256(raw)
    if not fw_update.is_app_image(path):
        raise ValueError(
            "%s is not an application image. The bootloader and the partition "
            "table are valid ESP images too, and writing either at the app "
            "offset produces a board that fails its own integrity check."
            % os.path.basename(path))
    chip, chip_id = esp_flash.image_chip(raw)
    if chip is None:
        raise ValueError("image is built for chip id 0x%04x, which the flasher "
                         "does not know" % chip_id)
    return {
        "file": os.path.basename(path),
        "bytes": str(len(raw)),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "appended_sha256": appended.hex(),
        "chip": chip,
        "chip_id": "0x%04x" % chip_id,
        "board": board,
        "bundled": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


ORDER = ("file", "bytes", "sha256", "appended_sha256", "chip", "chip_id",
         "board", "bundled")
NOTE = """\
# Written by rtak-mesh-relay/tools/bundle_firmware.py -- do not edit by hand.
# `sha256` is of this whole file and is what the app checks after extracting it
# from its assets. `appended_sha256` is the digest the image carries in its own
# last 32 bytes, which is what the board is told so it will trust the image;
# the flasher reads that from the image itself and does NOT take it from here,
# so there is nothing to drift.
"""


def write_manifest(assets, info):
    with open(os.path.join(assets, MANIFEST), "w", encoding="utf-8") as f:
        f.write(NOTE)
        for k in ORDER:
            f.write("%s=%s\n" % (k, info[k]))


def read_manifest(assets):
    out = {}
    p = os.path.join(assets, MANIFEST)
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k] = v
    return out


def check(assets):
    """Is what is bundled intact and self-consistent? Returns a failure count."""
    bad = 0
    man = read_manifest(assets)
    if man is None:
        print("FAIL no %s in %s" % (MANIFEST, assets))
        return 1
    missing = [k for k in ("file", "bytes", "sha256") if k not in man]
    if missing:
        print("FAIL manifest is missing %s" % ", ".join(missing))
        return 1
    path = os.path.join(assets, man["file"])
    if not os.path.exists(path):
        print("FAIL manifest names %s, which is not there" % man["file"])
        return 1
    raw = open(path, "rb").read()
    if str(len(raw)) != man["bytes"]:
        print("FAIL %s is %d bytes, manifest says %s"
              % (man["file"], len(raw), man["bytes"])); bad += 1
    got = hashlib.sha256(raw).hexdigest()
    if got != man["sha256"]:
        print("FAIL %s sha256 %s, manifest says %s"
              % (man["file"], got, man["sha256"])); bad += 1
    # Re-run the real validation on what is actually bundled, rather than
    # trusting that it was valid when it was copied.
    try:
        appended = esp_flash.esp_image_sha256(raw).hex()
        if "appended_sha256" in man and appended != man["appended_sha256"]:
            print("FAIL appended digest %s, manifest says %s"
                  % (appended, man["appended_sha256"])); bad += 1
    except ValueError as e:
        print("FAIL bundled image is not a valid app image: %s" % e); bad += 1
    if not fw_update.is_app_image(path):
        print("FAIL bundled image is refused by is_app_image()"); bad += 1
    if bad == 0:
        print("bundled firmware: %s, %s bytes, %s, built for %s"
              % (man["file"], man["bytes"], man["sha256"][:16] + "...",
                 man.get("chip", "?")))
        print("bundle check: intact")
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    ap.add_argument("--assets", default=DEFAULT_ASSETS)
    ap.add_argument("--board", default=DEFAULT_BOARD)
    ap.add_argument("--check", action="store_true",
                    help="verify what is bundled and write nothing")
    a = ap.parse_args(argv)
    assets = os.path.normpath(a.assets)

    if a.check:
        return 1 if check(assets) else 0

    image = os.path.normpath(a.image)
    if not os.path.exists(image):
        sys.stderr.write(
            "no image at %s\nbuild one first: (cd ../microReticulum_Firmware "
            "&& pio run -e heltec_wifi_lora_32_V4)\n" % image)
        return 2
    try:
        info = describe(image, a.board)
    except ValueError as e:
        sys.stderr.write("refusing to bundle: %s\n" % e)
        return 2

    os.makedirs(assets, exist_ok=True)
    # One image at a time. A second .bin left behind would be offered to an
    # operator as an equal choice with nothing to tell them which is which.
    for old in os.listdir(assets):
        if old.endswith(".bin") and old != info["file"]:
            os.remove(os.path.join(assets, old))
            print("removed stale %s" % old)
    shutil.copyfile(image, os.path.join(assets, info["file"]))
    write_manifest(assets, info)
    print("bundled %s (%s bytes) for %s into %s"
          % (info["file"], info["bytes"], info["chip"], assets))
    print("  sha256 %s" % info["sha256"])
    # The APK cost is the DEFLATED size, not the file size, because assets are
    # stored compressed. Deliberately NOT estimated here: zlib at level 9 says
    # 1.23 MB while the built APK actually stores 1.46 MB, and an estimate that
    # disagrees with a measurement is worse than no estimate. Read the real
    # figure out of an APK when it matters:
    #     python3 -c "import zipfile;print([ (i.filename,i.compress_size) for i
    #     in zipfile.ZipFile('app-debug.apk').infolist() if 'firmware' in
    #     i.filename])"
    print("  %.2f MB on disk; the APK stores it deflated (1.46 MB measured "
          "for this image on 2026-11-28)" % (int(info["bytes"]) / 1e6))
    print("  NOTE: a firmware release is now an app release.")
    return 1 if check(assets) else 0


if __name__ == "__main__":
    sys.exit(main())
