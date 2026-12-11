"""A TAK server gateway: publish the mesh to a server, gate the reverse path.

An RNode node that can also reach a TAK server (FreeTAKServer, OpenTAKServer,
TAK Server) bridges the two:

  uplink   mesh frame  --cot_codec.decode-->  CoT XML  -->  server socket
  downlink server CoT  --split </event>----->  CoT XML  --cot_codec.encode-->  mesh

Uplink never transmits, so it cannot waste mesh airtime or create loops. The
downlink is the direction that matters, and it applies the project's existing
rules unchanged -- see docs/OPENTAK-INTEGRATION.md:

  1. type filter -- only what the mesh itself carries goes down: keepalives,
     chat receipts and null-island positions are dropped exactly as TxPolicy
     drops them for what RNodes send each other
  2. loop prevention -- an event whose uid came from the mesh is never
     re-injected into it
  3. the eligibility gate -- a frame over the link's airtime budget is refused
     with a reason, not truncated
  4. the duty budget -- the downlink draws the same token bucket as cross-link
     forwarding, so a burst of server CoT throttles instead of hogging the
     channel

The mesh side is injected (a `MeshLink` with `send` plus a received-frame
callback), so the same core runs over the laptop's RNode, the phone's RNode,
or a test double -- the same one-implementation-two-hosts pattern as
`esp_flash` and `provision`.
"""

import collections
import time
import xml.etree.ElementTree as ET

import cot_codec
import eligibility
import relay
import tx_policy


# ---------------------------------------------------------------------------
# CoT over TCP framing
# ---------------------------------------------------------------------------

def split_events(buf):
    """CoT XML events from a byte buffer, split on the closing `</event>`.

    CoT-over-TCP is back-to-back XML with no length prefix; the closing tag is
    the only unambiguous delimiter (events do not nest). Returns
    `(events, remainder)` where `remainder` is the partial event still
    buffered.
    """
    out = []
    while b"</event>" in buf:
        head, _, buf = buf.partition(b"</event>")
        event = head + b"</event>"
        if event.strip():
            out.append(event)
    return out, buf


# The most a partial event may hold. A real CoT event is a few kilobytes; one
# that has not closed after this many bytes is a broken or hostile peer, and
# keeping it would let anyone on the path of the plain-TCP port grow this
# process's memory without bound.
MAX_PARTIAL_EVENT = 256 * 1024


class ServerClosed(Exception):
    """The TAK server closed the connection (or it was never open)."""


class TakServer(object):
    """A CoT-over-TCP client: send and receive raw CoT XML events.

    `receive()` raises ServerClosed when the server hangs up. An empty read
    used to be taken as "no data", so a dead connection spun the loop at full
    CPU, never reconnected, and dropped every uplink frame while the console
    still said the gateway was running.
    """

    def __init__(self, host, port, tls=False, sock=None, connector=None):
        self.host = host
        self.port = port
        self.tls = tls
        self._sock = sock          # injected by tests
        self._connector = connector  # injected by tests: () -> socket
        self._rbuf = b""
        self.connected = sock is not None
        self.oversize_dropped = 0

    def connect(self):
        if self._sock is None:
            if self._connector is not None:
                self._sock = self._connector()
            else:
                import socket
                self._sock = socket.create_connection((self.host, self.port))
            if self.tls:
                import ssl
                ctx = ssl.create_default_context()
                self._sock = ctx.wrap_socket(self._sock,
                                             server_hostname=self.host)
        self._rbuf = b""
        self.connected = True
        return self._sock

    def close(self):
        sock, self._sock = self._sock, None
        self.connected = False
        self._rbuf = b""
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def send(self, xml):
        if isinstance(xml, str):
            xml = xml.encode("utf-8")
        if self._sock is None:
            raise ServerClosed("not connected")
        try:
            self._sock.sendall(xml)
        except OSError as e:
            self.close()
            raise ServerClosed(str(e))

    def receive(self):
        """Every complete CoT event that has arrived since the last call.

        Raises ServerClosed when the connection is gone; the caller reconnects
        (see run_downlink)."""
        if self._sock is None:
            raise ServerClosed("not connected")
        try:
            data = self._sock.recv(65536)
        except OSError as e:
            self.close()
            raise ServerClosed(str(e))
        if not data:
            self.close()
            raise ServerClosed("the server closed the connection")
        events, self._rbuf = split_events(self._rbuf + data)
        if len(self._rbuf) > MAX_PARTIAL_EVENT:
            self._rbuf = b""
            self.oversize_dropped += 1
        return events


# ---------------------------------------------------------------------------
# The downlink gate
# ---------------------------------------------------------------------------

Decision = collections.namedtuple("Decision", "ok reason")


class DownlinkGate(object):
    """May a CoT event from the server go onto the mesh?

    The reverse direction must not let a busy TAK server saturate a LoRa
    channel, so it applies the project's existing rules, in order: loop
    prevention, the eligibility gate, then the duty budget. A refused frame
    costs nothing -- the budget is charged only once everything else has
    passed.
    """

    def __init__(self, gate, budget, link, seen=None):
        self.gate = gate            # eligibility.Gate for the mesh link
        self.budget = budget        # relay.RelayBudget (airtime, seconds)
        self.link = link            # airtime model: frame_s(n)
        self.seen = seen if seen is not None else set()
        self.stats = collections.Counter()

    def decide(self, uid, kind, frame_len):
        """(Decision, frame_len) for an event with this uid and frame.

        `kind` is the frame type nibble and `frame_len` the sealed frame
        length; the airtime is `link.frame_s(frame_len)`.
        """
        if uid and uid in self.seen:
            self.stats["refused/loop"] += 1
            return Decision(False, "originated on the mesh")
        allowed = self.gate.allows(kind, frame_len)
        if not allowed.ok:
            self.stats["refused/" + allowed.reason.split(",")[0]] += 1
            return Decision(False, allowed.reason)
        if not self.budget.charge(self.link.frame_s(frame_len)):
            self.stats["refused/over budget"] += 1
            return Decision(False, "over the downlink budget")
        self.stats["admitted"] += 1
        return Decision(True, "")


# ---------------------------------------------------------------------------
# The gateway
# ---------------------------------------------------------------------------

class MeshLink(object):
    """The RNode side, injected so the core runs anywhere and tests without RNS.

    A real implementation sends through the app's RNode; a test double records
    what it was asked to send.
    """

    def send(self, frame):
        raise NotImplementedError


class RnsMeshLink(MeshLink):
    """The real mesh side: wraps/unwraps with `mesh.Mesh`, over an injected RNS
    transport.

    `mesh` is a `mesh.Mesh` already built from the passphrase-derived key and
    the node id. `transport` is the RNS send/receive side (a `RnsTransport` or
    a test double): it calls `transport.send(sealed)` and the caller feeds each
    received payload to `on_packet`. The wire format -- the mesh envelope,
    self-echo and duplicate suppression -- is exactly what every other node
    uses, because it is the same `mesh.Mesh` code.
    """

    def __init__(self, mesh, transport, on_frame=None, on_peer=None):
        self.mesh = mesh
        self.transport = transport
        self.on_frame = on_frame
        self.on_peer = on_peer
        self.uplink_errors = 0

    def send(self, frame, hops=None):
        """Wrap and transmit one inner frame.

        `hops` overrides the mesh envelope's default budget; a beacon uses
        relay.HOPS_BEACON (zero) so it is never relayed -- it is a link probe,
        not traffic.
        """
        sealed = (self.mesh.wrap(frame) if hops is None
                  else self.mesh.wrap(frame, hops))
        self.transport.send(sealed)

    def on_packet(self, sealed):
        """A received payload -> the inner frame, or None if it is not for us.

        Returns the frame so a caller can see what was delivered; the three
        drops (foreign/noise, our own echo, duplicate) all return None and are
        the same non-event on a shared frequency.
        """
        inbound = self.mesh.unwrap(sealed)
        if inbound is None:
            return None
        if inbound.origin == self.mesh.origin:
            return None            # our own frame, heard relayed back
        if inbound.duplicate:
            return None            # already circulating
        # The peer table first, and whatever the uplink does: it describes the
        # mesh, which is still there when the TAK server is not.
        if self.on_peer is not None:
            # The peer bookkeeping wants the signal reading the transport
            # captured for THIS frame, before the RNode cleared it.
            self.on_peer(inbound, getattr(self.transport, "last_rssi", None),
                         getattr(self.transport, "last_snr", None))
        if self.on_frame is not None:
            try:
                self.on_frame(inbound.frame)
            except Exception:
                self.uplink_errors += 1
        return inbound.frame


class Gateway(object):
    """Mesh <-> TAK server: one direction free, the other gated."""

    def __init__(self, server, mesh, downlink):
        self.server = server
        self.mesh = mesh
        self.downlink = downlink
        self.stats = collections.Counter()

    def on_mesh_frame(self, frame):
        """Uplink: a frame from the mesh becomes CoT XML and goes to the server.

        Also records the event's uid so it can never be sent back down. Frames
        that are not CoT (beacons, acks, fragments, reliable wrappers) are
        skipped -- the mesh carries far more than CoT, and the codec refuses
        them the same way it refuses anything it does not understand.
        """
        if not frame:
            return None
        try:
            xml = cot_codec.decode(frame)
        except cot_codec.CotCodecError:
            return None            # beacon / ack / fragment, not CoT
        uid = _event_uid(xml)
        if uid:
            self.downlink.seen.add(uid)
        try:
            self.server.send(xml)
        except ServerClosed:
            # Dropped, not queued: a position is stale by the time a server
            # comes back, and the next one supersedes it. Counted, so the
            # loss is visible rather than silent.
            self.stats["uplink_dropped"] += 1
            return uid
        self.stats["uplink_sent"] += 1
        return uid

    def on_server_event(self, xml):
        """Downlink: CoT XML from the server is encoded, gated, then sent.

        Returns the Decision so a caller can log the refusal; an admitted
        event is already on the mesh.
        """
        if isinstance(xml, str):
            xml = xml.encode("utf-8")
        refusal = _mesh_refusal(xml)
        if refusal is not None:
            return Decision(False, refusal)
        uid = _event_uid(xml)
        try:
            frame = cot_codec.encode(xml)
        except cot_codec.CotCodecError as e:
            return Decision(False, "not encodable: %s" % e)
        kind = frame[0] & 0x0F if frame else cot_codec.T_COMPACT
        decision = self.downlink.decide(uid, kind, len(frame))
        if decision.ok:
            self.mesh.send(frame)
        return decision


def _mesh_refusal(xml):
    """Why a CoT event from the server must not go onto the mesh, or None.

    The downlink carries only what the mesh itself carries: the same drops
    TxPolicy applies to what RNodes send each other -- keepalives, chat
    receipts and null-island positions -- are applied here, so a TAK server
    cannot push onto the mesh anything the mesh would never have carried.
    """
    try:
        summary = cot_codec.summarize(xml)
    except cot_codec.CotCodecError:
        return "unparseable"
    if (summary.uid == tx_policy.KEEPALIVE_UID
            or summary.type == tx_policy.KEEPALIVE_TYPE):
        return "keepalive"
    if summary.type in tx_policy.CHAT_RECEIPT_TYPES:
        return "chat receipt"
    if tx_policy.is_null_island(summary.lat, summary.lon):
        return "null island position"
    return None


def _event_uid(xml):
    """The uid attribute of a CoT event, or "". Never raises on bad XML."""
    try:
        if isinstance(xml, bytes):
            root = ET.fromstring(xml)
        else:
            root = ET.fromstring(xml.encode("utf-8"))
        return root.get("uid") or ""
    except ET.ParseError:
        return ""


# ---------------------------------------------------------------------------
# The downlink loop, with reconnection
# ---------------------------------------------------------------------------

RECONNECT_MIN_S = 2.0
RECONNECT_MAX_S = 60.0


def run_downlink(gateway, hello=None, log=print, sleep=time.sleep,
                 should_stop=lambda: False, on_state=None):
    """Read server events forever, gating each onto the mesh; reconnect with
    exponential backoff (RECONNECT_MIN_S doubling to RECONNECT_MAX_S) when the
    server goes away. `hello` is re-sent after every reconnect. `on_state` is
    told True/False as the connection comes and goes, for a status display.
    Returns when `should_stop()` is true.
    """
    server = gateway.server
    backoff = RECONNECT_MIN_S
    if on_state is not None:
        on_state(server.connected)
    while not should_stop():
        if not server.connected:
            try:
                server.connect()
                if hello is not None:
                    server.send(hello)
            except (OSError, ServerClosed) as e:
                log("TAK server unreachable (%s); retrying in %ds"
                    % (e, int(backoff)))
                server.close()
                sleep(backoff)
                backoff = min(backoff * 2, RECONNECT_MAX_S)
                continue
            log("TAK server connected")
            if on_state is not None:
                on_state(True)
        try:
            events = server.receive()
        except ServerClosed as e:
            # Waited out like a refused connect. A server that accepts and
            # hangs up at once (wrong port, client limit, TLS-only) would
            # otherwise be reconnected to as fast as the loop can run.
            log("TAK server disconnected (%s); reconnecting in %ds"
                % (e, int(backoff)))
            if on_state is not None:
                on_state(False)
            sleep(backoff)
            backoff = min(backoff * 2, RECONNECT_MAX_S)
            continue
        if events:
            # Only a connection that has carried traffic earns a fast
            # reconnect next time.
            backoff = RECONNECT_MIN_S
        for event in events:
            decision = gateway.on_server_event(event)
            if not decision.ok:
                log("downlink refused: %s" % decision.reason)
