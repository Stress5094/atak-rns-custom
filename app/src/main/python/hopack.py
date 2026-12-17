"""M3 stage 1: hop-acknowledged flooding.

A flood that nobody checks loses a message the moment one hop fails, and
over ten hops that is most messages: at a 90% chance per hop, a single pass
gets through 35% of the time. Retrying from the source does not fix that --
every retry is another whole flood that fails the same way. The mesh10
simulation measured it: a coverage-gated flood without hop acknowledgement
reached the far end of a 10-hop chain 38% of the time; with it, 99.7%
(mesh10/docs/RESULTS.md, section 4).

So every node that transmits a RELIABLE frame -- the origin and every relay --
stays responsible for its own hop until it has evidence the frame moved on:

  * hearing ANY expected relayer put out its copy, or any copy that has
    travelled further than ours (the free acknowledgement: that transmission
    had to happen anyway), and
  * every DEPENDENT LEAF -- a neighbour only our copy can serve, which will
    not relay and so cannot be overheard -- either relaying after all or
    answering with a link ack (cot_codec.encode_link_ack). Another node's
    copy that merely could have reached the leaf does not count: it may have
    missed that one too.

Without that evidence it retransmits the identical packet, up to `attempts`
transmissions in all, then gives up. A receiver that already heard this
transmitter's copy recognises the repeat as a retransmission and, if it is
one the transmitter is waiting on, answers with a link ack rather than
relaying again (see the bridge's duplicate handling).

Reliable means one-shot traffic: chat, markers, drawings, routes, fragments
and end-to-end acks. Positions are not hop-acknowledged (a lost one is
replaced within the minute) and beacons and link acks are never relayed.

Deliberately free of RNS and Android imports, with the clock and randomness
injected, so the whole thing is testable on a desktop. Same shape as
reliable.py and relay.py.

IMPORTANT: the on-device interpreter is CPython 3.9 (see build.gradle.kts).
Keep this module 3.8-compatible like its neighbours.
"""

import collections
import random
import threading
import time

# Transmissions per hop, the first included. The mesh10 broadcast sweep:
# 2 attempts reached the far end of a 10-hop chain 90.7% of the time, 4
# reached 99.7%, at +29% airtime on the chain.
DEFAULT_ATTEMPTS = 4

# Each retry waits this much longer than the last.
DEFAULT_BACKOFF = 1.5

# Random spread added to every retry, so two transmitters that both missed
# their acknowledgement do not retransmit on top of each other.
DEFAULT_JITTER_S = 0.5

# Bound on frames tracked at once; the oldest is dropped beyond it.
DEFAULT_MAX_TRACKED = 64

Retransmit = collections.namedtuple("Retransmit", "frame_id packet link attempt")


# Slack on top of the computed hop wait. Was 0.5 s until the 2026-12-14
# three-node bench (laptop -> V4 tracker -> phone, all at high SNR): the
# tracker's relay reached the phone 2.50-7.94 s after the laptop's frame
# (median 3.49, n=50), against a wait of about 3 s, so 82 of 87 hop waits
# retransmitted on a clean channel. A strong-signal sender makes the relay sit
# out the whole window by design (relay.Gate._delay_for), the tie jitter
# rides on top, and the radio's own listen-before-talk adds the rest. 2.0 s
# covers the measured median and upper quartile; the backoff on later
# attempts covers the tail.
DEFAULT_MARGIN_S = 2.0


def ack_timeout_s(airtime_s, relay_window_s, link_latency_s=0.0,
                  margin_s=DEFAULT_MARGIN_S):
    """How long to wait for evidence the next hop moved a frame on.

    Two airtimes (ours, then theirs), the next node's relay delay window at
    its worst, the round trip to the radio on both ends, and a margin."""
    return (2.0 * airtime_s + relay_window_s + 2.0 * max(0.0, link_latency_s)
            + margin_s)


class _Wait(object):
    __slots__ = ("frame_id", "packet", "link", "travelled", "relayers",
                 "relays_ok", "leaves", "attempt", "timeout_s", "due")

    def done(self):
        return self.relays_ok and not self.leaves


class HopAck(object):
    """Tracks this node's own hop for every reliable frame it transmits.

    Thread safety: the bridge calls track() from the TX loop, heard() and
    link_ack() from the receive thread and due() from the TX loop, so every
    method takes the lock.
    """

    def __init__(self, attempts=DEFAULT_ATTEMPTS, backoff=DEFAULT_BACKOFF,
                 jitter_s=DEFAULT_JITTER_S, max_tracked=DEFAULT_MAX_TRACKED,
                 clock=time.monotonic, rng=random.random):
        self.attempts = attempts
        self.backoff = backoff
        self.jitter_s = jitter_s
        self.max_tracked = max_tracked
        self._clock = clock
        self._rng = rng
        self._waits = collections.OrderedDict()
        self._lock = threading.Lock()
        self.stats = collections.Counter()

    # -- starting and crediting --------------------------------------------

    def track(self, frame_id, packet, link, travelled, relayers, leaves,
              timeout_s, heard=None):
        """Start waiting on our hop of `frame_id`, just transmitted.

        `travelled` is the hops-travelled count in the copy we sent.
        `relayers` and `leaves` come from relay.expected_relayers and
        relay.dependent_leaves. `heard` is {node: (travelled, covers)} for
        copies already heard before ours went out -- a relay that waited out
        its delay window may already have its acknowledgement.

        A frame with nothing to wait for (no expected relayer, no dependent
        leaf) is not tracked: nobody could ever acknowledge it.
        Returns True if the frame is now being tracked.
        """
        relayers = set(relayers)
        leaves = set(leaves)
        if not relayers and not leaves:
            self.stats["nothing_to_wait_for"] += 1
            return False
        w = _Wait()
        w.frame_id = frame_id
        w.packet = packet
        w.link = link
        w.travelled = travelled
        w.relayers = relayers
        w.relays_ok = not relayers
        w.leaves = leaves
        w.attempt = 1
        w.timeout_s = timeout_s
        for node, (their_travelled, covers) in (heard or {}).items():
            self._credit(w, node, their_travelled, covers)
        if w.done():
            self.stats["acked_before_sent"] += 1
            return False
        w.due = self._clock() + timeout_s + self._rng() * self.jitter_s
        with self._lock:
            self._waits.pop(frame_id, None)
            self._waits[frame_id] = w
            while len(self._waits) > self.max_tracked:
                self._waits.popitem(last=False)
                self.stats["evicted"] += 1
        self.stats["tracked"] += 1
        return True

    @staticmethod
    def _credit(w, node, travelled, covers):
        # `covers` no longer clears a leaf. Until 2026-12-17 a copy from any
        # node whose neighbour set included the leaf did, on the assumption
        # that the leaf had heard that copy. The 45-minute soak (2026-12-15,
        # 30% receive loss on the laptop) lost messages exactly there: the
        # Pixel and the tracker both relayed, each saw the other's copy
        # "cover" the laptop, both stopped waiting, and the laptop had missed
        # both. A leaf is now cleared only by evidence from the leaf itself:
        # its link ack, or a copy it transmitted.
        if node in w.relayers or (travelled is not None and travelled > w.travelled):
            w.relays_ok = True
        w.leaves.discard(node)

    def heard(self, frame_id, node, travelled, covers=()):
        """A copy of `frame_id` transmitted by `node`, which had travelled
        `travelled` hops. `covers` is node's usable neighbour set; it is kept
        for the callers but no longer clears a dependent leaf (see _credit):
        only the leaf's own link ack or copy does. Returns True if that
        completed our hop."""
        with self._lock:
            w = self._waits.get(frame_id)
            if w is None:
                return False
            self._credit(w, node, travelled, covers)
            if w.done():
                del self._waits[frame_id]
                self.stats["acked"] += 1
                return True
        return False

    def link_ack(self, frame_id, node):
        """`node` answered our copy of `frame_id` with a link ack."""
        with self._lock:
            w = self._waits.get(frame_id)
            if w is None:
                return False
            w.leaves.discard(node)
            if node in w.relayers:
                w.relays_ok = True
            if w.done():
                del self._waits[frame_id]
                self.stats["acked"] += 1
                return True
        return False

    def busy(self, airtime_s):
        """The channel carried somebody else's frame for `airtime_s`: time
        the next hop could not have used, so every pending deadline moves out
        by that much (Meshtastic's ReliableRouter does the same)."""
        with self._lock:
            for w in self._waits.values():
                w.due += airtime_s

    def hold(self, seconds):
        """The link to our own radio was down for `seconds`: nothing we sent
        could have gone out and nothing we waited for could have been heard,
        so every pending deadline moves out by that much. Without this a
        phone whose Bluetooth/USB radio link dropped for ten seconds spent
        its retransmission attempts on sends the interface rejected
        (2026-12-17 four-node run: the Pixel's link dropped for 9 s and two
        of frame 457's four attempts went nowhere)."""
        if seconds <= 0:
            return
        with self._lock:
            for w in self._waits.values():
                w.due += seconds
        self.stats["held_s"] += seconds

    def cancel(self, frame_id):
        with self._lock:
            return self._waits.pop(frame_id, None) is not None

    def waiting_on(self, frame_id):
        with self._lock:
            return frame_id in self._waits

    # -- retransmitting -----------------------------------------------------

    def due(self):
        """Retransmissions whose moment has come, oldest first.

        Each one returned has been counted as sent and re-armed with a longer
        timeout. A frame that has used all its attempts is dropped and counted
        as `gave_up`: the hop failed and there is nothing more this node can do
        for it (the origin's end-to-end retry, where there is one, is next)."""
        now = self._clock()
        out = []
        with self._lock:
            for frame_id in list(self._waits.keys()):
                w = self._waits[frame_id]
                if now < w.due:
                    continue
                if w.attempt >= self.attempts:
                    del self._waits[frame_id]
                    self.stats["gave_up"] += 1
                    continue
                w.attempt += 1
                w.due = (now + w.timeout_s * (self.backoff ** (w.attempt - 1))
                         + self._rng() * self.jitter_s)
                out.append(Retransmit(frame_id, w.packet, w.link, w.attempt))
                self.stats["retransmitted"] += 1
        return out

    def __len__(self):
        with self._lock:
            return len(self._waits)

    def summary_line(self):
        st = self.stats
        return ("hop-ack: waiting=%d tracked=%d acked=%d retransmitted=%d "
                "gave_up=%d" % (len(self), st["tracked"], st["acked"],
                                st["retransmitted"], st["gave_up"]))
