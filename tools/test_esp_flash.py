#!/usr/bin/env python3
"""The flasher's refusals, driven against a fake ESP32 ROM bootloader.

Why this exists. esp_flash.py was proven on the bench against a real board, and
`--selftest` covers SLIP, the checksum and the hash frame. What neither covers
is the part that matters most in the field: the REFUSALS. Writing an S3 image to
another part, or the bootloader to the app offset, bricks a board in a way a
field operator cannot recover -- and both guards had only ever been read, never
executed. `commission()` as a whole had never run without a board at all.

It is testable because the module takes an injected transport: FakeRom below
speaks the real protocol -- SLIP framing, the command header, the status-byte
offset, compressed writes, the MD5 check -- over that same seam. So these tests
exercise the real orchestration, not a description of it.

    python3 -I tools/test_esp_flash.py

No board, no pyserial, no network. Run by `make test`.
"""
import hashlib
import os
import struct
import sys
import tempfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import esp_flash                                                   # noqa: E402
import esp_stub                                                    # noqa: E402
import fw_update                                                   # noqa: E402

checks = 0
failures = 0


def ok(cond, what, detail=""):
    global checks, failures
    checks += 1
    if not cond:
        failures += 1
        print("  FAIL  %s%s%s" % (what, " -- " if detail else "", detail))


# -- building images the validator will accept -------------------------------

S3_CHIP_ID = 0x0009          # as the real 2026-11-22 build reports

def app_image(size=128 * 1024, magic=esp_flash.ESP_IMAGE_MAGIC,
              hash_appended=True, corrupt_hash=False, filler=b"\xa5",
              chip_id=S3_CHIP_ID):
    """An ESP application image, as valid as the validator can tell."""
    body = bytearray(filler * size)
    body[0] = magic
    o = esp_flash.ESP_IMAGE_CHIP_ID_OFFSET
    body[o:o + 2] = struct.pack("<H", chip_id)
    body[esp_flash.ESP_HASH_APPENDED_OFFSET] = 1 if hash_appended else 0
    if not hash_appended:
        return bytes(body)
    content = bytes(body[:-esp_flash.SHA256_SIZE])
    digest = hashlib.sha256(content).digest()
    if corrupt_hash:
        digest = bytes([digest[0] ^ 0xFF]) + digest[1:]
    return content + digest


# -- a fake ESP32-S3 ROM bootloader ------------------------------------------

class FakeRom(object):
    """Speaks the ROM loader protocol over the transport seam EspFlasher uses.

    Faithful in the ways the tests depend on: the reply header layout, the
    status bytes AFTER any response data (getting that offset wrong reads a
    failure as a success, which is why esp_flash.py has a comment about it),
    and compressed writes decompressed into a flash map so what was actually
    written can be checked rather than assumed.
    """

    S3_MAGIC = 0x00000009

    def __init__(self, magic=S3_MAGIC, answer_sync=True, md5_override=None,
                 stub_answers=True, drop_data_once=False):
        self.magic = magic
        self.answer_sync = answer_sync
        self.md5_override = md5_override
        self.stub_answers = stub_answers
        self.drop_data_once = drop_data_once
        self.stub_running = False
        self.mem = {}              # RAM offset -> bytes the ROM was given
        self._mem_off = None
        self.stub_begin_params = None
        self.flash = {}            # offset -> bytes actually written
        self.kiss_frames = []      # non-ROM frames, i.e. the hash sends
        self.lines = []            # ('dtr'|'rts', bool) in order
        self.opens = 0
        self.closes = 0
        self._rx = esp_flash.SlipReader()
        self._out = bytearray()
        self._cur = None

    # transport ------------------------------------------------------------
    def read(self, n):
        take, self._out = bytes(self._out[:n]), self._out[n:]
        return take

    def write(self, b):
        for frame in self._rx.feed(bytes(b)):
            if len(frame) >= 8 and frame[0] == 0x00:
                self._command(frame)
            else:
                self.kiss_frames.append(frame)

    def set_dtr(self, v):
        self.lines.append(("dtr", bool(v)))

    def set_rts(self, v):
        self.lines.append(("rts", bool(v)))

    def close(self):
        self.closes += 1

    def factory(self):
        def f():
            self.opens += 1
            return self
        return f

    # protocol -------------------------------------------------------------
    def _reply(self, op, value=0, data=b"", status=b"\x00\x00"):
        body = data + status
        self._out += esp_flash.slip_encode(
            struct.pack("<BBHI", 1, op, len(body), value) + body)

    def _command(self, frame):
        _dirn, op, _ln, _chk = struct.unpack("<BBHI", frame[:8])
        data = frame[8:]
        E = esp_flash
        if op == E.ESP_SYNC:
            if self.answer_sync:
                self._reply(op)
        elif op == E.ESP_READ_REG:
            self._reply(op, value=self.magic)
        elif op == E.ESP_MEM_BEGIN:
            _size, _blocks, _bs, off = struct.unpack("<IIII", data[:16])
            self._mem_off = off
            self.mem.setdefault(off, bytearray())
            self._reply(op)
        elif op == E.ESP_MEM_DATA:
            ln, _seq, _z0, _z1 = struct.unpack("<IIII", data[:16])
            self.mem.setdefault(self._mem_off, bytearray()).extend(
                data[16:16 + ln])
            self._reply(op)
        elif op == E.ESP_MEM_END:
            self.stub_running = True
            if self.stub_answers:
                # The stub's announcement is raw, not a SLIP reply. The real
                # ROM does not reliably answer MEM_END either.
                self._out += b"OHAI"
        elif op in (E.ESP_SPI_ATTACH, E.ESP_SPI_SET_PARAMS):
            self._reply(op)
        elif op == E.ESP_FLASH_BEGIN:
            erase_size, blocks, bs, offset = struct.unpack("<IIII", data[:16])
            self.stub_begin_params = (erase_size, blocks, bs, offset)
            self._cur = {"offset": offset, "out": bytearray()}
            self.flash[offset] = b""
            self._reply(op)
        elif op == E.ESP_FLASH_DATA:
            ln, seq, _z0, _z1 = struct.unpack("<IIII", data[:16])
            c = self._cur
            # A retried block carries the same seq and overwrites the same
            # bytes, exactly as the real stub writes at offset + seq*block.
            pos = seq * 1024
            end = pos + ln
            if len(c["out"]) < end:
                c["out"].extend(b"\x00" * (end - len(c["out"])))
            c["out"][pos:end] = data[16:16 + ln]
            self.flash[c["offset"]] = bytes(c["out"])
            if self.drop_data_once:
                self.drop_data_once = False   # a lost reply, not a lost write
                return
            self._reply(op)
        elif op == E.ESP_FLASH_END:
            self._reply(op)
        elif op == E.ESP_FLASH_DEFL_BEGIN:
            if self.stub_running:
                size, blocks, bs, offset = struct.unpack("<IIII", data[:16])
                self.stub_begin_params = (size, blocks, bs, offset)
            else:
                _erase, _blocks, _bs, offset, _enc = struct.unpack(
                    "<IIIII", data[:20])
            self._cur = {"offset": offset, "dec": zlib.decompressobj(),
                         "out": bytearray()}
            self.flash[offset] = b""
            self._reply(op)
        elif op == E.ESP_FLASH_DEFL_DATA:
            ln, _seq, _z0, _z1 = struct.unpack("<IIII", data[:16])
            block = data[16:16 + ln]
            c = self._cur
            c["out"] += c["dec"].decompress(bytes(block))
            self.flash[c["offset"]] = bytes(c["out"])
            if self.drop_data_once:
                self.drop_data_once = False   # a lost reply, not a lost write
                return
            self._reply(op)
        elif op == E.ESP_FLASH_DEFL_END:
            self._reply(op)
        elif op == E.ESP_SPI_FLASH_MD5:
            offset, size, _z0, _z1 = struct.unpack("<IIII", data[:16])
            if self.md5_override is not None:
                got = self.md5_override
                if isinstance(got, str):
                    got = got.encode("ascii")
            else:
                digest = hashlib.md5(self.flash.get(offset, b"")[:size]).digest()
                # ROM returns 32 hex characters; the stub returns the 16 raw
                # bytes. Reading the wrong length shifts the status bytes.
                got = digest if self.stub_running else digest.hex().encode("ascii")
            self._reply(op, data=got)
        else:
            self._reply(op, status=b"\x01\x05")   # unknown op: a real failure


class Args(object):
    def __init__(self, spec, app_offset="0x10000", port="fake", stub=False):
        self.port = port
        self.spec = spec
        self.app_offset = app_offset
        self.stub = stub


def write_temp(d, name, data):
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.write(data)
    return p


def kiss_unescape(frame):
    """The payload of a KISS frame as SlipReader hands it over (no FENDs)."""
    out = bytearray()
    i = 0
    while i < len(frame):
        b = frame[i]
        if b == esp_flash.KISS_FESC and i + 1 < len(frame):
            nxt = frame[i + 1]
            out.append(esp_flash.KISS_FEND if nxt == esp_flash.KISS_TFEND
                       else esp_flash.KISS_FESC)
            i += 2
            continue
        out.append(b)
        i += 1
    return bytes(out)


# -- image validation --------------------------------------------------------

def test_image_validation():
    print("an image is accepted only when it really is one")
    img = app_image()
    ok(esp_flash.esp_image_sha256(img) == img[-32:],
       "a valid image's digest is its appended one")

    plain = app_image(size=4096, hash_appended=False)
    ok(esp_flash.esp_image_sha256(plain) == hashlib.sha256(plain).digest(),
       "without the appended flag, the whole image is hashed")

    def refuses(data, why):
        try:
            esp_flash.esp_image_sha256(data)
            ok(False, "refuses %s" % why, "it was accepted")
        except ValueError:
            ok(True, "refuses %s" % why)

    refuses(b"", "an empty file")
    refuses(b"\xe9" + b"\x00" * 10, "a file shorter than the header")
    refuses(app_image(magic=0x00), "the wrong magic")
    refuses(b"\xe9" + b"\x00" * 22 + b"\x01" + b"\x00" * 8,
            "the appended flag with no room for a digest")
    # The one the existing selftest does not reach, and the one that matters:
    # a well-formed image whose digest does not match its bytes. A board
    # flashed with that fails its own integrity check and sits with the radio
    # off while every other diagnostic reads healthy.
    refuses(app_image(corrupt_hash=True), "a digest that does not match")


def test_app_image_guard():
    print("the bootloader trap: two independent guards, both needed")
    d = tempfile.mkdtemp()
    good = write_temp(d, "rnode_firmware_heltec32v4pa.bin", app_image())
    ok(fw_update.is_app_image(good), "a real app image passes")

    # The whole point: a bootloader is a VALID ESP image with the same magic,
    # so the digest check cannot tell it apart. Name and size can.
    boot_bytes = app_image(size=15 * 1024)
    ok(esp_flash.esp_image_sha256(boot_bytes) == boot_bytes[-32:],
       "a bootloader-sized image passes the digest check")
    boot = write_temp(d, "bootloader.bin", boot_bytes)
    ok(not fw_update.is_app_image(boot),
       "but is refused as an app image, by name and by size")

    for name in ("partitions.bin", "partition-table.bin", "boot_app0.bin",
                 "ota_data_initial.bin"):
        p = write_temp(d, name, app_image())
        ok(not fw_update.is_app_image(p), "refuses %s by name" % name)

    small = write_temp(d, "small_but_valid.bin", app_image(size=63 * 1024))
    ok(not fw_update.is_app_image(small), "refuses anything under 64 KiB")
    ok(fw_update.is_app_image(write_temp(d, "just_big_enough.bin",
                                         app_image(size=64 * 1024))),
       "accepts exactly 64 KiB")
    ok(not fw_update.is_app_image(write_temp(d, "notes.txt", b"x" * 70000)),
       "refuses a large file that is not an image")
    ok(not fw_update.is_app_image(os.path.join(d, "absent.bin")),
       "refuses a path that does not exist")


# -- commission, end to end --------------------------------------------------

def test_commission_happy_path():
    print("a good flash writes the image, verifies it, and hands over the hash")
    d = tempfile.mkdtemp()
    img = app_image()
    path = write_temp(d, "rnode_firmware_heltec32v4pa.bin", img)
    rom = FakeRom()
    logs = []
    rc = esp_flash.commission(Args(["0x10000=" + path]), log=logs.append,
                              port_factory=rom.factory())
    ok(rc == 0, "returns 0", "got %r: %s" % (rc, "; ".join(logs[-2:])))
    ok(rom.flash.get(0x10000) == img,
       "the image reached flash at the app offset, byte for byte",
       "wrote %d of %d bytes" % (len(rom.flash.get(0x10000, b"")), len(img)))
    ok(len(rom.flash) == 1, "and nothing was written anywhere else")
    ok(any("MATCH" in m for m in logs), "the md5 check is reported as matching")

    # The hash step. A board flashed without it boots, answers everything, and
    # never transmits -- so "flashed" without this is not commissioned.
    ok(len(rom.kiss_frames) == esp_flash.HASH_SEND_ATTEMPTS,
       "the hash frame is sent %d times, not once"
       % esp_flash.HASH_SEND_ATTEMPTS,
       "sent %d" % len(rom.kiss_frames))
    if rom.kiss_frames:
        payload = kiss_unescape(rom.kiss_frames[0])
        ok(payload[0] == esp_flash.CMD_FIRMWARE_HASH,
           "the frame carries command 0x58")
        ok(payload[1:] == img[-32:],
           "and the image's own appended digest, unaltered")
        ok(all(kiss_unescape(f) == payload for f in rom.kiss_frames),
           "every resend is identical")
    ok(rom.opens == 2 + esp_flash.HASH_SEND_ATTEMPTS,
       "the port is re-acquired for every stage, because the board "
       "re-enumerates", "opened %d times" % rom.opens)


def test_commission_uses_the_stub():
    print("the stub is uploaded to RAM and its flash parameters are used")
    d = tempfile.mkdtemp()
    img = app_image()
    path = write_temp(d, "rnode_firmware_heltec32v4pa.bin", img)
    rom = FakeRom()
    logs = []
    rc = esp_flash.commission(Args(["0x10000=" + path], stub=True),
                              log=logs.append, port_factory=rom.factory())
    ok(rc == 0, "returns 0", "got %r: %s" % (rc, "; ".join(logs[-2:])))
    stub = esp_stub.ESP32S3
    ok(bytes(rom.mem.get(stub.text_start, b"")) == stub.text,
       "the stub text reached RAM at its load address")
    ok(bytes(rom.mem.get(stub.data_start, b"")) == stub.data,
       "and the stub data reached RAM at its load address")
    ok(rom.stub_running, "the stub was started")
    ok(rom.stub_begin_params is not None,
       "the stub's flash BEGIN was sent")
    if rom.stub_begin_params:
        unc, blocks, bs, _off = rom.stub_begin_params
        want_blocks = (len(zlib.compress(img, 9)) + 1023) // 1024
        ok(unc == len(img),
           "with the uncompressed image length in BEGIN",
           str(rom.stub_begin_params))
        ok(blocks == want_blocks,
           "and one block per compressed 1 KiB chunk",
           str(rom.stub_begin_params))
        ok(bs == 1024, "and a 1 KiB block size", str(rom.stub_begin_params))
    ok(rom.flash.get(0x10000) == img,
       "the image reached flash byte for byte through the stub")
    ok(any("stub running" in m for m in logs), "the trace says the stub ran")
    ok(len(rom.kiss_frames) == esp_flash.HASH_SEND_ATTEMPTS,
       "and the hash is still sent after the reset",
       "sent %d" % len(rom.kiss_frames))


def test_commission_refuses_a_stub_that_never_starts():
    print("a stub that does not answer OHAI stops the flash")
    d = tempfile.mkdtemp()
    path = write_temp(d, "app.bin", app_image())
    rom = FakeRom(stub_answers=False)
    logs = []
    rc = esp_flash.commission(Args(["0x10000=" + path], stub=True),
                              log=logs.append, port_factory=rom.factory())
    ok(rc == 2, "returns 2", "got %r" % rc)
    ok(rom.stub_running, "the ROM was told to run it")
    ok(rom.flash == {}, "but no flash write was attempted",
       "flash holds %r" % list(rom.flash))
    ok(rom.kiss_frames == [], "and no hash was sent")
    ok(any("stub upload failed" in m for m in logs),
       "and the error names the stub", "; ".join(logs[-1:]))


def test_commission_restarts_on_a_lost_block_reply():
    print("a lost block reply restarts the whole write, not the one block")
    d = tempfile.mkdtemp()
    img = app_image()
    path = write_temp(d, "app.bin", img)
    rom = FakeRom(drop_data_once=True)
    logs = []
    old = esp_flash.EspFlasher.flash_block_timeout
    esp_flash.EspFlasher.flash_block_timeout = 0.2
    try:
        rc = esp_flash.commission(Args(["0x10000=" + path], stub=True),
                                  log=logs.append,
                                  port_factory=rom.factory())
    finally:
        esp_flash.EspFlasher.flash_block_timeout = old
    ok(rc == 0, "returns 0 after a fresh write", "got %r: %s"
       % (rc, "; ".join(logs[-2:])))
    ok(rom.flash.get(0x10000) == img,
       "and the image is complete, because the write was restarted",
       "wrote %d of %d bytes"
       % (len(rom.flash.get(0x10000, b"")), len(img)))
    ok(any("write interrupted" in m for m in logs),
       "the trace shows the lost reply and the restart")


def test_commission_refuses_an_unknown_chip():
    print("an unrecognised chip is refused BEFORE anything is written")
    d = tempfile.mkdtemp()
    path = write_temp(d, "app.bin", app_image())
    rom = FakeRom(magic=0xDEADBEEF)      # a magic in no table
    logs = []
    rc = esp_flash.commission(Args(["0x10000=" + path]), log=logs.append,
                              port_factory=rom.factory())
    ok(rc == 2, "returns 2", "got %r" % rc)
    ok(rom.flash == {}, "NOTHING was written to flash",
       "flash holds %r" % list(rom.flash))
    ok(rom.kiss_frames == [], "and no hash was sent")
    ok(any("unrecognised chip" in m for m in logs),
       "and it says why", "; ".join(logs[-1:]))


def test_commission_refuses_a_known_but_wrong_chip():
    print("a recognised chip that the image is not for is refused too")
    # This is the case the old check missed. CHIP_MAGIC knows five parts, so an
    # S3 image went onto a C3 without a word, and Heltec sells boards on both.
    d = tempfile.mkdtemp()
    path = write_temp(d, "app.bin", app_image(chip_id=S3_CHIP_ID))
    rom = FakeRom(magic=0x1B31506F)                  # a real, recognised C3
    logs = []
    rc = esp_flash.commission(Args(["0x10000=" + path]), log=logs.append,
                              port_factory=rom.factory())
    ok(rc == 2, "returns 2", "got %r" % rc)
    ok(rom.flash == {}, "NOTHING was written to flash",
       "flash holds %r" % list(rom.flash))
    ok(rom.kiss_frames == [], "and no hash was sent")
    ok(any("built for ESP32-S3 but this board is ESP32-C3" in m for m in logs),
       "and names both parts", "; ".join(logs[-1:]))

    # The mirror case: the right board, an image for something else.
    rom2 = FakeRom()                                  # an S3
    path2 = write_temp(d, "c3app.bin", app_image(chip_id=0x0005))
    logs2 = []
    rc2 = esp_flash.commission(Args(["0x10000=" + path2]), log=logs2.append,
                               port_factory=rom2.factory())
    ok(rc2 == 2, "the mirror case is refused as well", "got %r" % rc2)
    ok(rom2.flash == {}, "and writes nothing either")

    # An image for a part no table knows is a refusal, not a shrug: there is
    # no basis on which to call it compatible.
    rom3 = FakeRom()
    path3 = write_temp(d, "oddapp.bin", app_image(chip_id=0x4242))
    logs3 = []
    rc3 = esp_flash.commission(Args(["0x10000=" + path3]), log=logs3.append,
                               port_factory=rom3.factory())
    ok(rc3 == 2, "an unknown chip id in the image is refused", "got %r" % rc3)
    ok(rom3.flash == {}, "and writes nothing")
    ok(any("0x4242" in m for m in logs3), "and says which id it was")


def test_the_two_chip_tables_agree():
    print("the detect table and the image table must spell names the same way")
    # commission() compares a DETECTED name against an IMAGE name, and the two
    # come from different tables keyed on different numbers. If a name is
    # spelled differently in one, every flash onto that part is refused and the
    # message reads like nonsense. Cheap to pin, miserable to debug.
    image_names = set(esp_flash.IMAGE_CHIP_ID.values())
    for magic, name in sorted(esp_flash.CHIP_MAGIC.items()):
        ok(name in image_names,
           "%s (magic 0x%08x) can be named by an image too" % (name, magic))


def test_commission_refuses_a_bad_image_before_opening_the_port():
    print("a bad image is refused before the board is even touched")
    d = tempfile.mkdtemp()
    bad = write_temp(d, "app.bin", app_image(corrupt_hash=True))
    rom = FakeRom()
    raised = ""
    try:
        esp_flash.commission(Args(["0x10000=" + bad]), log=lambda m: None,
                             port_factory=rom.factory())
    except ValueError as e:
        raised = str(e)
    ok("does not match" in raised, "it refuses the image", raised or "no error")
    ok(rom.opens == 0, "and never opened the port", "opened %d" % rom.opens)
    ok(rom.flash == {}, "so nothing was written")


def test_commission_needs_an_image_at_the_app_offset():
    print("writing nothing at the app offset is refused, because the hash "
          "would have no source")
    d = tempfile.mkdtemp()
    path = write_temp(d, "app.bin", app_image())
    rom = FakeRom()
    logs = []
    rc = esp_flash.commission(Args(["0x8000=" + path]), log=logs.append,
                              port_factory=rom.factory())
    ok(rc == 2, "returns 2", "got %r" % rc)
    ok(rom.opens == 0, "without opening the port")
    ok(any("no image to take a hash from" in m for m in logs), "and says why")


def test_commission_stops_on_a_verify_mismatch():
    print("a flash that does not verify stops instead of carrying on")
    d = tempfile.mkdtemp()
    path = write_temp(d, "app.bin", app_image())
    rom = FakeRom(md5_override="0" * 32)
    logs = []
    rc = esp_flash.commission(Args(["0x10000=" + path]), log=logs.append,
                              port_factory=rom.factory())
    ok(rc == 2, "returns 2", "got %r" % rc)
    ok(any("MISMATCH" in m for m in logs), "and reports the mismatch")
    ok(rom.kiss_frames == [],
       "and does not hand over a hash for an image that is not there")


def test_sync_failure_is_reported():
    print("a chip that never answers sync gives a clear error")
    rom = FakeRom(answer_sync=False)
    fl = esp_flash.EspFlasher(rom, log=lambda m: None)
    msg = ""
    try:
        fl.sync(attempts=2)
    except esp_flash.EspError as e:
        msg = str(e)
    ok("did not answer sync" in msg, "it says the chip did not answer", msg)
    ok("download mode" in msg, "and points at the likely cause")


# -- the reset sequences -----------------------------------------------------

def test_reset_line_order():
    print("the reset sequences, which cost an hour when they were wrong")
    rom = FakeRom()
    fl = esp_flash.EspFlasher(rom, log=lambda m: None)
    fl.enter_download_mode()
    ok(rom.lines[0] == ("rts", False) and rom.lines[1] == ("dtr", False),
       "download mode starts from both lines released", str(rom.lines[:2]))
    ok(("dtr", True) in rom.lines, "and asserts DTR, which drives GPIO0")
    ok(rom.lines[-2:] == [("dtr", False), ("rts", False)],
       "and leaves both released", str(rom.lines[-2:]))

    rom.lines = []
    fl.hard_reset()
    # DTR drives GPIO0, RTS drives EN. Pulsing EN while DTR is still asserted
    # samples GPIO0 low and boots straight back into the ROM -- a board that
    # then looks exactly like one whose firmware will not start.
    ok(rom.lines[0] == ("dtr", False),
       "a hard reset releases DTR FIRST", str(rom.lines))
    rts = [v for (k, v) in rom.lines if k == "rts"]
    ok(rts == [True, False], "then pulses EN low and back high", str(rts))
    dtr_idx = [i for i, (k, _v) in enumerate(rom.lines) if k == "dtr"]
    rts_idx = [i for i, (k, _v) in enumerate(rom.lines) if k == "rts"]
    ok(dtr_idx and rts_idx and max(dtr_idx) < min(rts_idx),
       "with every DTR change before any RTS change", str(rom.lines))


def main():
    # Every sleep in the flasher is there for real hardware: boot time, CDC
    # re-enumeration, the gap between hash resends. None of it applies to a
    # fake, and the hash step alone would otherwise take 40 seconds.
    esp_flash.time.sleep = lambda *_a, **_k: None
    test_image_validation()
    test_app_image_guard()
    test_commission_happy_path()
    test_commission_uses_the_stub()
    test_commission_refuses_a_stub_that_never_starts()
    test_commission_restarts_on_a_lost_block_reply()
    test_commission_refuses_an_unknown_chip()
    test_commission_refuses_a_known_but_wrong_chip()
    test_the_two_chip_tables_agree()
    test_commission_refuses_a_bad_image_before_opening_the_port()
    test_commission_needs_an_image_at_the_app_offset()
    test_commission_stops_on_a_verify_mismatch()
    test_sync_failure_is_reported()
    test_reset_line_order()
    print("\n%d checks, %d failures" % (checks, failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
