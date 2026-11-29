#!/usr/bin/env python3
"""Flash an ESP32-S3 tracker board over its ROM bootloader and an in-RAM stub.

WHY THIS IS A MODULE AND NOT A SCRIPT. The point of it is to run on the PHONE:
plug a bare Heltec board into the handset and get a working tracker, with no
laptop in the field. So nothing here imports pyserial, and nothing here knows
what a /dev path is -- the caller injects a transport. On the laptop that is
pyserial (the __main__ block below); under Chaquopy it is the app's existing
USB serial layer, which already drives RNodes over USB host. Same code, proven
on the bench before any Android work exists, which is how the fm_* modules were
built and for the same reason.

WHAT MAKES THIS POSSIBLE AT ALL -- the bit that had to be checked first. A
flashed RNode only brings its radio up if `device_init()` succeeds, and that
returns `device_init_done && fw_signature_validated`. Only the FIRMWARE HASH
feeds `fw_signature_validated`: `device_validate_partitions()` compares the
running partition's SHA-256 against a target stored in EEPROM. The public-key
*device signature* is loaded and checked separately and does NOT gate it.

That means **no secret key is needed to flash and commission a board.** The
hash is not even computed here: an ESP application image already carries its
own SHA-256 as its last 32 bytes, and `esp_image_sha256()` just reads and
checks it. It reaches the device as one plain KISS frame, command 0x58. Had the
signing key been required, this feature would have meant shipping the key that
makes a device authentic inside an APK, and the answer would have been no.

THE STUB, AND WHY IT IS HERE NOW. The first version spoke to the ROM loader
only, on the argument that esptool's stub is a per-chip blob that has to be
kept in step with the silicon, and that the baud rate it buys is decorative on
the USB-Serial-JTAG part. That held until two full writes on this board died
about 5-6 seconds in, on the laptop at the first 1 KiB block and on the phone
at 193/1201 blocks; the ROM's USB path does not survive a sustained write
here. esptool's stub runs in RAM and wrote the same image in 10.9 seconds. The
ESP32-S3 stub is embedded in `esp_stub.py`, uploaded after the ROM has synced
and before the flash write. `--no-stub` keeps the old path for other chips and
for comparisons; the phone always uses the stub.

Usage on the laptop:

    esp_flash.py --selftest
    esp_flash.py --port /dev/ttyACM0 info
    esp_flash.py --port /dev/ttyACM0 write 0x10000=.../rnode_firmware_x.bin
    esp_flash.py --port /dev/ttyACM0 hash .../rnode_firmware_x.bin

Protocol constants were read out of the esptool in this machine's PlatformIO
packages rather than recalled, because a wrong status-byte offset fails as a
corrupt flash rather than as an error.
"""
import hashlib
import os
import struct
import sys
import time
import zlib

import esp_stub

# -- SLIP framing -----------------------------------------------------------

SLIP_END, SLIP_ESC, SLIP_ESC_END, SLIP_ESC_ESC = 0xC0, 0xDB, 0xDC, 0xDD


def slip_encode(payload):
    out = bytearray([SLIP_END])
    for b in payload:
        if b == SLIP_END:
            out += bytes([SLIP_ESC, SLIP_ESC_END])
        elif b == SLIP_ESC:
            out += bytes([SLIP_ESC, SLIP_ESC_ESC])
        else:
            out.append(b)
    out.append(SLIP_END)
    return bytes(out)


class SlipReader(object):
    """Frames out of a byte stream, tolerating the junk a booting chip prints.

    The ROM loader emits a plain-text banner at reset and the app firmware may
    still be logging when the sequence starts, so anything outside a frame is
    discarded rather than treated as an error.
    """

    def __init__(self):
        self.buf = bytearray()
        self.in_frame = False
        self.esc = False

    def feed(self, data):
        frames = []
        for b in data:
            if not self.in_frame:
                if b == SLIP_END:
                    self.in_frame = True
                    self.buf = bytearray()
                    self.esc = False
                continue
            if b == SLIP_END:
                if self.buf:
                    frames.append(bytes(self.buf))
                    self.buf = bytearray()
                    self.esc = False
                else:
                    # Back-to-back delimiters: still inside, new frame.
                    pass
                continue
            if self.esc:
                self.buf.append(SLIP_END if b == SLIP_ESC_END else
                                SLIP_ESC if b == SLIP_ESC_ESC else b)
                self.esc = False
            elif b == SLIP_ESC:
                self.esc = True
            else:
                self.buf.append(b)
        return frames


# -- the ESP application image's own hash -----------------------------------

ESP_IMAGE_MAGIC = 0xE9
ESP_IMAGE_HEADER_SIZE = 24
ESP_HASH_APPENDED_OFFSET = 23
SHA256_SIZE = 32


def esp_image_sha256(image):
    """The digest esp_partition_get_sha256() will produce for this image.

    Mirrors microReticulum_Firmware/firmware_image.py deliberately: if the two
    ever disagree, a board flashed from the phone would fail its own integrity
    check and sit with the radio off while every other diagnostic read healthy
    -- which cost an evening on 2026-11-22 when the hash step was skipped.
    """
    if len(image) < ESP_IMAGE_HEADER_SIZE:
        raise ValueError("ESP application image is shorter than its header")
    if image[0] != ESP_IMAGE_MAGIC:
        raise ValueError("not an ESP application image (bad magic)")
    if image[ESP_HASH_APPENDED_OFFSET] != 1:
        return hashlib.sha256(image).digest()
    if len(image) < ESP_IMAGE_HEADER_SIZE + SHA256_SIZE:
        raise ValueError("image is missing its appended SHA-256")
    content, appended = image[:-SHA256_SIZE], image[-SHA256_SIZE:]
    if hashlib.sha256(content).digest() != appended:
        raise ValueError("image's appended SHA-256 does not match its contents")
    return appended


# esp_image_header_t.chip_id, offset 12..13, values ESP_CHIP_ID_* from
# esp_app_format.h. The offset was read off the real 2026-11-22 build rather
# than recalled: that image reports 0x0009, the S3, which is what PlatformIO
# built it for. Note the BOOTLOADER carries the same chip id, so this does not
# replace fw_update.is_app_image() -- it answers a different question.
ESP_IMAGE_CHIP_ID_OFFSET = 12
IMAGE_CHIP_ID = {
    0x0000: "ESP32",
    0x0002: "ESP32-S2",
    0x0005: "ESP32-C3",
    0x0009: "ESP32-S3",
    0x000C: "ESP32-C2",
    0x000D: "ESP32-C6",
    0x0010: "ESP32-H2",
}


def image_chip(image):
    """The chip an application image was built for: (name or None, raw id).

    None means the header's chip id is not one this table knows, which is a
    refusal rather than a shrug -- see the use in commission().
    """
    if len(image) < ESP_IMAGE_HEADER_SIZE:
        raise ValueError("ESP application image is shorter than its header")
    cid = struct.unpack("<H", image[ESP_IMAGE_CHIP_ID_OFFSET:
                                    ESP_IMAGE_CHIP_ID_OFFSET + 2])[0]
    return IMAGE_CHIP_ID.get(cid), cid


KISS_FEND, KISS_FESC, KISS_TFEND, KISS_TFESC = 0xC0, 0xDB, 0xDC, 0xDD
CMD_FIRMWARE_HASH = 0x58


def firmware_hash_kiss_frame(h):
    """The one frame that makes a freshly flashed board trust its own image."""
    if len(h) != SHA256_SIZE:
        raise ValueError("firmware hash must be exactly 32 bytes")
    body = bytearray()
    for b in h:
        if b == KISS_FEND:
            body += bytes([KISS_FESC, KISS_TFEND])
        elif b == KISS_FESC:
            body += bytes([KISS_FESC, KISS_TFESC])
        else:
            body.append(b)
    return bytes([KISS_FEND, CMD_FIRMWARE_HASH]) + bytes(body) + bytes([KISS_FEND])


# -- the loader ------------------------------------------------------------

ESP_SYNC = 0x08
ESP_SPI_SET_PARAMS = 0x0B
ESP_SPI_ATTACH = 0x0D
ESP_FLASH_BEGIN = 0x02
ESP_FLASH_DATA = 0x03
ESP_FLASH_END = 0x04
ESP_FLASH_DEFL_BEGIN = 0x10
ESP_FLASH_DEFL_DATA = 0x11
ESP_FLASH_DEFL_END = 0x12
ESP_SPI_FLASH_MD5 = 0x13
ESP_READ_REG = 0x0A
ESP_MEM_BEGIN = 0x05
ESP_MEM_END = 0x06
ESP_MEM_DATA = 0x07

ESP_CHECKSUM_MAGIC = 0xEF
FLASH_WRITE_SIZE = 0x400          # ROM loader and stub block size
ESP_RAM_BLOCK = 0x1800            # RAM block the ROM accepts for stub upload
# The firmware-hash frame has to arrive after the board is processing serial,
# and there is no handshake to wait on, so it is sent repeatedly across the
# boot window. Idempotent by design -- see the note in commission().
HASH_SEND_ATTEMPTS = 5
HASH_SEND_INTERVAL_S = 8.0
CHIP_DETECT_MAGIC_REG = 0x40001000

# Only the chips this project actually uses. An unknown magic is reported as
# unknown rather than assumed compatible: flashing an S3 image onto another
# part would brick it in a way a field operator cannot recover.
CHIP_MAGIC = {
    0x9: "ESP32-S3",
    0x000007c6: "ESP32-S2",
    0x00f01d83: "ESP32",
    0x6921506f: "ESP32-C3",
    0x1b31506f: "ESP32-C3",
}


class EspError(Exception):
    pass


def _checksum(data, state=ESP_CHECKSUM_MAGIC):
    for b in data:
        state ^= b
    return state


class EspFlasher(object):
    """The ROM bootloader protocol over an injected transport.

    `port` must provide: read(n) -> bytes, write(bytes), set_dtr(bool),
    set_rts(bool). Nothing else -- in particular no baud control, since in
    download mode on this part the baud rate is decorative.
    """

    # A DATA command is acknowledged before the stub writes it. A lost ACK
    # cannot be retried block-by-block: handle_flash_data() in the stub writes
    # at a stateful fs.next_write pointer and ignores seq, so re-sending a
    # block would write it again at the next address and shift everything
    # after it. commission() restarts the whole write instead.
    #
    # 30 s, not 10: on the phone the stub's 64 KiB block erase at every
    # 64-block boundary can leave the next ACK later than 10 s, and the phone
    # restarted the whole write at exactly 321/1201 twice (2026-11-29).
    flash_block_timeout = 30.0

    def __init__(self, port, log=None):
        self.port = port
        self.reader = SlipReader()
        self.is_stub = False
        self.log = log or (lambda m: sys.stderr.write(m + "\n"))

    # -- framing ----------------------------------------------------------

    def _command(self, op, data=b"", chk=0, timeout=3.0, resp_data_len=0,
                 wait=True):
        self.port.write(slip_encode(struct.pack("<BBHI", 0x00, op, len(data), chk)
                                    + data))
        if not wait:
            return 0, b""
        deadline = time.time() + timeout
        while time.time() < deadline:
            chunk = self.port.read(4096)
            if not chunk:
                continue
            for frame in self.reader.feed(chunk):
                if len(frame) < 8:
                    continue
                resp, op_ret, _len_ret, val = struct.unpack("<BBHI", frame[:8])
                if resp != 1 or op_ret != op:
                    continue
                body = frame[8:]
                # Status is the two bytes AFTER any expected response data.
                # Getting this offset wrong reads a success as a failure, or
                # worse, a failure as a success.
                if len(body) < resp_data_len + 2:
                    raise EspError("op 0x%02x: short response (%d bytes)"
                                   % (op, len(body)))
                status = body[resp_data_len:resp_data_len + 2]
                if status[0] != 0:
                    raise EspError("op 0x%02x failed, status %02x reason %02x"
                                   % (op, status[0], status[1]))
                return val, (body[:resp_data_len] if resp_data_len else body)
        raise EspError("op 0x%02x: no response in %.1fs" % (op, timeout))

    def _read_until(self, marker, timeout):
        """Read raw bytes until `marker` arrives, or time out.

        The stub's startup announcement ("OHAI") is not SLIP-framed, so it
        must not go through SlipReader: doing so would discard it as noise.
        """
        deadline = time.time() + timeout
        seen = bytearray()
        while time.time() < deadline:
            chunk = self.port.read(256)
            if not chunk:
                continue
            seen += chunk
            if marker in seen:
                return True
        return False

    def run_stub(self, chip_name="ESP32-S3"):
        """Upload the in-RAM flasher stub and wait for it to answer.

        The ROM loader's USB-Serial-JTAG path on this board drops the device
        about 5-6 s into a write (measured on the laptop and the phone); the
        stub is what survives it. Upload is small -- two RAM blocks for the
        ESP32-S3 -- so it fits inside that window.
        """
        stub = esp_stub.for_chip(chip_name)
        if stub is None:
            raise EspError("no flasher stub is embedded for %s" % chip_name)
        self.log("uploading %s stub (%d + %d bytes)"
                 % (chip_name, len(stub.text), len(stub.data)))
        for field, start in ((stub.text, stub.text_start),
                             (stub.data, stub.data_start)):
            if not field:
                continue
            blocks = (len(field) + ESP_RAM_BLOCK - 1) // ESP_RAM_BLOCK
            self._command(ESP_MEM_BEGIN,
                          struct.pack("<IIII", len(field), blocks,
                                      ESP_RAM_BLOCK, start),
                          timeout=3.0)
            for seq in range(blocks):
                chunk = field[seq * ESP_RAM_BLOCK:(seq + 1) * ESP_RAM_BLOCK]
                self._command(ESP_MEM_DATA,
                              struct.pack("<IIII", len(chunk), seq, 0, 0) + chunk,
                              chk=_checksum(chunk), timeout=3.0)
        # The ROM does not reliably answer MEM_END: it is about to jump into
        # the stub, which may reset the USB side before the reply is flushed.
        # Send it and then look for the stub's raw announcement.
        self._command(ESP_MEM_END, struct.pack("<II", 0, stub.entry),
                      wait=False)
        if not self._read_until(b"OHAI", 4.0):
            raise EspError("stub did not start (no OHAI within 4 s)")
        # Bytes read for "OHAI" bypassed SlipReader on purpose. Drop any partial
        # frame state so the stub's first SLIP reply starts clean.
        self.reader = SlipReader()
        self.is_stub = True
        self.log("stub running")

    # -- bringing the chip into download mode -----------------------------
    def enter_download_mode(self):
        """The USB-Serial-JTAG reset sequence, straight from esptool.

        NOTE FOR THE ANDROID SIDE: on this part the chip RE-ENUMERATES here.
        The app firmware's own USB CDC goes away and the ROM's USB-Serial-JTAG
        device appears in its place with Espressif's own VID/PID, so the handle
        in hand becomes dead and the phone must ask for permission on the new
        device. That is the single biggest difference from flashing over a
        USB-serial bridge, and it is why this is a named step rather than
        something buried in sync().
        """
        p = self.port
        p.set_rts(False); p.set_dtr(False)
        time.sleep(0.1)
        p.set_dtr(True); p.set_rts(False)
        time.sleep(0.1)
        # Inverted order on purpose: it goes through (1,1) rather than (0,0),
        # because Windows only propagates DTR when RTS is set.
        p.set_rts(True); p.set_dtr(False); p.set_rts(True)
        time.sleep(0.1)
        p.set_dtr(False); p.set_rts(False)

    def sync(self, attempts=10):
        payload = b"\x07\x07\x12\x20" + 32 * b"\x55"
        last = None
        for _ in range(attempts):
            try:
                self._command(ESP_SYNC, payload, timeout=0.6)
                # The ROM answers a sync burst several times; drain it so the
                # next command does not read a stale sync reply.
                for _ in range(7):
                    try:
                        self._command(ESP_SYNC, payload, timeout=0.2)
                    except EspError:
                        break
                return True
            except EspError as e:
                last = e
                time.sleep(0.15)
        raise EspError("chip did not answer sync (%s). Is it in download "
                       "mode?" % last)

    def chip_name(self):
        val, _ = self._command(ESP_READ_REG,
                               struct.pack("<I", CHIP_DETECT_MAGIC_REG))
        return CHIP_MAGIC.get(val, "unknown (magic 0x%08x)" % val), val

    def attach_flash(self):
        self._command(ESP_SPI_ATTACH, struct.pack("<II", 0, 0), timeout=10.0)

    def set_flash_params(self, flash_size=16 * 1024 * 1024):
        # fl_id, total_size, block, sector, page, status_mask
        self._command(ESP_SPI_SET_PARAMS,
                      struct.pack("<IIIIII", 0, flash_size, 64 * 1024,
                                  4096, 256, 0xFFFF), timeout=10.0)

    # -- writing ----------------------------------------------------------

    def write_image(self, offset, image, progress=None):
        """Write one image at one offset.

        Two back ends, because the commands differ:
          * ROM loader -- compressed DEFL, erases the whole region on BEGIN,
            wants the rounded erase size and the S3's encrypted-flash word.
            No END is sent; that would leave the bootloader.
          * stub -- UNCOMPRESSED FLASH_BEGIN/FLASH_DATA/FLASH_END of the raw
            image. The compressed DEFL path is deliberately not used with the
            stub: on 2026-11-28 the stub started and then never answered the
            first DEFL_DATA block (op 0x11), while esptool's uncompressed stub
            write is the one proven on this board.
        """
        if self.is_stub:
            # Compressed DEFL, matching esptool's default and the only stub
            # write path proven on this board. The raw FLASH_DATA form hangs
            # on the laptop as well as the phone (2026-11-29), so it is not a
            # fallback; the phone's block-1 stall is a separate transport/zlib
            # problem, tested with a single attempt.
            comp = zlib.compress(image, 9)
            blocks = (len(comp) + FLASH_WRITE_SIZE - 1) // FLASH_WRITE_SIZE
            self.log("writing 0x%x bytes at 0x%x via the stub (compressed, "
                     "%d blocks)" % (len(image), offset, blocks))
            self._command(ESP_FLASH_DEFL_BEGIN,
                          struct.pack("<IIII", len(image), blocks,
                                      FLASH_WRITE_SIZE, offset),
                          timeout=10.0)
            for seq in range(blocks):
                block = comp[seq * FLASH_WRITE_SIZE:(seq + 1) * FLASH_WRITE_SIZE]
                self._command(ESP_FLASH_DEFL_DATA,
                              struct.pack("<IIII", len(block), seq, 0, 0) + block,
                              chk=_checksum(block),
                              timeout=self.flash_block_timeout)
                time.sleep(0.005)
                if progress and (seq % 64 == 0 or seq == blocks - 1):
                    progress(seq + 1, blocks)
            try:
                self._command(ESP_FLASH_DEFL_END, struct.pack("<I", 1),
                              timeout=5.0)
            except EspError as e:
                self.log("warning: no reply to the stub's finish (%s)" % e)
            return len(comp)

        comp = zlib.compress(image, 9)
        blocks = (len(comp) + FLASH_WRITE_SIZE - 1) // FLASH_WRITE_SIZE
        erase_blocks = (len(image) + FLASH_WRITE_SIZE - 1) // FLASH_WRITE_SIZE
        params = struct.pack("<IIII", erase_blocks * FLASH_WRITE_SIZE, blocks,
                             FLASH_WRITE_SIZE, offset)
        # The S3 supports encrypted flash, so the ROM expects a fifth word
        # here. Omitting it is accepted and then writes to the wrong place.
        params += struct.pack("<I", 0)
        self.log("erasing 0x%x bytes at 0x%x (this pauses)"
                 % (erase_blocks * FLASH_WRITE_SIZE, offset))
        self._command(ESP_FLASH_DEFL_BEGIN, params, timeout=90.0)
        for seq in range(blocks):
            block = comp[seq * FLASH_WRITE_SIZE:(seq + 1) * FLASH_WRITE_SIZE]
            self._command(ESP_FLASH_DEFL_DATA,
                          struct.pack("<IIII", len(block), seq, 0, 0) + block,
                          chk=_checksum(block), timeout=self.flash_block_timeout)
            time.sleep(0.002)
            if progress and (seq % 64 == 0 or seq == blocks - 1):
                progress(seq + 1, blocks)
        return len(comp)

    def flash_md5(self, offset, size):
        if self.is_stub:
            # The stub returns the 16 raw digest bytes; the ROM returns 32
            # ASCII hex characters. Reading the wrong length puts the status
            # bytes in the wrong place and turns success into a refusal.
            _val, data = self._command(ESP_SPI_FLASH_MD5,
                                       struct.pack("<IIII", offset, size, 0, 0),
                                       resp_data_len=16, timeout=120.0)
            return data.hex()
        _val, data = self._command(ESP_SPI_FLASH_MD5,
                                   struct.pack("<IIII", offset, size, 0, 0),
                                   resp_data_len=32, timeout=120.0)
        return data.decode("ascii", "replace")

    def verify(self, offset, image):
        want = hashlib.md5(image).hexdigest()
        got = self.flash_md5(offset, len(image))
        return got == want, got, want

    def hard_reset(self):
        """Out of the bootloader and into the freshly written firmware.

        DTR FIRST, and that is the whole point. DTR drives GPIO0 and RTS
        drives EN: pulsing EN while DTR is still asserted resets the chip
        straight back into the ROM bootloader, because GPIO0 is still being
        held low when it samples it. The board then sits in download mode
        looking, over the same /dev/ttyACM0, exactly like a board whose
        firmware will not start -- and it answers the ROM's SLIP protocol,
        which shares 0xC0 framing with KISS, so rnodeconf misreads a chip-magic
        reply as a radio reporting 319.029257 MHz. That cost an hour on
        2026-11-23 before the reply was decoded by hand.
        """
        self.port.set_dtr(False)     # GPIO0 HIGH: do NOT re-enter the ROM
        time.sleep(0.05)
        self.port.set_rts(True)      # EN LOW: hold the chip in reset
        time.sleep(0.2)
        self.port.set_rts(False)     # EN HIGH: boot what we just wrote
        time.sleep(0.3)


# -- self-test, no device ---------------------------------------------------


def selftest():
    bad = 0
    cases = [b"", b"\x00", bytes(range(256)),
             bytes([SLIP_END]), bytes([SLIP_ESC]),
             bytes([SLIP_END, SLIP_ESC, SLIP_ESC_END, SLIP_ESC_ESC]),
             b"\xc0\xdb\xc0\xdb\xdc\xdd" * 10]
    for c in cases:
        if not c:
            continue                      # an empty frame is not representable
        got = SlipReader().feed(slip_encode(c))
        if got != [c]:
            print("FAIL slip %r -> %r" % (c, got)); bad += 1
    # Leading junk (a ROM banner) must not break the first real frame.
    framed = b"ESP-ROM:esp32s3-20210327\r\n" + slip_encode(b"\x01\x08\x04\x00")
    if SlipReader().feed(framed) != [b"\x01\x08\x04\x00"]:
        print("FAIL slip did not skip the boot banner"); bad += 1
    # Checksum, which only FLASH_DEFL_DATA depends on.
    if _checksum(b"") != ESP_CHECKSUM_MAGIC:
        print("FAIL checksum seed"); bad += 1
    if _checksum(b"\x01\x02") != (ESP_CHECKSUM_MAGIC ^ 1 ^ 2):
        print("FAIL checksum"); bad += 1
    # The firmware-hash frame must be escaped and must refuse a wrong length.
    h = bytes([KISS_FEND, KISS_FESC]) + bytes(range(30))
    f = firmware_hash_kiss_frame(h)
    if f[0] != KISS_FEND or f[1] != CMD_FIRMWARE_HASH or f[-1] != KISS_FEND:
        print("FAIL hash frame shape"); bad += 1
    if bytes([KISS_FESC, KISS_TFEND]) not in f:
        print("FAIL hash frame did not escape FEND"); bad += 1
    try:
        firmware_hash_kiss_frame(b"short")
        print("FAIL accepted a short hash"); bad += 1
    except ValueError:
        pass
    # esp_image_sha256 must refuse anything that is not an app image, because
    # writing a non-image would brick the board.
    for junk, why in ((b"", "empty"), (b"\x00" * 64, "bad magic")):
        try:
            esp_image_sha256(junk)
            print("FAIL accepted %s" % why); bad += 1
        except ValueError:
            pass
    print("slip/checksum/hash self-test: %d failures" % bad)
    return 1 if bad else 0


# -- laptop transport + CLI -------------------------------------------------


class PosixSerialPort(object):
    """A serial port using nothing but the standard library.

    WHY BOTHER, when pyserial exists: this tool has to run wherever a tracker
    needs flashing, and on this machine the system interpreter has GTK bindings
    but no pyserial while a venv had pyserial but no GTK. Rather than make the
    operator build an environment before they can flash a board, the dependency
    is removed. pyserial is still preferred when present -- see open_port() --
    because that is the path proven on hardware.

    DTR and RTS go through TIOCMBIS/TIOCMBIC, which is the same ioctl pyserial
    uses. They are not optional decoration: they are how the ESP32 is put into
    download mode and taken out of it.
    """

    def __init__(self, path, baud=115200):
        import os
        import termios
        import tty
        self._os = os
        self._termios = termios
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            tty.setraw(self.fd)
            attrs = termios.tcgetattr(self.fd)
            # [iflag, oflag, cflag, lflag, ispeed, ospeed, cc]
            speed = getattr(termios, "B%d" % baud, None)
            if speed is None:
                raise EspError("unsupported baud rate %r" % (baud,))
            attrs[0] = 0                      # no input translation at all
            attrs[1] = 0                      # no output post-processing
            attrs[2] = (attrs[2] | termios.CS8 | termios.CREAD |
                        termios.CLOCAL)
            attrs[2] &= ~(termios.PARENB | termios.CSTOPB | termios.CRTSCTS)
            attrs[3] = 0                      # non-canonical, no echo
            attrs[4] = attrs[5] = speed
            cc = list(attrs[6])
            cc[termios.VMIN] = 0
            cc[termios.VTIME] = 1             # 0.1 s read timeout
            attrs[6] = cc
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
            # Blocking reads from here on, so VMIN/VTIME actually govern the
            # timeout instead of every read returning immediately.
            import fcntl
            flags = fcntl.fcntl(self.fd, fcntl.F_GETFL)
            fcntl.fcntl(self.fd, fcntl.F_SETFL, flags & ~os.O_NONBLOCK)
        except Exception:
            os.close(self.fd)
            raise

    def read(self, n):
        try:
            return self._os.read(self.fd, n)
        except (BlockingIOError, InterruptedError):
            return b""
        except OSError:
            return b""

    def write(self, b):
        data = bytes(b)
        while data:
            try:
                n = self._os.write(self.fd, data)
            except (BlockingIOError, InterruptedError):
                continue
            data = data[n:]
        self._termios.tcdrain(self.fd)

    def _modem(self, set_bits, bit):
        import fcntl
        import struct
        req = self._termios.TIOCMBIS if set_bits else self._termios.TIOCMBIC
        fcntl.ioctl(self.fd, req, struct.pack("I", bit))

    def set_dtr(self, v):
        self._modem(v, self._termios.TIOCM_DTR)

    def set_rts(self, v):
        self._modem(v, self._termios.TIOCM_RTS)

    def close(self):
        try:
            self._os.close(self.fd)
        except Exception:
            pass


def open_port(path, baud=115200):
    """pyserial where it is installed, the stdlib port on POSIX without it.

    pyserial first because that is the combination proven on hardware, and it
    is the ONLY transport on Windows: PosixSerialPort is termios/TIOCMBIS and
    cannot exist there. A Windows operator without pyserial gets an
    instruction rather than an ImportError from deep inside termios.
    """
    try:
        import serial       # noqa: F401
    except ImportError:
        if os.name != "posix":
            raise EspError(
                "pyserial is required on Windows: pip install pyserial "
                "(the built-in zero-dependency transport is POSIX-only)")
        return PosixSerialPort(path, baud)
    return PySerialPort(path, baud)


def candidate_ports():
    """Ports a board is plausibly on, Espressif/native-USB first.

    pyserial's list_ports is the only cross-platform enumeration. Without it,
    POSIX falls back to the ttyACM/ttyUSB glob; Windows has no fallback and
    returns an empty list, which the web page turns into an install hint.
    Legacy ttyS*/COM1 motherboard ports are filtered out: presenting them as
    choices invites flashing the wrong thing.
    """
    try:
        from serial.tools import list_ports
    except ImportError:
        list_ports = None

    if list_ports is not None:
        out = []
        for p in list_ports.comports():
            dev = p.device or ""
            if os.name == "posix":
                if not (dev.startswith("/dev/ttyACM") or
                        dev.startswith("/dev/ttyUSB")):
                    continue
            elif not dev.upper().startswith("COM"):
                continue
            rank = 0 if (p.vid == 0x303A and p.pid == 0x1001) else (
                1 if p.vid else 2)
            out.append((rank, dev))
        out.sort()
        return [dev for _rank, dev in out]

    if os.name == "posix":
        import glob
        paths = []
        for pat in ("/dev/ttyACM*", "/dev/ttyUSB*"):
            paths.extend(glob.glob(pat))
        paths.sort(key=lambda p: (-os.path.getmtime(p), p))
        return paths
    return []


class PySerialPort(object):
    """The laptop's transport when pyserial is installed."""

    def __init__(self, path, baud=115200):
        import serial
        self.ser = serial.Serial()
        self.ser.port = path
        self.ser.baudrate = baud
        self.ser.timeout = 0.15
        self.ser.dsrdtr = False
        self.ser.rtscts = False
        self.ser.open()

    def read(self, n):
        return self.ser.read(n)

    def write(self, b):
        self.ser.write(b); self.ser.flush()

    def set_dtr(self, v):
        self.ser.dtr = v

    def set_rts(self, v):
        self.ser.rts = v

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass


def commission(a, log=None, progress=None, port_factory=None):
    """Write flash, then hand the board its own firmware hash.

    These two belong together: a board flashed WITHOUT the hash step boots,
    answers on every interface, reports "Device mode: TNC" from EEPROM -- and
    never transmits, because device_init() failed and the radio was never
    started. That failure cost an evening on 2026-11-22, and the only reason it
    was two commands then is that the hash step lived in rnodeconf. It does not
    have to, and on the phone it cannot.
    """
    emit = log or (lambda m: sys.stderr.write(m + "\n"))
    # How a port is obtained. Called MORE THAN ONCE on purpose: the board
    # re-enumerates on the way into the ROM bootloader and again on the way
    # out, so every stage has to acquire the device afresh. On a laptop that
    # is just reopening /dev/ttyACM0; on a phone it is re-requesting
    # permission for a device that has changed its VID/PID, which is why this
    # is a factory and not a port.
    new_port = port_factory or (lambda: open_port(a.port))

    specs = []
    for spec in a.spec:
        off_s, path = spec.split("=", 1)
        specs.append((int(off_s, 0), path, open(path, "rb").read()))
    app_off = int(a.app_offset, 0)
    app = [img for off, _p, img in specs if off == app_off]
    if not app:
        emit("error: nothing written at the app offset %s, so there is no "
             "image to take a hash from" % a.app_offset)
        return 2
    # Fail BEFORE touching flash if the image is not a valid app image.
    h = esp_image_sha256(app[0])

    port = new_port()
    fl = EspFlasher(port, log=emit)
    try:
        fl.log("entering download mode (the USB device re-enumerates here)")
        fl.enter_download_mode()
        port.close(); time.sleep(2.0)
        port = new_port(); fl.port = port; fl.reader = SlipReader()
        fl.sync()
        # A board that is still boot-looping can answer SYNC and then miss the
        # first READ_REG. That is not a board that cannot be flashed; re-sync
        # and ask again. Two of the three phone attempts on 2026-11-28 died at
        # this exact point before the third reached the stub.
        name = magic = None
        for attempt in range(3):
            try:
                name, magic = fl.chip_name()
                break
            except EspError:
                if attempt == 2:
                    raise
                emit("chip did not answer; re-syncing (%d/3)" % (attempt + 1))
                fl.sync()
        if name.startswith("unknown"):
            emit("error: unrecognised chip (magic 0x%08x); refusing to "
                 "write" % magic)
            return 2
        # An unknown chip was refused above, but a KNOWN WRONG one was not:
        # CHIP_MAGIC holds five parts, so until this check an S3 image would be
        # written onto a C3, an S2 or an ESP32 without complaint. Heltec sells
        # boards on several of them. The image says which part it is for, so
        # compare rather than assume -- the comment on CHIP_MAGIC has always
        # claimed this was covered, and it was only half covered.
        want, want_id = image_chip(app[0])
        if want is None:
            emit("error: the image is built for chip id 0x%04x, which this "
                 "tool does not know; refusing to write" % want_id)
            return 2
        if want != name:
            emit("error: the image is built for %s but this board is %s; "
                 "refusing to write" % (want, name))
            return 2
        fl.log("synced; chip %s, and the image is built for it" % name)
        # The stub initializes the flash itself. Do NOT run the ROM's
        # SPI_ATTACH/SPI_SET_PARAMS first: esptool does not, and on this board
        # those commands leave the controller in a state where the stub's
        # first write hangs forever (reproduced on the laptop 2026-11-28).
        # The ROM path still needs them.
        if getattr(a, "stub", True) and name == "ESP32-S3":
            try:
                fl.run_stub(name)
            except EspError as e:
                fl.log("error: stub upload failed: %s" % e)
                return 2
        else:
            if not getattr(a, "stub", True):
                fl.log("stub disabled; using the ROM loader")
            else:
                fl.log("no stub for %s; using the ROM loader" % name)
            fl.attach_flash()
            fl.set_flash_params()
        for off, path, img in specs:
            fl.log("writing %s (%d bytes) at 0x%x" % (path, len(img), off))
            for attempt in range(3):
                try:
                    fl.write_image(off, img, progress=progress)
                    ok, got, want = fl.verify(off, img)
                except EspError as e:
                    fl.log("write interrupted (%s); restarting the whole write "
                           "(%d/3)" % (e, attempt + 1))
                    continue
                fl.log("  md5 %s" % ("MATCH" if ok else
                                     "MISMATCH device=%s image=%s" % (got, want)))
                if ok:
                    break
                # A block ACK lost mid-write leaves the stub's stateful
                # write pointer past that block. Rewriting the same block
                # would shift everything after it; only a fresh BEGIN, which
                # resets next_write, is safe.
                fl.log("md5 mismatch; restarting the whole write (%d/3)"
                       % (attempt + 1))
            else:
                emit("error: the image did not verify after 3 whole writes")
                return 2
        fl.log("resetting into the new firmware")
        fl.hard_reset()
    except EspError as e:
        emit("error: %s" % e)
        return 2
    finally:
        port.close()

    # The board is now running the new image but does not yet trust it.
    #
    # SEND THIS MORE THAN ONCE. The handler acts byte-by-byte in the serial
    # callback, so the frame is simply lost if it lands before the firmware is
    # processing serial -- and the board needs several seconds to boot plus
    # however long its USB CDC takes to come back. A single optimistic send
    # six seconds after the reset silently did nothing, and the board came up
    # with op_mode 17 and its radio off, which is the exact failure this step
    # exists to prevent.
    #
    # Re-sending is safe and idempotent: device_save_firmware_hash() only
    # hard-resets when the running image is NOT yet validated, so a hash that
    # has already taken is written again and ignored.
    frame = firmware_hash_kiss_frame(h)
    emit("sending firmware hash %s" % h.hex())
    sent = 0
    for attempt in range(HASH_SEND_ATTEMPTS):
        time.sleep(HASH_SEND_INTERVAL_S)
        try:
            p2 = new_port()
        except Exception as e:                  # CDC not back yet
            emit("  attempt %d: port not ready (%s)" % (attempt + 1, e))
            continue
        try:
            p2.write(frame)
            sent += 1
            emit("  attempt %d: sent" % (attempt + 1))
        finally:
            time.sleep(0.5)
            p2.close()
    if not sent:
        emit("error: never managed to send the firmware hash. The board is "
             "flashed but will boot with its radio OFF.")
        return 2
    emit("commissioned. VERIFY IT: the provisioning subsystem only starts "
         "when the integrity check passed, so `provision.py info` answering is "
         "the proof that the hash took. Set the radio and the network key "
         "next.")
    return 0


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--port", default="/dev/ttyACM0")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--no-enter", action="store_true",
                   help="assume the chip is already in download mode")
    p.add_argument("--no-stub", action="store_true",
                   help="use the ROM loader only, for a board the stub does "
                        "not support or a comparison run")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("info")
    s = sub.add_parser("write")
    s.add_argument("spec", nargs="+", help="OFFSET=path, e.g. 0x10000=app.bin")
    s.add_argument("--no-verify", action="store_true")
    s.add_argument("--no-reset", action="store_true")
    s = sub.add_parser("hash")
    s.add_argument("image")
    s = sub.add_parser("commission")
    s.add_argument("spec", nargs="+", help="OFFSET=path; the LAST one is the app")
    s.add_argument("--app-offset", default="0x10000")
    a = p.parse_args(argv)
    a.stub = not a.no_stub

    if a.selftest:
        return selftest()
    if a.cmd == "hash":
        img = open(a.image, "rb").read()
        h = esp_image_sha256(img)
        print("firmware hash : %s" % h.hex())
        print("kiss frame    : %s" % firmware_hash_kiss_frame(h).hex())
        return 0
    if not a.cmd:
        p.print_help(); return 1

    if a.cmd == "commission":
        return commission(a)

    port = PySerialPort(a.port)
    fl = EspFlasher(port)
    try:
        if not a.no_enter:
            fl.log("entering download mode (the USB device re-enumerates here)")
            fl.enter_download_mode()
            port.close()
            time.sleep(2.0)
            port = PySerialPort(a.port)
            fl.port = port
            fl.reader = SlipReader()
        fl.sync()
        name, magic = fl.chip_name()
        fl.log("synced; chip %s (magic 0x%08x)" % (name, magic))
        if a.cmd == "info":
            fl.attach_flash()
            fl.log("flash attached; md5 of the first 64 KiB: %s"
                   % fl.flash_md5(0, 65536))
            return 0
        if a.stub and name == "ESP32-S3":
            fl.run_stub(name)
        else:
            if not a.stub:
                fl.log("stub disabled; using the ROM loader")
            fl.attach_flash()
            fl.set_flash_params()
        rc = 0
        for spec in a.spec:
            off_s, path = spec.split("=", 1)
            off = int(off_s, 0)
            img = open(path, "rb").read()
            fl.log("writing %s (%d bytes) at 0x%x" % (path, len(img), off))
            comp = fl.write_image(
                off, img,
                progress=lambda i, n: fl.log("  block %d/%d" % (i, n)))
            fl.log("  sent %d compressed bytes" % comp)
            if not a.no_verify:
                ok, got, want = fl.verify(off, img)
                fl.log("  md5 %s (device %s, image %s)"
                       % ("MATCH" if ok else "MISMATCH", got, want))
                if not ok:
                    rc = 2
        if not a.no_reset:
            fl.log("resetting into the new firmware")
            fl.hard_reset()
        return rc
    except EspError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    finally:
        port.close()


if __name__ == "__main__":
    sys.exit(main())
