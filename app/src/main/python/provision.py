#!/usr/bin/env python3
"""Provision a standalone mesh-relay node over KISS -- no browser, no rebuild.

WHY THIS EXISTS. Until now the only ways to put a network key on a board were
the web console or a recompile with -DMESHRELAY_PASSPHRASE. The recompile route
cost most of an evening on 2026-11-22: a failed firmware-hash check made the
firmware clear its cached files, which wiped the provisioning store, and the
rebuilt image silently fell back to its compile-time default passphrase. Every
node then looked healthy and nothing decrypted. A node you can re-key in one
command, and VERIFY by fingerprint, removes that whole failure class.

    provision.py --port /dev/ttyACM0 info
    provision.py --port /dev/ttyACM0 get                     # all readable state
    provision.py --port /dev/ttyACM0 get --ns 110
    provision.py --port /dev/ttyACM0 mesh --passphrase '...' --node-name RTAK-RELAY-V4
    provision.py --port /dev/ttyACM0 fingerprint
    provision.py --port /dev/ttyACM0 set 'Mesh Relay/Callsign=RTAK-TRACKER' --commit
    provision.py --selftest                                  # codec only, no device

THE FINGERPRINT IS THE POINT. The passphrase field is FF_SECRET, so it can be
written but never read back -- which is correct, and also means "did it take?"
cannot be answered by reading it. The node instead exposes a 4-hex-character
fingerprint of the derived key, and this tool derives the same fingerprint
locally from the passphrase you typed and compares the two. Matching
fingerprints mean the node holds the key you think it does. That check is the
difference between provisioning and hoping, because a wrong key and a dead
radio look identical: nothing arrives either way.

FIELDS ARE ADDRESSED BY NAME, not by id. Ids are a wire detail that must never
change, but a tool that hardcodes them writes to the wrong field in silence if
the firmware is ever reorganised. Names are read live from GET_SCHEMA, so a
rename produces an error naming the field it could not find.

FF_SECRET PROTECTS THE COMMITTED VALUE, NOT THE COMPILE-TIME DEFAULT. Measured
2026-11-22: after provisioning a passphrase, GET_STATE and GET_SCHEMA both
withhold it -- but GET_SCHEMA still carries each field's DEFAULT, and for the
passphrase field that is whatever -DMESHRELAY_PASSPHRASE was built in. So a
real passphrase baked into a firmware image is readable off the node by anyone
with the USB port, FF_SECRET or not. The fix is architectural and this tool is
what makes it possible: leave the compile-time default as an obvious
placeholder and provision the real key. A node whose store is wiped then falls
back to a placeholder and visibly drops off the network, instead of silently
rejoining it with a key someone can read.

`--verbose` prints raw request and response payloads, which includes anything
this tool sends -- the passphrase among them. The ordinary output redacts
secret fields; -v does not, by design, because a wire dump that hides bytes is
useless for debugging the wire.

Wire protocol: MsgPack envelopes [op, seq, payload] inside KISS frames with
command byte 0x86 (request) / 0x87 (response). Documented in microReticulum's
docs/provisioning_client_guide.md. The MsgPack subset the protocol uses is
small enough to implement here rather than add a dependency -- `provision.py
--selftest` round-trips it.
"""
import argparse
import os
import struct
import sys
import time

# -- MsgPack, the subset this protocol uses ---------------------------------
#
# Deliberately not a general implementation: the guide pins the wire types to
# bool / int / float64 / str / bin / array / map / nil, and anything outside
# that is a protocol error worth raising on rather than guessing at.


def mp_pack(obj):
    if obj is None:
        return b"\xc0"
    if obj is True:
        return b"\xc3"
    if obj is False:
        return b"\xc2"
    if isinstance(obj, int):
        if 0 <= obj < 0x80:
            return struct.pack("B", obj)
        if -32 <= obj < 0:
            return struct.pack("b", obj)
        for lim, tag, fmt in ((0x100, 0xcc, "B"), (0x10000, 0xcd, ">H"),
                              (0x100000000, 0xce, ">I")):
            if 0 <= obj < lim:
                return struct.pack("B", tag) + struct.pack(fmt, obj)
        if 0 <= obj < 0x10000000000000000:
            return b"\xcf" + struct.pack(">Q", obj)
        for lim, tag, fmt in ((0x80, 0xd0, "b"), (0x8000, 0xd1, ">h"),
                              (0x80000000, 0xd2, ">i")):
            if -lim <= obj < lim:
                return struct.pack("B", tag) + struct.pack(fmt, obj)
        return b"\xd3" + struct.pack(">q", obj)
    if isinstance(obj, float):
        return b"\xcb" + struct.pack(">d", obj)
    if isinstance(obj, str):
        b = obj.encode("utf-8")
        if len(b) < 32:
            return struct.pack("B", 0xa0 | len(b)) + b
        if len(b) < 0x100:
            return b"\xd9" + struct.pack("B", len(b)) + b
        if len(b) < 0x10000:
            return b"\xda" + struct.pack(">H", len(b)) + b
        return b"\xdb" + struct.pack(">I", len(b)) + b
    if isinstance(obj, (bytes, bytearray)):
        b = bytes(obj)
        if len(b) < 0x100:
            return b"\xc4" + struct.pack("B", len(b)) + b
        if len(b) < 0x10000:
            return b"\xc5" + struct.pack(">H", len(b)) + b
        return b"\xc6" + struct.pack(">I", len(b)) + b
    if isinstance(obj, (list, tuple)):
        head = (struct.pack("B", 0x90 | len(obj)) if len(obj) < 16
                else b"\xdc" + struct.pack(">H", len(obj)) if len(obj) < 0x10000
                else b"\xdd" + struct.pack(">I", len(obj)))
        return head + b"".join(mp_pack(x) for x in obj)
    if isinstance(obj, dict):
        head = (struct.pack("B", 0x80 | len(obj)) if len(obj) < 16
                else b"\xde" + struct.pack(">H", len(obj)) if len(obj) < 0x10000
                else b"\xdf" + struct.pack(">I", len(obj)))
        return head + b"".join(mp_pack(k) + mp_pack(v) for k, v in obj.items())
    raise TypeError("cannot pack %r" % type(obj))


def _unpack(b, i):
    c = b[i]
    i += 1
    if c <= 0x7f:
        return c, i
    if c >= 0xe0:
        return c - 0x100, i
    if 0xa0 <= c <= 0xbf:
        n = c & 0x1f
        return b[i:i + n].decode("utf-8", "replace"), i + n
    if 0x90 <= c <= 0x9f:
        return _arr(b, i, c & 0x0f)
    if 0x80 <= c <= 0x8f:
        return _map(b, i, c & 0x0f)
    if c == 0xc0:
        return None, i
    if c == 0xc2:
        return False, i
    if c == 0xc3:
        return True, i
    if c in (0xc4, 0xc5, 0xc6):
        w = {0xc4: 1, 0xc5: 2, 0xc6: 4}[c]
        n = int.from_bytes(b[i:i + w], "big")
        i += w
        return b[i:i + n], i + n
    if c == 0xca:
        return struct.unpack(">f", b[i:i + 4])[0], i + 4
    if c == 0xcb:
        return struct.unpack(">d", b[i:i + 8])[0], i + 8
    if c in (0xcc, 0xcd, 0xce, 0xcf):
        w = {0xcc: 1, 0xcd: 2, 0xce: 4, 0xcf: 8}[c]
        return int.from_bytes(b[i:i + w], "big"), i + w
    if c in (0xd0, 0xd1, 0xd2, 0xd3):
        w = {0xd0: 1, 0xd1: 2, 0xd2: 4, 0xd3: 8}[c]
        return int.from_bytes(b[i:i + w], "big", signed=True), i + w
    if c in (0xd9, 0xda, 0xdb):
        w = {0xd9: 1, 0xda: 2, 0xdb: 4}[c]
        n = int.from_bytes(b[i:i + w], "big")
        i += w
        return b[i:i + n].decode("utf-8", "replace"), i + n
    if c in (0xdc, 0xdd):
        w = 2 if c == 0xdc else 4
        n = int.from_bytes(b[i:i + w], "big")
        return _arr(b, i + w, n)
    if c in (0xde, 0xdf):
        w = 2 if c == 0xde else 4
        n = int.from_bytes(b[i:i + w], "big")
        return _map(b, i + w, n)
    raise ValueError("unsupported msgpack tag 0x%02x at %d" % (c, i - 1))


def _arr(b, i, n):
    out = []
    for _ in range(n):
        v, i = _unpack(b, i)
        out.append(v)
    return out, i


def _map(b, i, n):
    out = {}
    for _ in range(n):
        k, i = _unpack(b, i)
        v, i = _unpack(b, i)
        out[k] = v
    return out, i


def mp_unpack(b):
    v, i = _unpack(b, 0)
    return v


# -- KISS framing -----------------------------------------------------------

FEND, FESC, TFEND, TFESC = 0xC0, 0xDB, 0xDC, 0xDD
CMD_PROVISION_REQ, CMD_PROVISION_RSP = 0x86, 0x87


def kiss_wrap(cmd, payload):
    out = bytearray([FEND, cmd])
    for x in payload:
        if x == FEND:
            out += bytes([FESC, TFEND])
        elif x == FESC:
            out += bytes([FESC, TFESC])
        else:
            out.append(x)
    out.append(FEND)
    return bytes(out)


class KissReader(object):
    """Un-escapes KISS frames out of a byte stream.

    Must tolerate interleaved traffic: a node in TNC mode is carrying its own
    Reticulum frames on the same wire, so everything that is not our response
    command byte is discarded rather than treated as an error.
    """

    def __init__(self):
        self.buf = bytearray()
        self.cmd = None
        self.esc = False
        self.in_frame = False

    def feed(self, data):
        frames = []
        for x in data:
            if x == FEND:
                if self.in_frame and self.cmd is not None and self.buf:
                    frames.append((self.cmd, bytes(self.buf)))
                self.buf = bytearray()
                self.cmd = None
                self.esc = False
                self.in_frame = True
                continue
            if not self.in_frame:
                continue
            if self.cmd is None:
                self.cmd = x
                continue
            if self.esc:
                x = FEND if x == TFEND else FESC if x == TFESC else x
                self.esc = False
            elif x == FESC:
                self.esc = True
                continue
            self.buf.append(x)
        return frames


# -- operations -------------------------------------------------------------

GET_SCHEMA, GET_INFO, GET_CAPABILITIES = 1, 2, 3
GET_STATE, SET_STATE, COMMIT, DISCARD = 4, 5, 6, 7
FACTORY_RESET, REBOOT, ERROR = 8, 9, 101

OP_NAMES = {1: "GET_SCHEMA", 2: "GET_INFO", 3: "GET_CAPABILITIES",
            4: "GET_STATE", 5: "SET_STATE", 6: "COMMIT", 7: "DISCARD",
            8: "FACTORY_RESET", 9: "REBOOT", 101: "ERROR"}

ERR_NAMES = {0: "Ok", 1: "MalformedRequest", 2: "UnknownOp",
             3: "UnknownNamespace", 4: "UnknownField", 5: "InvalidValue",
             6: "ConstraintViolation", 7: "ReadOnly", 8: "StorageError",
             9: "NotInitialized", 99: "Internal"}

TYPE_NAMES = {1: "bool", 2: "int", 3: "float", 4: "string", 5: "bytes",
              6: "enum", 7: "bytes[]", 8: "void"}

FLAG_NAMES = [(0x01, "live"), (0x02, "reboot"), (0x04, "ro"),
              (0x08, "secret"), (0x10, "cmd")]


def flags_str(f):
    return ",".join(n for bit, n in FLAG_NAMES if f & bit) or "-"


class ProvisionError(Exception):
    pass


class SerialPort(object):
    """pyserial, reduced to the read/write/close a Device needs.

    The Device speaks to whatever object a port_factory returns, so the same
    protocol code runs on a laptop (this, over /dev/ttyACM*) and on a phone
    (the app's Kotlin USB object, which already exposes read/write/close --
    see rtak-public's tracker_provision.py).
    """

    def __init__(self, path, baud):
        import serial
        # Open WITHOUT asserting DTR. On this board DTR/RTS drive the reset
        # line, so the obvious serial.Serial(port) would reboot a running node
        # just to ask it a question.
        self.ser = serial.Serial()
        self.ser.port = path
        self.ser.baudrate = baud
        self.ser.timeout = 0.2
        self.ser.dsrdtr = False
        self.ser.rtscts = False
        self.ser.open()

    def read(self, n):
        return self.ser.read(n)

    def write(self, data):
        self.ser.write(bytes(data))
        self.ser.flush()
        return len(data)

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass


class Device(object):
    def __init__(self, port_factory, timeout=6.0, verbose=False):
        # port_factory() -> a fresh object with read(n)/write(bytes)/close().
        # It is called again by reconnect(), because the node re-enumerates on
        # a reboot and the port in hand dies with it.
        self.port_factory = port_factory
        self.port = port_factory()
        self.reader = KissReader()
        self.timeout = timeout
        self.verbose = verbose
        self.seq = 0
        self._schema = None

    def reconnect(self, attempts=12, delay=3.0):
        """Re-open after a reboot.

        The node is not answerable the moment it is back on the USB bus: the
        group key is 200k PBKDF2 rounds, and provisioning only starts after
        that. A single optimistic call here reported a working reboot as a
        failure, so this retries rather than guesses a settling time.
        """
        self.close()
        last = None
        for _ in range(attempts):
            time.sleep(delay)
            try:
                self.port = self.port_factory()
                self.call(GET_INFO, timeout=4.0)
                return True
            except Exception as e:          # serial not back yet, or no reply
                last = e
        raise ProvisionError("node did not come back after reboot: %s" % last)

    def close(self):
        try:
            self.port.close()
        except Exception:
            pass

    def call(self, op, payload=None, timeout=None):
        self.seq = (self.seq + 1) & 0xFFFF
        req = mp_pack([op, self.seq, payload])
        if self.verbose:
            sys.stderr.write("-> %s seq=%d %r\n"
                             % (OP_NAMES.get(op, op), self.seq, payload))
        self.port.write(kiss_wrap(CMD_PROVISION_REQ, req))
        deadline = time.time() + (timeout or self.timeout)
        while time.time() < deadline:
            data = self.port.read(4096)
            if not data:
                continue
            for cmd, body in self.reader.feed(data):
                if cmd != CMD_PROVISION_RSP:
                    continue        # the node's own KISS traffic
                msg = mp_unpack(body)
                if (not isinstance(msg, list) or len(msg) != 3):
                    raise ProvisionError("malformed response envelope: %r" % (msg,))
                rop, rseq, rpay = msg
                if rseq != self.seq:
                    continue        # a stale reply to an earlier request
                if self.verbose:
                    sys.stderr.write("<- %s %r\n"
                                     % (OP_NAMES.get(rop, rop), rpay))
                if rop == ERROR:
                    code = rpay if isinstance(rpay, int) else (
                        rpay.get(1) if isinstance(rpay, dict) else rpay)
                    raise ProvisionError(
                        "device returned ERROR for %s: %s (%s)"
                        % (OP_NAMES.get(op, op),
                           ERR_NAMES.get(code, "code %r" % (code,)), code))
                return rpay
        raise ProvisionError(
            "no response to %s within %.0fs. Is this a provisioning-enabled "
            "firmware, and is the port right?"
            % (OP_NAMES.get(op, op), timeout or self.timeout))

    # -- schema, and the name -> id lookup built from it --------------------

    def schema(self, refresh=False):
        """[(ns_id, ns_name, parent, [(fid, fname, type, flags), ...]), ...]"""
        if self._schema is not None and not refresh:
            return self._schema
        raw = self.call(GET_SCHEMA)
        entries = raw.get(1) if isinstance(raw, dict) else raw
        out = []
        for e in entries or []:
            if not isinstance(e, (list, tuple)) or len(e) < 3:
                continue
            if len(e) >= 4 and isinstance(e[3], (list, tuple)):
                nsid, name, parent, fields = e[0], e[1], e[2], e[3]
            else:
                nsid, name, parent, fields = e[0], e[1], 0, e[2]
            fl = []
            for f in fields or []:
                if isinstance(f, (list, tuple)) and len(f) >= 2:
                    fl.append((f[0], f[1],
                               f[2] if len(f) > 2 else None,
                               f[3] if len(f) > 3 else 0))
                elif isinstance(f, dict):
                    fl.append((f.get(1), f.get(2), f.get(3), f.get(4, 0)))
            out.append((nsid, name, parent, fl))
        self._schema = out
        return out

    def find_field(self, ns_name, field_name):
        """Resolve ('Mesh Relay', 'Network Passphrase') -> (110, 2, type, flags).

        Raises with the available names rather than guessing, because writing a
        passphrase to the wrong field id would be silent and total.
        """
        want_ns = ns_name.strip().lower()
        want_f = field_name.strip().lower()
        for nsid, name, _parent, fields in self.schema():
            if (name or "").strip().lower() != want_ns:
                continue
            for fid, fname, ftype, flags in fields:
                if (fname or "").strip().lower() == want_f:
                    return nsid, fid, ftype, flags
            raise ProvisionError(
                "namespace %r has no field %r. It has: %s"
                % (ns_name, field_name,
                   ", ".join(repr(f[1]) for f in fields)))
        raise ProvisionError(
            "no namespace named %r. The device has: %s"
            % (ns_name, ", ".join(repr(n) for _, n, _p, _f in self.schema())))

    def get_state(self, ns_filter=None, draft=False):
        opts = {}
        if ns_filter:
            opts[1] = list(ns_filter)
        if draft:
            opts[2] = True
        resp = self.call(GET_STATE, opts or None)
        return (resp or {}).get(1, {}), (resp or {}).get(2, {})

    def set_state(self, state):
        resp = self.call(SET_STATE, {3: state}) or {}
        errs = resp.get(3) or []
        if errs:
            raise ProvisionError(
                "device rejected %d field(s): %s"
                % (len(errs), "; ".join(
                    "ns %s field %s: %s" % (e[0], e[1],
                                            ERR_NAMES.get(e[2], e[2]))
                    for e in errs)))
        return resp.get(1, 0), bool(resp.get(2))

    def commit(self, ns_filter=None):
        opts = {1: list(ns_filter)} if ns_filter else None
        return self.call(COMMIT, opts) or {}

    def reboot(self):
        # The node goes away mid-reply, so a timeout here is success, not
        # failure. Anything else would make a working reboot look broken.
        try:
            self.call(REBOOT, None, timeout=2.0)
        except ProvisionError:
            pass


# -- local key fingerprint, from the project's own mesh.py ------------------


def app_python():
    """The phone app's python directory next to this checkout, or None.

    The tool lives at <repo>/rtak-mesh-relay/tools. The app is a sibling
    clone of the repo root -- rtak-public in the current layout, rtak in the
    older development tree -- so try both layouts rather than one hardcoded
    path. On the phone this returns None and the imports below resolve in the
    app's own python directory, which is where this file is running.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    # Merged layout: rtak-mesh-relay sits under <repo>/tracker, so the app's
    # python is three levels up from tools/ and into app/.
    nested = os.path.normpath(os.path.join(
        here, "..", "..", "..", "app", "src", "main", "python"))
    if os.path.isdir(nested):
        return nested
    # Pre-merge layout: the app as a sibling clone under rtak-bridge/.
    for up, app in ((3, "rtak-public"), (3, "rtak"), (2, "rtak-public"),
                    (2, "rtak")):
        cand = os.path.normpath(os.path.join(
            here, *([".."] * up), "rtak-bridge", app, "app", "src", "main",
            "python"))
        if os.path.isdir(cand):
            return cand
    return None


def local_fingerprint(passphrase):
    """Derive the fingerprint the node SHOULD report, using the real mesh.py.

    Imported rather than reimplemented: a second copy of the KDF that drifted
    would turn this check from a verification into a coin toss.
    """
    cand = app_python()
    if cand:
        sys.path.insert(0, cand)
    import mesh
    return mesh.key_fingerprint(mesh.derive_key(passphrase))


def new_passphrase(words=6):
    """Six everyday words, from the app's own generator.

    Same generator both ends means a passphrase made here is one the phone's
    dialog would have produced, and it is dash-joined so it survives
    `adb shell input text` without quoting games.
    """
    cand = app_python()
    if cand:
        sys.path.insert(0, cand)
    import passphrase_gen
    return passphrase_gen.generate(words), passphrase_gen.bits(words)


def suggest_tracker_name():
    """A name for a new tracker: one everyday word, then "trkr" ("maple-trkr").

    Drawn from the same word list as the passphrase generator, so a name made
    here is one the phone's own suggestion could have produced. It is only a
    suggestion: the node name and the callsign are separate fields, and either
    can be typed over.
    """
    cand = app_python()
    if cand:
        sys.path.insert(0, cand)
    import node_names
    return node_names.tracker_name()


# What the firmware's two fields hold, NUL included (meshrelay_adapter.cpp:
# g_node_name[32], g_callsign[24]). A longer value is cut by strncpy with no
# word of it, so it is refused here instead.
MAX_NODE_NAME_BYTES = 31
MAX_CALLSIGN_BYTES = 23


def _check_label(what, value, limit):
    if value and len(value.encode("utf-8")) > limit:
        raise ProvisionError("%s %r is too long: the tracker keeps at most %d "
                             "bytes" % (what, value, limit))


# -- subcommands ------------------------------------------------------------


def cmd_info(dev, args):
    r = dev.call(GET_INFO)
    # A node that is still coming up answers GET_INFO with something that
    # decodes as a LIST rather than a map. Seen 2026-11-28 seconds after a
    # reset: `r.get(1)` then raised AttributeError and buried a traceback over
    # the one command that matters here. This is the command esp_flash tells
    # you to run to prove a board trusts its firmware, so "not ready yet" has
    # to read as "not ready yet" and not as a crash.
    if not isinstance(r, dict):
        print("the node did not answer with an info map (got %s)."
              % type(r).__name__)
        print("It is probably still booting. A board needs the boot plus "
              "however long its USB CDC takes to come back; give it ~30 s "
              "before concluding anything.")
        return 1
    print("firmware        : %s" % r.get(1))
    print("schema version  : %s" % r.get(2))
    print("needs reboot    : %s" % r.get(3))
    print("schema hash     : %s" % (("0x%08x" % r[4]) if r.get(4) else None))
    return 0


def cmd_caps(dev, args):
    for e in dev.call(GET_CAPABILITIES) or []:
        print("ns %-5s %-28s parent=%-5s fields=%-4s hash=%s"
              % (e.get(1), repr(e.get(2)), e.get(4), e.get(5),
                 ("0x%08x" % e[6]) if e.get(6) else "-"))
    return 0


def cmd_schema(dev, args):
    for nsid, name, parent, fields in dev.schema():
        if args.ns and nsid not in args.ns:
            continue
        print("ns %-5s %s%s" % (nsid, repr(name),
                                "  (parent %s)" % parent if parent else ""))
        for fid, fname, ftype, flags in fields:
            # A secret field's DEFAULT is in the schema even though its
            # committed value is not, so printing the schema verbatim would
            # hand over any passphrase compiled into the image.
            note = "  << secret: default withheld" if (flags or 0) & 0x08 else ""
            print("    %-4s %-26s %-9s [%s]%s"
                  % (fid, repr(fname), TYPE_NAMES.get(ftype, ftype),
                     flags_str(flags or 0), note))
    return 0


def cmd_get(dev, args):
    names = {}
    for nsid, nsname, _p, fields in dev.schema():
        names[nsid] = (nsname, {f[0]: f[1] for f in fields})
    values, drafts = dev.get_state(args.ns, draft=True)
    for nsid in sorted(values, key=lambda k: int(k)):
        nsname, fnames = names.get(nsid, ("?", {}))
        print("ns %-5s %s" % (nsid, repr(nsname)))
        for fid in sorted(values[nsid], key=lambda k: int(k)):
            d = (drafts.get(nsid) or {}).get(fid)
            print("    %-4s %-26s = %r%s"
                  % (fid, repr(fnames.get(fid, "?")), values[nsid][fid],
                     "   (draft: %r)" % (d,) if d is not None else ""))
    if not values:
        print("no readable state returned (secret / write-only fields are "
              "excluded by design)")
    return 0


def _coerce(ftype, raw):
    if ftype == 1:
        if raw.lower() in ("1", "true", "yes", "on"):
            return True
        if raw.lower() in ("0", "false", "no", "off"):
            return False
        raise ProvisionError("%r is not a boolean" % raw)
    if ftype in (2, 6):
        return int(raw, 0)
    if ftype == 3:
        return float(raw)
    if ftype == 5:
        return bytes.fromhex(raw)
    if ftype == 8:
        return None
    return raw


def cmd_set(dev, args):
    state = {}
    for item in args.assignment:
        if "=" not in item or "/" not in item.split("=")[0]:
            raise ProvisionError(
                "expected 'Namespace/Field=value', got %r" % item)
        lhs, raw = item.split("=", 1)
        ns_name, field_name = lhs.split("/", 1)
        nsid, fid, ftype, flags = dev.find_field(ns_name, field_name)
        if flags & 0x04:
            raise ProvisionError("%s/%s is read-only" % (ns_name, field_name))
        state.setdefault(nsid, {})[fid] = _coerce(ftype, raw)
        print("staging ns %s field %s (%s/%s) [%s]"
              % (nsid, fid, ns_name, field_name, flags_str(flags)))
    applied, needs_reboot = dev.set_state(state)
    print("staged %d field(s) into draft; draft needs reboot: %s"
          % (applied, needs_reboot))
    if not args.commit:
        print("NOT committed -- drafts are RAM-only and vanish on reboot. "
              "Re-run with --commit.")
        return 0
    dev.commit(sorted(state))
    print("committed")
    if needs_reboot:
        if args.reboot:
            print("rebooting (reboot-required field changed)")
            dev.reboot()
        else:
            print("REBOOT REQUIRED for at least one field -- pass --reboot, "
                  "or the committed value is on flash but not in force.")
    return 0


def cmd_fingerprint(dev, args):
    nsid, fid, _t, _f = dev.find_field("Mesh Relay Metrics", "Key Fingerprint")
    values, _ = dev.get_state([nsid])
    got = (values.get(nsid) or {}).get(fid)
    print("node key fingerprint : %s" % got)
    if args.passphrase:
        want = local_fingerprint(args.passphrase)
        print("expected from passphrase: %s" % want)
        if want == got:
            print("MATCH -- the node holds this key")
            return 0
        print("MISMATCH -- the node is on a different key. Nothing will "
              "decrypt between this node and anything using that passphrase.")
        return 2
    return 0


def provision_mesh(dev, passphrase, node_name=None, callsign=None, emit=None,
                   lora_raw_tx=None):
    """Set the mesh identity on a node, then prove it by fingerprint.

    `dev` is an already-constructed Device. `emit(str)` receives progress and
    defaults to print, so the CLI and the phone share one code path -- the
    phone passes its own emitter. This is the "network key + name" step that
    esp_flash.commission cannot do: it needs the RUNNING firmware's
    provisioning subsystem, not the ROM bootloader.

    `lora_raw_tx` (True/False/None) sets "LoRa Raw TX": send mesh frames with
    no RNS header. None leaves it alone. A node whose firmware predates the
    field is refused when asked to turn it ON -- it could not hear a group
    that sends raw -- and silently skipped when asked to leave it OFF, which
    is what that firmware does anyway.
    """
    say = emit or print
    _check_label("node name", node_name, MAX_NODE_NAME_BYTES)
    _check_label("callsign", callsign, MAX_CALLSIGN_BYTES)
    state, touched, needs_reboot = {}, [], False

    def stage(ns, field, value):
        nonlocal needs_reboot
        nsid, fid, ftype, flags = dev.find_field(ns, field)
        state.setdefault(nsid, {})[fid] = value
        touched.append("%s/%s [%s]" % (ns, field, flags_str(flags)))
        if flags & 0x02:
            needs_reboot = True

    if passphrase:
        stage("Mesh Relay", "Network Passphrase", passphrase)
    if node_name:
        stage("Mesh Relay", "Node Name", node_name)
    if callsign:
        stage("Mesh Relay", "Callsign", callsign)
    if lora_raw_tx is not None:
        try:
            stage("Mesh Relay", "LoRa Raw TX", bool(lora_raw_tx))
        except ProvisionError:
            if lora_raw_tx:
                raise ProvisionError(
                    "this node's firmware is too old to send LoRa without the "
                    "Reticulum header; flash the current firmware first")
            say("node firmware has no 'LoRa Raw TX' field; it sends the old "
                "format, which is what was asked")
    if not state:
        say("nothing to change")
        return 0
    for t in touched:
        say("staging %s" % t)

    applied, draft_reboot = dev.set_state(state)
    say("staged %d field(s)" % applied)
    dev.commit(sorted(state))
    say("committed")

    if needs_reboot or draft_reboot:
        say("rebooting so the new key takes effect...")
        dev.reboot()
        say("waiting for the node to come back and re-derive its key")
        dev.reconnect()
        dev.schema(refresh=True)

    if not passphrase:
        return 0
    want = local_fingerprint(passphrase)
    for attempt in range(10):
        try:
            nsid, fid, _t, _f = dev.find_field("Mesh Relay Metrics",
                                               "Key Fingerprint")
            values, _ = dev.get_state([nsid])
            got = (values.get(nsid) or {}).get(fid)
        except ProvisionError:
            got = None
        if got and got != "----":
            say("node fingerprint %s, expected %s" % (got, want))
            if got == want:
                say("MATCH -- node provisioned and holding the right key")
                return 0
            say("MISMATCH -- provisioning took but the key is not the one "
                "derived from that passphrase")
            return 2
        time.sleep(3)
    say("node did not report a fingerprint yet; re-run `fingerprint "
        "--passphrase ...` in a moment")
    return 1


def cmd_mesh(dev, args):
    """The `mesh` subcommand: passphrase generation, then provision_mesh."""
    passphrase = args.passphrase
    if args.generate:
        passphrase, bits = new_passphrase()
        print("generated passphrase: %s" % passphrase)
        print("  (%d words, ~%.0f bits before key derivation)"
              % (len(passphrase.split("-")), bits))
    raw = {"on": True, "off": False}.get(args.lora_raw)
    if not passphrase and not (args.node_name or args.callsign) and raw is None:
        raise ProvisionError("nothing to do: pass --passphrase/--generate "
                             "and/or --node-name/--callsign/--lora-raw")
    return provision_mesh(dev, passphrase, node_name=args.node_name,
                          callsign=args.callsign, lora_raw_tx=raw)


# -- codec self-test --------------------------------------------------------


def selftest():
    cases = [None, True, False, 0, 1, 127, 128, 255, 256, 65535, 65536,
             2 ** 32 - 1, 2 ** 32, -1, -32, -33, -128, -129, -32768,
             -2 ** 31, 1.5, -0.25, "", "a" * 31, "b" * 32, "c" * 300,
             "éèê", b"", b"\x00\xff" * 10, b"z" * 300,
             [], [1, 2, 3], list(range(20)),
             {}, {1: 2}, {i: str(i) for i in range(20)},
             [1, "two", {3: [True, None, 4.5]}],
             {1: {1: True, 6: 300}, 101: {1: 915000000.0}}]
    bad = 0
    for c in cases:
        try:
            got = mp_unpack(mp_pack(c))
        except Exception as e:
            print("FAIL %r raised %s" % (c, e))
            bad += 1
            continue
        if got != c:
            print("FAIL %r -> %r" % (c, got))
            bad += 1
    # Envelope and framing, which is what actually goes on the wire.
    env = mp_pack([SET_STATE, 7, {3: {110: {2: "pass-phrase"}}}])
    if mp_unpack(env) != [SET_STATE, 7, {3: {110: {2: "pass-phrase"}}}]:
        print("FAIL envelope round trip")
        bad += 1
    # A payload containing FEND and FESC must survive escaping.
    payload = bytes([FEND, FESC, TFEND, TFESC, 0x00, 0xFF])
    framed = kiss_wrap(CMD_PROVISION_REQ, payload)
    frames = KissReader().feed(framed + bytes([FEND]))
    if frames != [(CMD_PROVISION_REQ, payload)]:
        print("FAIL kiss round trip: %r" % (frames,))
        bad += 1
    # Interleaved foreign KISS traffic must be ignored, not mis-parsed.
    noise = kiss_wrap(0x00, b"\x01\x02\x03")
    frames = KissReader().feed(noise + framed + bytes([FEND]))
    if (CMD_PROVISION_REQ, payload) not in frames:
        print("FAIL response lost among other KISS traffic: %r" % (frames,))
        bad += 1
    print("%d cases, %d failures" % (len(cases) + 3, bad))
    return 1 if bad else 0


# -- entry point ------------------------------------------------------------


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--port", default="/dev/ttyACM0")
    p.add_argument("--baud", type=int, default=115200)
    p.add_argument("--verbose", "-v", action="store_true")
    p.add_argument("--selftest", action="store_true",
                   help="round-trip the MsgPack and KISS codecs; no device")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("info")
    sub.add_parser("caps")
    s = sub.add_parser("schema"); s.add_argument("--ns", type=int, nargs="*")
    s = sub.add_parser("get"); s.add_argument("--ns", type=int, nargs="*")

    s = sub.add_parser("set")
    s.add_argument("assignment", nargs="+",
                   help="'Namespace/Field=value', e.g. 'Mesh Relay/Callsign=X'")
    s.add_argument("--commit", action="store_true")
    s.add_argument("--reboot", action="store_true")

    s = sub.add_parser("fingerprint")
    s.add_argument("--passphrase", default="",
                   help="compare the node's fingerprint against this")

    s = sub.add_parser("mesh")
    s.add_argument("--passphrase", default="")
    s.add_argument("--generate", action="store_true",
                   help="make a six-word passphrase with the app's generator")
    s.add_argument("--node-name", default="")
    s.add_argument("--callsign", default="")
    s.add_argument("--lora-raw", choices=("on", "off"), default=None,
                   help="send LoRa frames with no RNS header (step 2 of the "
                        "raw-frame rollout); leaves it alone if not given")
    s.add_argument("--reboot-wait", type=float, default=18.0)

    a = p.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.cmd:
        p.print_help()
        return 1

    dev = Device(lambda: SerialPort(a.port, a.baud), verbose=a.verbose)
    try:
        return {"info": cmd_info, "caps": cmd_caps, "schema": cmd_schema,
                "get": cmd_get, "set": cmd_set, "mesh": cmd_mesh,
                "fingerprint": cmd_fingerprint}[a.cmd](dev, a)
    except ProvisionError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    finally:
        dev.close()


if __name__ == "__main__":
    sys.exit(main())
