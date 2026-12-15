"""
Milestone 6: authenticated encryption, and the frame identity a mesh needs.

Everything the bridge has sent so far went out on a single RNS destination of
type PLAIN, which is unauthenticated and unencrypted by design. Anyone with an
RNode on the same frequency and the destination hash can read every position
and inject events that ATAK will render as real; `_NODE_ID` is a random value
in a file with nothing binding a frame to it, so milestone 4's acknowledgement
accounting can be forged by anyone in earshot.

PLAIN is also single-hop and always will be -- Transport excludes PLAIN from
the path table and never injects plain broadcasts into transport. The
alternative RNS offers, a SINGLE destination, is routed multi-hop but costs a
fixed ~80 bytes of crypto per message *per recipient*: about 123% duty cycle
for 16 nodes reporting once a minute, which does not fit in the channel. So
this module keeps the cheap PLAIN broadcast -- one transmission reaches every
node in earshot -- and puts our own encryption and our own frame identity on
top of it.

WHAT THIS LAYER ADDS, AND WHAT IT COSTS

    [ctrl 1][origin 3][epoch 2][seq 2][hops 1]  header, sent in clear
    [ ciphertext, same length as the plaintext frame            ]
    [ tag 4                                                     ]

13 bytes on a 61-byte position report. The header is deliberately readable --
duplicate suppression has to work before anything is decrypted, or a relay
would have to trial-decrypt everything it hears -- and ALL of it, `hops`
included, is covered by the authentication tag, so no header byte can be
altered by anyone without the key.

FRAME FORMAT 2 (2026-12). Format 1 had a one-byte epoch and left `hops` out of
the authenticated data so that a relay could decrement it without the key.
Two problems followed: under one key a node could spend only 256 epochs before
it had to stop transmitting, and anyone in earshot could rewrite `hops` --
which is what separates a frame heard directly from one a relay passed on, so
a rewritten copy could plant a false neighbour in every node's table. Format 2
widens the epoch to two bytes and authenticates `hops`; a relay now decrypts
and re-seals the frame with one hop spent (see Mesh.forward). The cost is one
byte per frame. Format 1 frames are refused and reported as `wrong_version`.

WHY THE NONCE IS NOT ON THE WIRE

AES-CCM needs a 12-byte nonce that never repeats under one key. Transmitting
one would cost 12 bytes a frame; instead it is *derived* from header fields
that are already there and already authenticated:

    nonce = origin(3) || epoch(2) || seq(2) || hops(1) || 00 00 00 || 02

That is what keeps the crypto overhead at 4 bytes (plus the 11-byte header)
rather than 16 (plus the header). The trailing 02 is the frame format, so no
format-2 nonce can equal a format-1 nonce (whose last byte was always 0).

`hops` is IN the nonce because a relay re-seals: the same (origin, epoch, seq)
goes out once per hop count. Including `hops` makes every one of those a
different nonce, so re-sealing is ordinary CCM use and never a reuse. Two
relays forwarding the same frame at the same hop count produce byte-identical
packets -- same key, nonce, plaintext and AAD -- which reveals nothing.

So nonce uniqueness is exactly the question "can one node ever reuse an
(epoch, seq) pair", which is why the sequencing below is written the way it is
and should be changed with care: reusing a nonce under CCM leaks the XOR of
two plaintexts and opens the door to forgery. It is the one bug in this file
that would be genuinely dangerous.

Sequence numbers are monotonic within a process. Across restarts they would
start again from zero, so a COUNTER is persisted and incremented at every
start -- one small file write per process, not per frame -- and a wrap of `seq`
bumps it too. See `Mesh.next_frame_id`.

THE EPOCH IS SIXTEEN BITS. The counter is stored in the epoch file in a map of
key fingerprint -> counter (at most MAX_EPOCH_KEYS keys, least recently used
dropped), so returning to an earlier passphrase continues its count. Under one
key it can be spent 65536 times (every process start, every re-key, every
16-bit seq wrap) -- years of restarts -- after which the Mesh refuses to
transmit (`wrap()` raises MeshError) until the passphrase is changed, which
gives a new key and therefore a fresh nonce space. Receiving is unaffected.
The same stop applies when the counter cannot be written to disk: there is no
random-epoch fallback. A LOST counter file under an UNCHANGED key restarts
the counter at 0 and so could reuse low counters; that case is flagged
(`counter_reset`) and the bridge comes back under a new node id.

WHY AES-CCM WITH A TRUNCATED TAG

Not RNS's own Token: it spends 48 bytes (a 16-byte IV and a full 32-byte HMAC)
plus PKCS7 padding, which is 79% overhead on a position report. Not AES-GCM
either, because pyca will not truncate a GCM tag and 16 bytes is more than this
channel can spare. CCM with a short tag is what 802.15.4 and LoRaWAN use for
the same reason, and pyca exposes the tag length directly (4 bytes here, see
TAG_LEN).

TRUST MODEL, STATED PLAINLY

One key, shared by the whole group, derived from a passphrase. Holding it *is*
membership: a node that cannot decrypt is not a peer, and its beacons are
ignored. That authenticates the GROUP, not the MEMBER -- any node holding the
key can put another node's id in `origin` and be believed. This is the same
model as WPA2-PSK and Meshtastic's channels, and it is the right default for a
squad whose radios are all accounted for, but it is a choice and not an
oversight. Per-node signatures would close it at 64 bytes a frame (Ed25519),
which more than doubles a position report; there is room in the frame type
space to add that later without disturbing this format.

What an outsider (no key) can still do, stated plainly: record a frame in one
place and transmit it somewhere else. Everything in it verifies, so a node
that has not heard it yet accepts it, and if it was a direct copy that node
now believes the far-away origin is its neighbour. Duplicate suppression and
the replay window stop it from working twice, but only time or position
checks could stop it working once. Right after a node restarts, a recording
from a peer's current epoch can also be accepted once (see ReplayWindow).

Two further consequences worth stating: a lost radio compromises the group
until the passphrase is changed, and the readable header leaks who is
transmitting and how often, which is traffic analysis that IPsec and WireGuard
also accept.

Deliberately free of RNS and Android imports, with the clock injected, so the
whole thing is testable on a desktop. Same shape as tx_policy.py and
reliable.py.

IMPORTANT: the on-device interpreter is CPython 3.8 (Chaquopy ships
libpython3.8.so). Keep this module 3.8-compatible -- no match statements, no
`X | Y` annotations, no str.removeprefix.
"""

import collections
import hashlib
import json
import os
import struct
import threading
import time

import cot_codec

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM
    from cryptography.exceptions import InvalidTag
    HAVE_AEAD = True
except ImportError:  # pragma: no cover - present on device and in the venv
    AESCCM = None

    class InvalidTag(Exception):
        pass

    HAVE_AEAD = False


class MeshError(Exception):
    pass


# Header layout (frame format 3, the M3 flooding header). Every byte is
# authenticated, so the AAD is the whole header.
#
#   0      ctrl     (PROTOCOL_VERSION << 4) | T_MESH
#   1-3    origin   raw node id
#   4-5    epoch    key/counter generation, big-endian
#   6-7    seq      per-origin, big-endian
#   8      hops     high nibble: transmissions still allowed (a relay re-seals
#                   with one fewer); low nibble: transmissions so far,
#                   saturating at 15. "So far" is what tells a receiver whether
#                   a copy was heard FIRST-HAND (0) and, for hop
#                   acknowledgement, whether a copy has moved further out than
#                   the one it answers.
#   9      cost     the TRANSMITTER's cumulative link cost back to the origin
#                   (ETX x 2, see relay.link_cost); 0 from the origin itself,
#                   255 unknown. Carried now so routed forwarding (M3 stage 2)
#                   needs no further format change.
#   10     relayer  low byte of the node id that transmitted THIS copy. The
#                   coverage test has to be asked about the node a copy came
#                   from, not its origin: format 2 asked about the origin, so a
#                   node two hops out never had the digest it needed and
#                   relaying stopped after one relay (mesh10/docs/RESULTS.md).
HEADER_LEN = 11
ORIGIN_LEN = 3
AAD_LEN = HEADER_LEN
NONCE_LEN = 12
# The frame format, as a number: 3 since the M3 flooding header (relayer, path
# cost, hops travelled). Also the last byte of every nonce (see _nonce).
FRAME_FORMAT = 3
# Authentication tag. FOUR bytes, not the eight this shipped with.
#
# Every frame on this link pays it, and the frames that matter most are tiny --
# a 6-byte ack rode inside 35 bytes of header and seal, so the seal was more
# than half of what a receipt cost to send. Four bytes is ~2% of a position
# report's airtime and ~8% of an ack's.
#
# What it costs: a forgery succeeds with probability 2^-32 per attempt instead
# of 2^-64. That is the honest downgrade, and it is defensible HERE rather than
# in general, because the channel is the limit on attempts. At SF8/125 kHz a
# forged frame takes ~0.13 s of airtime, so an attacker transmitting flat out
# manages ~460 attempts an hour and needs ~10^6 years for an even chance --
# against a group key that a compromised phone hands over instantly. The tag
# was never the weakest part of this design and shortening it does not make it
# so. On a fast link where an attacker could try billions of times, the same
# arithmetic gives the opposite answer.
#
# Replay is unaffected: SeenCache keys on (origin, epoch, seq) and rejects a
# repeat whatever its tag says.
TAG_LEN = 4
OVERHEAD = HEADER_LEN + TAG_LEN
# A clear frame (cot_codec.T_CLEAR) is the header and the plaintext: no tag.
CLEAR_OVERHEAD = HEADER_LEN

_HOPS_OFFSET = 8
_COST_OFFSET = 9
_RELAYER_OFFSET = 10
_NONCE_PAD = b"\x00" + bytes([FRAME_FORMAT])

# Path cost meaning "this transmitter does not know its cost to the origin".
COST_UNKNOWN = 255
# The hops-travelled nibble saturates here rather than wrapping.
MAX_TRAVELLED = 15


def _nonce(header):
    """Derived, never transmitted. origin || epoch || seq || hops || cost ||
    relayer, then the pad ending in FRAME_FORMAT. Unique exactly as long as
    one origin never reuses an (epoch, seq) pair: the per-hop fields only ever
    separate re-seals of the same frame, which carry the same plaintext. Two
    relayers producing byte-identical headers (same short id, same position in
    the flood) produce the same nonce over the same plaintext, i.e. the same
    ciphertext, which reveals nothing new."""
    return bytes(header[1:HEADER_LEN]) + _NONCE_PAD


def split_hops(byte):
    """(remaining, travelled) from the header's hops byte."""
    return (byte >> 4) & 0x0F, byte & 0x0F


def join_hops(remaining, travelled):
    remaining = min(max(int(remaining), 0), MAX_HOPS)
    travelled = min(max(int(travelled), 0), MAX_TRAVELLED)
    return (remaining << 4) | travelled


def short_id(origin):
    """The one-byte id a node puts in the relayer field: the low byte of its
    3-byte node id. Ambiguous by design -- see peers.PeerTable.resolve_short."""
    return bytes(origin)[-1]


# The most transmissions a frame may still be allowed: the high nibble of the
# hops byte. It exists so a forged hop count cannot ask the network for more
# than a bounded amount of work; relay.hop_cap() picks the real value.
MAX_HOPS = 15

# `hops` is the number of FURTHER transmissions a frame may receive, so zero
# means "deliver but do not forward" -- the reach the bridge had before step 3.
# It stays the default because it is the safe answer for anything the caller
# has not classified; relay.hop_cap() is what picks a real value per frame.
DEFAULT_HOPS = 0

KEY_BYTES = 32

# The passphrase is chosen by a human and therefore low-entropy, so it is
# stretched rather than merely hashed. The salt is fixed because every node has
# to derive the SAME key from the SAME passphrase -- this is a group key, not a
# stored credential, so a per-node salt would defeat the purpose. The stretching
# is what makes a weak passphrase expensive to attack; the fixed salt only means
# the work can be done once for a given passphrase rather than once per node.
KDF_ROUNDS = 200000
KDF_SALT = b"atakrns-mesh-v1"

# How long a frame id is remembered. Long enough that a retransmission or a
# relayed copy arriving late is still recognised as a duplicate; short enough
# that memory stays bounded on a phone.
DEFAULT_SEEN_TTL_S = 300.0
DEFAULT_MAX_SEEN = 512

# Consecutive rejections, with nothing decrypting in between, before calling it
# a wrong passphrase rather than noise. One is meaningless -- a foreign network
# on the same frequency produces them all day, and so does corruption the
# radio's CRC let through. Two in a row with nothing in between is a peer whose
# key does not match ours, since anything that decrypts resets the count.
MISMATCH_THRESHOLD = 2

_EPOCH_PATH = os.path.expanduser("~/.atakrns_mesh_epoch")


def derive_key(passphrase, rounds=KDF_ROUNDS, salt=KDF_SALT):
    """Passphrase -> 32-byte group key. Same passphrase, same key, everywhere."""
    if not passphrase:
        raise MeshError("mesh passphrase must not be empty")
    if not isinstance(passphrase, bytes):
        passphrase = passphrase.encode("utf-8")
    return hashlib.pbkdf2_hmac("sha256", passphrase, salt, rounds, dklen=KEY_BYTES)


def key_fingerprint(key):
    """Four hex characters identifying a key, for comparing two devices.

    Provisioning a shared secret by reading it off one screen and typing it
    into another is exactly where a silent typo turns into "the radios are
    broken" -- the symptom of a wrong passphrase is indistinguishable from a
    dead link, because both mean nothing arrives. Two nodes showing the same
    fingerprint have the same key; different fingerprints say so immediately.

    A hash of the derived key, not of the passphrase, so it also catches a
    mismatch in the derivation itself. Sixteen bits is far too short to attack
    a key with and quite enough to spot a typo, which is the whole job.
    """
    return hashlib.sha256(b"atakrns-fingerprint" + key).hexdigest()[:4]


def node_id_bytes(node_id):
    """The bridge carries node ids as 6 hex characters; the wire carries 3 raw
    bytes. Anything else is a programming error rather than bad input, so this
    raises rather than guessing."""
    if isinstance(node_id, (bytes, bytearray)):
        raw = bytes(node_id)
    else:
        try:
            raw = bytes.fromhex(node_id)
        except (ValueError, TypeError):
            raise MeshError("node id %r is not hex" % (node_id,))
    if len(raw) != ORIGIN_LEN:
        raise MeshError("node id must be %d bytes, got %d" % (ORIGIN_LEN, len(raw)))
    return raw


def node_id_hex(raw):
    return raw.hex()


# The wire epoch is two bytes. The top bit is not part of the counter: it says
# whether the ORIGIN acknowledges messages end to end (see EPOCH_NO_ACK), so a
# key has 32768 counter values to spend.
EPOCH_SPACE = 0x8000

# Set in the wire epoch by an origin that never sends end-to-end acks -- a
# tracker, which relays and reports its own position but has no ATAK to hand a
# message to. A sender must not wait on such a node for an ack, or every
# message sent within its earshot ends UNDELIVERED "owed by" the tracker (the
# 2026-12-14 three-node bench: 38 of 41). It rides the epoch rather than the
# beacon because a beacon is never relayed, so a node two hops from a tracker
# would never learn it, while the epoch is in every frame's authenticated
# header and a relay re-seals it unchanged. The bit is constant for an origin,
# so restart detection and replay keys, which compare whole epochs, are
# unaffected.
EPOCH_NO_ACK = 0x8000


def epoch_acks(epoch):
    """Does the origin of a frame with this wire epoch acknowledge messages?"""
    return not (int(epoch) & EPOCH_NO_ACK)

# Why a Mesh will not transmit. None means it will.
EXHAUSTED_SPACE = "space"      # the counter reached EPOCH_SPACE under this key
EXHAUSTED_PERSIST = "persist"  # the counter could not be written to disk

MSG_SPACE = "nonce space exhausted \u2014 change the passphrase"
MSG_PERSIST = "cannot persist the transmit counter"
STATUS_SPACE = ("TRANSMIT STOPPED: counter space used up \u2014 "
                "set a NEW passphrase on every phone")
STATUS_PERSIST = ("TRANSMIT STOPPED: cannot persist the transmit counter "
                  "\u2014 free storage space or set a NEW passphrase")
# From this many counters spent under one key, the status line asks for a new
# passphrase before the counter runs out and transmit stops.
COUNTER_WARN_AT = EPOCH_SPACE - 1024
STATUS_COUNTER_LOW = ("COUNTER LOW: %d of %d used \u2014 change the passphrase "
                      "soon")
STATUS_COUNTER_RESET = ("COUNTER FILE WAS LOST \u2014 change the passphrase soon")


EpochClaim = collections.namedtuple("EpochClaim", "counter exhausted counter_reset")


# Counters remembered per key. Past this many, the least recently used key's
# entry is dropped. A team that cycles through more than this many passphrases
# and then returns to a dropped one re-opens the nonce-reuse gap for THAT old
# key's recordings (its counter restarts at 0); that is outside the threat
# model.
MAX_EPOCH_KEYS = 32


def _read_epoch_file(path, fp=None):
    """-> (counters, lost). `counters` maps fingerprint -> last counter, oldest
    use first; `lost` is True when nothing usable is there.

    Three formats are read: the current {"counters": {fp: n, ...}}, round 1's
    {"fp": ..., "counter": n}, and the bare integer older builds wrote. A bare
    integer has no key of its own and is adopted under `fp`, the key being
    loaded now.
    """
    try:
        with open(path) as f:
            text = f.read().strip()
    except OSError:
        return {}, True
    try:
        data = json.loads(text)
    except ValueError:
        return {}, True
    if isinstance(data, bool):
        return {}, True
    if isinstance(data, int):
        return ({fp or "": data}, False) if data >= 0 else ({}, True)
    if isinstance(data, dict):
        table = data.get("counters")
        if isinstance(table, dict):
            if all(isinstance(k, str) and isinstance(v, int)
                   and not isinstance(v, bool) and v >= 0
                   for k, v in table.items()):
                return dict(table), False
            return {}, True
        counter = data.get("counter")
        old_fp = data.get("fp")
        if (isinstance(counter, int) and not isinstance(counter, bool)
                and counter >= 0 and (old_fp is None or isinstance(old_fp, str))):
            return {(old_fp if old_fp is not None else (fp or "")): counter}, False
    return {}, True


def _write_epoch_file(counters, path):
    """Atomically rewrite the whole map; True if it stuck."""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w") as f:
            f.write(json.dumps({"counters": counters}))
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def _touch(counters, key, counter):
    """Record `counter` for `key` as the most recently used entry, then drop
    the least recently used ones beyond MAX_EPOCH_KEYS."""
    counters.pop(key, None)
    counters[key] = int(counter)
    while len(counters) > MAX_EPOCH_KEYS:
        del counters[next(iter(counters))]


def load_epoch(path=_EPOCH_PATH, fp=None):
    """Claim the next transmit counter under key fingerprint `fp`.

    Called once per process and once per re-key. Sequence numbers restart at
    zero on every launch, so without this a restarted node would reuse
    (epoch, seq) pairs it had already used -- nonce reuse, the one failure in
    this module with real consequences.

    The file keeps one counter PER key, so going passphrase A -> B -> A
    continues A's count instead of restarting it against recordings made
    under A.

    * Key already in the file: its stored counter + 1.
    * Key not in the file (but the file is fine): 0. A new key is a fresh nonce
      space, and not a sign of anything lost.
    * File missing or corrupt: 0, with `counter_reset` set. Under an unchanged
      key this could reuse low counters, which is why it is reported rather
      than hidden; the airtight fix is changing the passphrase.
    * Counter would reach EPOCH_SPACE: `exhausted` = EXHAUSTED_SPACE and the
      stored counter is left as it was. The Mesh will refuse to transmit.
    * Counter cannot be saved: `exhausted` = EXHAUSTED_PERSIST. There is no
      random fallback.
    """
    key = fp or ""
    counters, lost = _read_epoch_file(path, fp)
    counter_reset = lost
    stored = counters.get(key)
    counter = 0 if stored is None else stored + 1
    if counter >= EPOCH_SPACE:
        # Mark the key as just used (so it is not the next one evicted) but
        # keep its stored counter; a failed write changes nothing.
        _touch(counters, key, stored)
        _write_epoch_file(counters, path)
        return EpochClaim(counter, EXHAUSTED_SPACE, counter_reset)
    if not save_epoch(counter, fp, path, _counters=counters):
        return EpochClaim(counter, EXHAUSTED_PERSIST, counter_reset)
    return EpochClaim(counter, None, counter_reset)


def save_epoch(counter, fp=None, path=_EPOCH_PATH, _counters=None):
    """Record the counter now in use under key `fp`, so the next start comes
    after it. Also called when a sequence wrap bumps the counter mid-run --
    that bump has the same meaning as a restart and has to survive one. The
    other keys' counters are kept. Returns whether it stuck; a False is treated
    by the Mesh as grounds to stop transmitting. Written to a temporary file
    and renamed, so a crash mid-write cannot leave a corrupt file (which would
    read as a lost one).
    """
    counters = _counters if _counters is not None else _read_epoch_file(path, fp)[0]
    _touch(counters, fp or "", counter)
    return _write_epoch_file(counters, path)


Inbound = collections.namedtuple(
    "Inbound", "origin epoch seq hops frame duplicate travelled cost relayer")
# travelled/cost/relayer arrived with frame format 3; defaults keep the many
# positional constructions in tests and callers working.
Inbound.__new__.__defaults__ = (0, 0, None)


class SeenCache(object):
    """Remembers frame ids, so a duplicate is neither relayed nor delivered twice.

    Same shape as reliable.ReliableRx's seen-set and for the same reasons: it
    runs on the RNode serial read thread, where an O(n) scan stalls radio
    reception, so expiry walks from the head of an insertion-ordered dict and
    stops at the first live entry.

    This bounds SHORT-horizon replay: a recorded frame played back inside the
    TTL is recognised and dropped. Outside the TTL it is not -- the per-origin
    ReplayWindow below is what covers that for authenticated frames; clear
    frames rely on this cache (and the caller's check of the decoded event's
    timestamp against the clock) alone.
    """

    def __init__(self, ttl_s=DEFAULT_SEEN_TTL_S, max_seen=DEFAULT_MAX_SEEN,
                 clock=time.monotonic):
        self.ttl_s = ttl_s
        self.max_seen = max_seen
        self._clock = clock
        self._seen = collections.OrderedDict()
        self._lock = threading.Lock()
        # Called with the frame id after forget() drops it. A Mesh sets this so
        # that forgetting a frame also clears its ReplayWindow bit: simulated
        # deafness has to leave no trace in EITHER structure.
        self.on_forget = None

    def check(self, frame_id):
        """True the first time a frame id is offered, False afterwards.

        Never raises: failing open costs a duplicate, failing closed drops a
        real message.
        """
        try:
            with self._lock:
                now = self._clock()
                while self._seen:
                    key, seen_at = next(iter(self._seen.items()))
                    if now - seen_at < self.ttl_s:
                        break
                    self._seen.pop(key)
                if frame_id in self._seen:
                    return False
                self._seen[frame_id] = now
                while len(self._seen) > self.max_seen:
                    self._seen.popitem(last=False)
                return True
        except Exception:
            return True

    def contains(self, frame_id):
        """True if the id is currently remembered. READ-ONLY: expires old
        entries but never inserts, so asking cannot change what a later check()
        says. Never raises; failing open (False) costs a duplicate."""
        try:
            with self._lock:
                now = self._clock()
                while self._seen:
                    key, seen_at = next(iter(self._seen.items()))
                    if now - seen_at < self.ttl_s:
                        break
                    self._seen.pop(key)
                return frame_id in self._seen
        except Exception:
            return False

    def forget(self, frame_id):
        """Drop a frame id, so the next copy of it reads as new again.

        For a receiver that decides, after unwrapping, that it should never
        have heard this frame -- which on a real radio only happens when the
        bench is simulating a node being out of range. Leaving the id recorded
        would make the RELAYED copy of the same frame look like a replay and be
        dropped, which is precisely the thing a multi-hop test needs to see
        arrive. Simulated deafness has to leave no trace to be worth anything.
        """
        try:
            with self._lock:
                self._seen.pop(frame_id, None)
        except Exception:
            pass
        hook = self.on_forget
        if hook is not None:
            try:
                hook(frame_id)
            except Exception:
                pass

    def __len__(self):
        return len(self._seen)


# Replay window: how far behind an origin's newest sequence number a frame may
# arrive and still be accepted (once). 128 sequence numbers at LoRa's fastest
# (~0.13 s/frame) is at least ~17 s of flat-out sending by ONE origin, and real
# senders are far slower (a beacon a minute, positions every few seconds), so
# relayed copies -- which arrive seconds late (relay.py: 2 s windows, 60 s
# message TTL) -- sit comfortably inside it. The arithmetic is documented, not
# asserted.
REPLAY_WINDOW = 128
MAX_REPLAY_ORIGINS = 256
MAX_RETIRED_EPOCHS = 4

# ReplayWindow.check() verdicts.
REPLAY_ACCEPT = "accept"
REPLAY_DUPLICATE = "duplicate"          # heard again: deliver as a duplicate
REPLAY_REJECT = "replayed"              # behind the window, or a retired epoch
REPLAY_REJECT_UNKNOWN = "replayed_unknown_epoch"


_PEER_EPOCH_PATH = os.path.expanduser("~/.atakrns_mesh_peer_epochs")
# Origins remembered per key, least recently advanced dropped first. A dropped
# origin simply has no floor, which is how every origin was treated before.
MAX_PEER_FLOORS = 256
# Keys whose floors are kept. Epochs are per key, so a floor learned under one
# passphrase means nothing under another; a few are kept so that switching
# back and forth between two passphrases does not discard them.
MAX_PEER_FLOOR_KEYS = 4


class PeerEpochStore(object):
    """Each origin's newest epoch under one key, persisted for ReplayWindow.

    {"floors": {fingerprint: {origin_hex: epoch, ...}, ...}} in one file,
    rewritten atomically on every advance. A missing or corrupt file reads as
    empty -- no floors -- which is the old behaviour, never a lockout.
    """

    def __init__(self, fp, path=_PEER_EPOCH_PATH):
        self.fp = fp or ""
        self.path = path
        self._all = self._read()
        self._mine = self._all.pop(self.fp, collections.OrderedDict())
        self._all[self.fp] = self._mine          # most recently used key last
        while len(self._all) > MAX_PEER_FLOOR_KEYS:
            del self._all[next(iter(self._all))]

    def _read(self):
        try:
            with open(self.path) as f:
                data = json.load(f)
            table = data["floors"]
            out = collections.OrderedDict()
            for fp, origins in table.items():
                inner = collections.OrderedDict()
                for hx, ep in origins.items():
                    if (isinstance(ep, int) and not isinstance(ep, bool)
                            and 0 <= ep < EPOCH_SPACE and len(hx) == 2 * ORIGIN_LEN):
                        bytes.fromhex(hx)
                        inner[hx] = ep
                out[str(fp)] = inner
            return out
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return collections.OrderedDict()

    def get(self, origin):
        return self._mine.get(bytes(origin).hex())

    def record(self, origin, epoch):
        """Remember `epoch` as `origin`'s floor. Never lowers one. Returns
        whether the file write stuck; a failure keeps the floor in memory."""
        hx = bytes(origin).hex()
        old = self._mine.pop(hx, None)
        self._mine[hx] = epoch if old is None else max(old, epoch)
        while len(self._mine) > MAX_PEER_FLOORS:
            del self._mine[next(iter(self._mine))]
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w") as f:
                f.write(json.dumps({"floors": self._all}))
            os.replace(tmp, self.path)
            return True
        except OSError:
            return False

    def __len__(self):
        return len(self._mine)


class ReplayWindow(object):
    """Per-origin anti-replay window over AUTHENTICATED frames only.

    SeenCache forgets after 300 s, so anything recorded and replayed later than
    that used to be accepted as fresh: fake liveness, old positions re-posted,
    re-relayed. This remembers, per origin, the highest sequence number heard
    in the current epoch and a bitmap of which of the REPLAY_WINDOW numbers
    ending there have been heard (the IPsec/DTLS scheme).

    Only ever called after the AEAD tag verified: unauthenticated data must not
    touch this state. Clear frames are exempt on purpose -- a keyless attacker
    can mint any fresh seq there, so a window would add nothing, and a forged
    high seq would let him silence real clear traffic.

    Epochs move forward only under one key (mesh fix C guarantees no legitimate
    wrap-around, and a data-wiped phone comes back with a new node id), so an
    "older" epoch from a known origin has no honest cause and is rejected. The
    one honest cause, a lost counter file under a surviving node id, is closed
    on the sending side by regenerating the node id.

    Origins are kept in an LRU of MAX_REPLAY_ORIGINS; an evicted origin is
    simply re-learned.

    SURVIVING A RESTART OF THE RECEIVER. The window lives in memory, so on its
    own a restarted node would believe the first frame it hears from anyone,
    however old. `floors` (a PeerEpochStore) closes most of that: it remembers
    each origin's newest epoch ON DISK, written only when an origin's epoch
    advances -- once per peer restart, not per frame. A frame from an epoch
    below an origin's floor is rejected even after this node restarts. What
    remains open, and is stated rather than hidden: right after a restart, a
    recording from a peer's CURRENT epoch can be accepted once, until that
    peer's next genuine frame moves the window past it.
    """

    def __init__(self, window=REPLAY_WINDOW, max_origins=MAX_REPLAY_ORIGINS,
                 max_retired=MAX_RETIRED_EPOCHS, floors=None):
        self.floors = floors
        self.window = window
        self.max_origins = max_origins
        self.max_retired = max_retired
        self._mask = (1 << window) - 1
        self._origins = collections.OrderedDict()
        self._lock = threading.Lock()

    def __len__(self):
        return len(self._origins)

    @staticmethod
    def _fresh_state(epoch, seq):
        return {"epoch": epoch, "high": seq, "bitmap": 1,
                "old": collections.OrderedDict()}

    def check(self, origin, epoch, seq):
        """Record (origin, epoch, seq) and return a REPLAY_* verdict."""
        with self._lock:
            st = self._origins.get(origin)
            if st is None:
                floor = self.floors.get(origin) if self.floors is not None else None
                if floor is not None and epoch < floor:
                    return REPLAY_REJECT
                self._origins[origin] = self._fresh_state(epoch, seq)
                while len(self._origins) > self.max_origins:
                    self._origins.popitem(last=False)
                if self.floors is not None and (floor is None or epoch > floor):
                    self.floors.record(origin, epoch)
                return REPLAY_ACCEPT
            self._origins.move_to_end(origin)

            if epoch == st["epoch"]:
                high = st["high"]
                if seq > high:
                    shift = seq - high
                    if shift >= self.window:
                        st["bitmap"] = 1
                    else:
                        st["bitmap"] = ((st["bitmap"] << shift) | 1) & self._mask
                    st["high"] = seq
                    return REPLAY_ACCEPT
                back = high - seq
                if back >= self.window:
                    return REPLAY_REJECT
                bit = 1 << back
                if st["bitmap"] & bit:
                    return REPLAY_DUPLICATE
                st["bitmap"] |= bit
                return REPLAY_ACCEPT

            # Epochs are sixteen bits and never wrap under one key (the sender
            # stops at EPOCH_SPACE), so "newer" is plain comparison.
            if epoch > st["epoch"]:
                # A genuine restart: retire the epoch we were tracking.
                old = st["old"]
                old.pop(st["epoch"], None)
                old[st["epoch"]] = st["high"]
                while len(old) > self.max_retired:
                    old.popitem(last=False)
                old.pop(epoch, None)
                st["epoch"], st["high"], st["bitmap"] = epoch, seq, 1
                if self.floors is not None:
                    self.floors.record(origin, epoch)
                return REPLAY_ACCEPT
            if epoch in st["old"]:
                return REPLAY_REJECT
            return REPLAY_REJECT_UNKNOWN

    def forget(self, frame_id):
        """Clear the bit for (origin, epoch, seq), so the next copy reads as new.
        A no-op for a retired epoch, a seq below the window, or an unknown
        origin: the bench only exercises recent frames."""
        origin, epoch, seq = frame_id
        with self._lock:
            st = self._origins.get(origin)
            if st is None or st["epoch"] != epoch:
                return
            back = st["high"] - seq
            if 0 <= back < self.window:
                st["bitmap"] &= ~(1 << back)


class Mesh(object):
    """Wraps and unwraps frames, and hands out frame ids.

    wrap() runs on the CoT listener and beacon threads, unwrap() on the RNode
    serial read thread. Unlike reliable.py this one does NOT leave locking to
    the caller: sequence allocation is the critical section, and getting it
    wrong means reusing a nonce, which is too dangerous to make somebody else's
    responsibility.
    """

    def __init__(self, node_id, key, epoch=0, on_epoch_change=None,
                 seen=None, clock=time.monotonic, exhausted=None,
                 counter_reset=False, seen_clear=None, replay=None,
                 acks=True):
        if not HAVE_AEAD:
            raise MeshError(
                "no AEAD backend: the cryptography package is required "
                "(it ships with RNS on device; on a desktop use a venv that has it)")
        if len(key) != KEY_BYTES:
            raise MeshError("key must be %d bytes, got %d" % (KEY_BYTES, len(key)))
        self.origin = node_id_bytes(node_id)
        # False only for a node that never sends end-to-end acks (a tracker;
        # the bridge itself always acks). See EPOCH_NO_ACK.
        self._epoch_flag = 0 if acks else EPOCH_NO_ACK
        self._aead = AESCCM(key, tag_length=TAG_LEN)
        # The full counter; it is stopped before it outgrows the wire's 16 bits.
        self._counter = int(epoch)
        self._exhausted = exhausted
        if self._exhausted is None and self._counter >= EPOCH_SPACE:
            self._exhausted = EXHAUSTED_SPACE
        # A lost counter file under an unchanged key, reported once.
        self.counter_reset = bool(counter_reset)
        self._counter_reset_reported = False
        self._seq = 0
        self._on_epoch_change = on_epoch_change
        self._seq_lock = threading.Lock()
        # Authenticated (T_MESH) frames only. Nothing unauthenticated may ever
        # write here, or a keyless attacker could pre-claim a victim's upcoming
        # (origin, epoch, seq) or flush the cache to reopen replay.
        self.seen = seen if seen is not None else SeenCache(clock=clock)
        # Per-origin replay window, sealed frames only (see ReplayWindow).
        self.replay = replay if replay is not None else ReplayWindow()
        self.seen.on_forget = self.replay.forget
        # Unauthenticated (T_CLEAR) frames only; same defaults. See
        # _unwrap_clear for the one read-only look it takes at `seen`.
        self.seen_clear = (seen_clear if seen_clear is not None
                           else SeenCache(clock=clock))
        self._stats = collections.Counter()
        # Rejections since the last frame that verified. The cumulative
        # `unauthenticated` total cannot answer "is the key wrong RIGHT NOW":
        # a node that talked happily for an hour and then had its peer re-key
        # has a large accepted count that hides a total failure. This one
        # returns to zero the instant anything decrypts, so it describes the
        # present rather than the history.
        self._since_accept = 0
        # The version last heard from a peer that is not on ours, so a report
        # can name which build to update rather than only that something is off.
        self._peer_version = None
        # The frame format of that peer, when it is our protocol version on an
        # older envelope -- the one case the version number cannot describe.
        self._peer_format = None
        # Whether unencrypted frames (cot_codec.T_CLEAR) are accepted. Off by
        # default: a clear frame proves nothing about who sent it, so a node
        # that has not opted in treats them as foreign. A node set to send FM
        # unencrypted turns this on, since its peers will be doing the same.
        self.accept_clear = False

    # -- outbound -----------------------------------------------------------

    @property
    def _epoch(self):
        """The two bytes that go on the wire. The counter never reaches
        EPOCH_SPACE while transmitting, so this is the counter itself plus the
        EPOCH_NO_ACK flag."""
        return (self._counter & (EPOCH_SPACE - 1)) | self._epoch_flag

    def tx_stopped(self):
        """The status line explaining why this Mesh will not transmit, or None."""
        if self._exhausted == EXHAUSTED_SPACE:
            return STATUS_SPACE
        if self._exhausted == EXHAUSTED_PERSIST:
            return STATUS_PERSIST
        return None

    def next_frame_id(self):
        """Allocate the (epoch, seq) that makes this frame's nonce unique.

        Wrapping `seq` bumps the counter, which is the same thing a restart
        does, so the persisted value stays ahead of anything already used. At
        one frame a minute a wrap is about 45 days away; it is handled anyway
        because the alternative is silent nonce reuse.

        Raises MeshError once the counter space is used up or the counter could
        not be persisted: transmitting from here would risk repeating a nonce.
        """
        with self._seq_lock:
            if self._exhausted == EXHAUSTED_SPACE:
                raise MeshError(MSG_SPACE)
            if self._exhausted == EXHAUSTED_PERSIST:
                raise MeshError(MSG_PERSIST)
            # The counter is snapshotted BEFORE any bump: this frame belongs to
            # the generation it was allocated under, and the wrap takes effect
            # for the next one. Returning the incremented value instead would
            # spend the new generation's last sequence number before its first.
            counter, seq = self._counter, self._seq
            self._seq = (seq + 1) & 0xFFFF
            if self._seq == 0:
                self._counter = counter + 1
                if self._counter >= EPOCH_SPACE:
                    self._exhausted = EXHAUSTED_SPACE
                elif self._on_epoch_change is not None:
                    try:
                        stuck = self._on_epoch_change(self._counter)
                    except Exception:
                        stuck = False
                    if stuck is False:
                        self._exhausted = EXHAUSTED_PERSIST
            return (counter & (EPOCH_SPACE - 1)) | self._epoch_flag, seq

    def wrap(self, frame, hops=DEFAULT_HOPS, cost=0):
        """One complete inner frame -> one mesh frame ready for the radio.

        The inner frame is whatever cot_codec produced -- compact, zlib'd XML, a
        fragment, a beacon, a reliable wrapper, an ack. This layer is outermost
        and does not care which, so the entire existing frame vocabulary keeps
        working unchanged and every one of them gets encrypted.
        """
        if not frame:
            raise MeshError("cannot wrap an empty frame")
        epoch, seq = self.next_frame_id()
        header = (bytes([cot_codec.CTRL_MESH]) + self.origin
                  + struct.pack(">HH", epoch, seq)
                  + bytes([join_hops(hops, 0), min(max(int(cost), 0), 255),
                           short_id(self.origin)]))
        sealed = self._aead.encrypt(_nonce(header), bytes(frame), header)
        self._stats["wrapped"] += 1
        return header + sealed

    def forward(self, packet, cost=COST_UNKNOWN):
        """The same frame with one hop spent, ready to go out again.

        A relay does NOT re-wrap under its own identity. That would re-encrypt
        under this node's origin and sequence, erasing the sender the receiver
        needs and breaking the `(origin, epoch, seq)` identity every node's
        duplicate suppression is keyed on -- the frame would flood forever,
        once per relay. Instead it RE-SEALS: decrypt, lower `hops`, encrypt
        again under the SAME origin, epoch and seq. Because `hops` is part of
        both the nonce and the authenticated data, the result is a different
        nonce (no reuse) and a tag nobody without the key could have made, so
        an outsider can no longer rewrite the hop count.

        A consequence worth naming: the original sender hears its own frame
        come back, recognises its own origin and drops it. That is free passive
        acknowledgement -- proof the relay happened, at no airtime cost.

        A clear frame (T_CLEAR) has no tag to re-make, so only its hop count
        changes.

        Format 3: the re-seal also counts the hop as travelled, stamps THIS
        node as the relayer, and writes `cost` -- this node's own path cost back
        to the origin -- into the cost field.

        Returns None if there is nothing left to spend, or if a sealed frame
        does not verify under this key (it is not ours to pass on).
        """
        clear = is_clear(packet)
        if clear:
            if len(packet) < HEADER_LEN + 1:
                return None
        elif not is_mesh(packet) or len(packet) < HEADER_LEN + TAG_LEN + 1:
            return None
        hops, travelled = split_hops(packet[_HOPS_OFFSET])
        if hops <= 0:
            return None
        header = bytearray(packet[:HEADER_LEN])

        def respend(h):
            h[_HOPS_OFFSET] = join_hops(hops - 1, travelled + 1)
            h[_COST_OFFSET] = min(max(int(cost), 0), 255)
            h[_RELAYER_OFFSET] = short_id(self.origin)

        if clear:
            respend(header)
            self._stats["forwarded"] += 1
            return bytes(header) + bytes(packet[HEADER_LEN:])
        try:
            frame = self._aead.decrypt(_nonce(bytes(packet[:HEADER_LEN])),
                                       bytes(packet[HEADER_LEN:]),
                                       bytes(packet[:HEADER_LEN]))
        except InvalidTag:
            return None
        respend(header)
        header = bytes(header)
        self._stats["forwarded"] += 1
        return header + self._aead.encrypt(_nonce(header), frame, header)

    def to_clear(self, packet):
        """A sealed mesh frame -> the same frame unencrypted (T_CLEAR), for
        sending where the content must be readable by any listener.

        Same header (origin, epoch, seq, hops) with only the type changed, so
        duplicate suppression and relaying work exactly as for a sealed frame,
        and the plaintext in place of ciphertext+tag -- 4 bytes SHORTER, so
        anything sized for a sealed frame still fits. A frame that is already
        clear passes through. Returns None for anything that does not decrypt
        under this key (it is not ours to re-send in the clear).
        """
        if is_clear(packet):
            return bytes(packet)
        if not is_mesh(packet) or len(packet) < HEADER_LEN + TAG_LEN + 1:
            return None
        header = bytes(packet[:HEADER_LEN])
        try:
            frame = self._aead.decrypt(_nonce(header), bytes(packet[HEADER_LEN:]),
                                       header)
        except InvalidTag:
            return None
        self._stats["sent_clear"] += 1
        return bytes([cot_codec.CTRL_CLEAR]) + header[1:] + frame

    def overhead(self):
        """Bytes wrap() will add, so a caller can shrink the budget it hands to
        the encoder and keep a single-packet message single-packet. Mirrors
        cot_codec.reliable_overhead()."""
        return OVERHEAD

    # -- inbound ------------------------------------------------------------

    def unwrap(self, packet):
        """One received payload -> an Inbound, or None if it is not for us.

        Returns None -- never raises -- for anything unusable: a frame that is
        not ours, one that fails authentication, or one whose header is
        truncated. A radio hears noise, foreign networks and outright hostile
        traffic, and none of those should be able to interrupt reception.

        `duplicate` is set rather than swallowed because the caller may still
        want to act on a repeat: milestone 4 must acknowledge a duplicate (the
        sender repeating itself means our previous ack is what went missing),
        while a relay must not forward one.
        """
        try:
            if is_clear(packet):
                return self._unwrap_clear(packet)
            if not is_mesh(packet):
                # A frame carrying our envelope's TYPE but a different protocol
                # version is a peer running another build, and it deserves
                # saying so: bumping PROTOCOL_VERSION is exactly what makes a
                # half-finished rollout produce two radios that transmit
                # perfectly and ignore each other. Everything else -- noise,
                # other people's networks -- is genuinely foreign and boring.
                if packet and packet[0] in cot_codec.LEGACY_ENVELOPE_CTRLS:
                    # An older frame format: same protocol version, older envelope.
                    self._stats["wrong_version"] += 1
                    self._peer_version = cot_codec.PROTOCOL_VERSION
                    self._peer_format = cot_codec.LEGACY_FRAME_FORMAT
                elif packet and (packet[0] & 0x0F) == cot_codec.T_MESH:
                    self._stats["wrong_version"] += 1
                    self._peer_version = packet[0] >> 4
                    self._peer_format = None
                else:
                    self._stats["foreign"] += 1
                return None
            if len(packet) < HEADER_LEN + TAG_LEN + 1:
                self._stats["truncated"] += 1
                return None

            header = bytes(packet[:HEADER_LEN])
            origin = header[1:1 + ORIGIN_LEN]
            epoch, seq = struct.unpack(">HH", header[4:8])
            hops, travelled = split_hops(header[_HOPS_OFFSET])
            cost = header[_COST_OFFSET]
            relayer = header[_RELAYER_OFFSET]

            try:
                frame = self._aead.decrypt(_nonce(header), bytes(packet[HEADER_LEN:]),
                                           header)
            except InvalidTag:
                # Either a foreign network sharing the frequency, corruption the
                # radio's own CRC let through, or someone trying it on. All
                # three are the same non-event from here.
                self._stats["unauthenticated"] += 1
                self._since_accept += 1
                return None

            # Reset on ANY frame that verified, duplicates included: a duplicate
            # decrypted, so it proves the key is right, which is the only thing
            # this counter is measuring.
            self._since_accept = 0
            # Replay window first, and only now that the tag verified. A frame
            # behind the window or from a retired epoch is dropped outright; one
            # heard before is passed up as a duplicate (not None) because the
            # relay layer's passive cancellation and the ack-on-duplicate logic
            # depend on seeing it. Our own echoed frames are tracked like any
            # other origin and are within the window by construction.
            verdict = self.replay.check(bytes(origin), epoch, seq)
            if verdict == REPLAY_REJECT or verdict == REPLAY_REJECT_UNKNOWN:
                self._stats[verdict] += 1
                return None
            if verdict == REPLAY_DUPLICATE:
                self._stats["duplicate"] += 1
                return Inbound(origin, epoch, seq, hops, frame, True,
                               travelled, cost, relayer)
            fresh = self.seen.check((origin, epoch, seq))
            self._stats["unwrapped" if fresh else "duplicate"] += 1
            return Inbound(origin, epoch, seq, hops, frame, not fresh,
                           travelled, cost, relayer)
        except Exception:
            self._stats["error"] += 1
            return None

    def _unwrap_clear(self, packet):
        """unwrap() for an unencrypted frame: accepted only when this node has
        opted in (accept_clear); otherwise the same non-event as a foreign
        network's frame.

        Clear frames are deduplicated in their OWN cache (`seen_clear`) and
        never write to the sealed one: anyone can mint a clear frame with any
        (origin, epoch, seq), so sharing a cache let a keyless attacker either
        pre-claim a victim's upcoming sealed frame id (the real frame then read
        as a duplicate and was dropped) or flood 512 distinct clear frames to
        evict sealed entries and reopen short-horizon replay.

        One deliberate read-only look the other way: with fm_clear on and LoRa
        active, the same frame goes out sealed on LoRa and (stripped by
        to_clear, same header) clear on FM, and a dual-link receiver used to
        suppress the second copy through the shared cache. So after the clear
        frame passes its own cache, `seen.contains()` is asked whether the
        SEALED copy was already heard, and if so this one is marked duplicate.
        That is a membership test only; a clear frame can never write or
        pre-claim sealed state.

        Residual: if the clear copy arrives FIRST, the sealed copy is still
        delivered, so a dual-link clear net can occasionally deliver one frame
        twice. Accepted -- the alternative is the poisoning attack above.
        """
        if not self.accept_clear:
            self._stats["clear_ignored"] += 1
            return None
        if len(packet) < HEADER_LEN + 1:
            self._stats["truncated"] += 1
            return None
        header = bytes(packet[:HEADER_LEN])
        origin = header[1:1 + ORIGIN_LEN]
        epoch, seq = struct.unpack(">HH", header[4:8])
        hops, travelled = split_hops(header[_HOPS_OFFSET])
        frame_id = (origin, epoch, seq)
        fresh = self.seen_clear.check(frame_id)
        if fresh and self.seen.contains(frame_id):
            fresh = False
        self._stats["unwrapped_clear" if fresh else "duplicate"] += 1
        return Inbound(origin, epoch, seq, hops, bytes(packet[HEADER_LEN:]), not fresh,
                       travelled, header[_COST_OFFSET], header[_RELAYER_OFFSET])

    # -- reporting ----------------------------------------------------------

    def stats(self):
        out = dict(self._stats)
        out["seen"] = len(self.seen)
        out["seen_clear"] = len(self.seen_clear)
        out["replay_origins"] = len(self.replay)
        out["replayed"] = (self._stats.get("replayed", 0)
                           + self._stats.get("replayed_unknown_epoch", 0))
        out["epoch"] = self._epoch
        out["counter"] = self._counter
        out["nonce_counter"] = self._counter
        out["seq"] = self._seq
        stopped = self.tx_stopped()
        if stopped:
            out["tx_stopped"] = stopped
        if self.counter_reset and not self._counter_reset_reported:
            out["counter_reset"] = True
        out["since_accept"] = self._since_accept
        out["version"] = cot_codec.PROTOCOL_VERSION
        out["frame_format"] = FRAME_FORMAT
        if self._peer_version is not None:
            out["peer_version"] = self._peer_version
        if self._peer_format is not None:
            out["peer_frame_format"] = self._peer_format
        return out

    def summary_line(self):
        s = self._stats
        line = ("mesh: wrapped=%d unwrapped=%d duplicate=%d unauthenticated=%d "
                "foreign=%d epoch=%d"
                % (s.get("wrapped", 0), s.get("unwrapped", 0),
                   s.get("duplicate", 0), s.get("unauthenticated", 0),
                   s.get("foreign", 0), self._epoch))
        replayed = s.get("replayed", 0) + s.get("replayed_unknown_epoch", 0)
        if replayed:
            line += " replayed=%d" % replayed
        if s.get("sent_clear") or s.get("unwrapped_clear") or s.get("clear_ignored"):
            line += (" clear_sent=%d clear_heard=%d clear_ignored=%d"
                     % (s.get("sent_clear", 0), s.get("unwrapped_clear", 0),
                        s.get("clear_ignored", 0)))
        if s.get("wrong_version"):
            # Checked first: it is a strictly better explanation than the
            # passphrase one when both could apply, and the fix is different.
            if self._peer_format is not None:
                line += (" -- HEARD %d FRAMES IN FRAME FORMAT %d WHILE ON %d, "
                         "UPDATE THE OTHER NODES"
                         % (s["wrong_version"], self._peer_format, FRAME_FORMAT))
            else:
                line += (" -- HEARD %d FRAMES FROM PROTOCOL v%s WHILE ON v%d, "
                         "UPDATE THE OTHER NODES"
                         % (s["wrong_version"], self._peer_version,
                            cot_codec.PROTOCOL_VERSION))
        elif self._since_accept >= MISMATCH_THRESHOLD:
            line += (" -- NOTHING HAS DECRYPTED IN %d FRAMES, CHECK THE PASSPHRASE"
                     % self._since_accept)
        stopped = self.tx_stopped()
        if stopped:
            line += " -- " + stopped
        elif self._counter >= COUNTER_WARN_AT:
            line += " -- " + STATUS_COUNTER_LOW % (self._counter, EPOCH_SPACE)
        if self.counter_reset and not self._counter_reset_reported:
            self._counter_reset_reported = True
            line += " -- " + STATUS_COUNTER_RESET
        return line


def is_mesh(packet):
    return bool(packet) and packet[0] == cot_codec.CTRL_MESH


def is_clear(packet):
    return bool(packet) and packet[0] == cot_codec.CTRL_CLEAR


def is_raw_frame(packet):
    """Is this LoRa arrival a bare mesh frame rather than an RNS packet?

    Decided on the first byte alone, before anything is parsed. Every frame
    this mesh sends starts with CTRL_MESH (0xF6) or CTRL_CLEAR (0xFD) since
    frame format 3. Our own frames wrapped in RNS start with the RNS flags byte
    instead, 0x08 (HEADER_1, broadcast, PLAIN, DATA), so the two formats never
    collide. A foreign RNS packet whose flags happen to read one of these
    (IFAC + HEADER_2 + ...) is sent here and then fails the tag in unwrap(),
    the same non-event as noise.

    The previous frame format's envelope bytes (0xFE/0xFF) count as raw too.
    Not to accept them -- unwrap() refuses them -- but so they reach unwrap()
    at all: routed to RNS instead they would vanish, and a radio that missed
    the hard cut-over to format 3 would never be reported as needing an update.
    """
    return (is_mesh(packet) or is_clear(packet)
            or (bool(packet) and packet[0] in cot_codec.LEGACY_ENVELOPE_CTRLS))
