"""The RNS/RNode half of the TAK gateway, and the runnable entry point.

`tak_gateway.py` is the pure, tested core (framing, the downlink gate, the two
directions). This module is the device half:

- `build_mesh` is pure and tested: it builds the `mesh.Mesh` that owns the
  passphrase-derived key, with the transmit epoch persisted so a restart cannot
  reuse a nonce.
- `RnsTransport` is the Reticulum + RNodeInterface + Destination that actually
  touches the radio. It needs the Reticulum package (it ships on the phone via
  Chaquopy and is not in the desktop test venv), so it is bench-tested, not
  unit-tested -- the construction mirrors rns_bridge's, which is the path
  proven on hardware.
- `serve` wires the two halves together and runs the loop.
"""

import argparse
import hashlib
import os
import threading
import time
import xml.etree.ElementTree as ET

import cot_codec
import mesh
import mesh_view
import peers
import relay
import tak_gateway

# The mesh's shared broadcast namespace, exactly as the phones and trackers use
# it. PLAIN because all confidentiality lives in the mesh envelope on top.
APP_NAME = "atakrns"
ASPECTS = ("cot", "broadcast")


def _read_id_map(path):
    import json
    try:
        with open(path) as f:
            data = json.load(f)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_id_map(path, ids):
    import json
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(ids, f)
    os.replace(tmp, path)


def resolve_node_id(given, epoch_path, counter_reset, log=print):
    """The node id to transmit under, given the one asked for.

    Peers remember each origin's newest epoch (mesh.PeerEpochStore) and
    refuse anything older, so a gateway whose epoch file was lost must not
    come back under the same id at epoch 0: every phone and tracker that had
    heard it would refuse it for good. The phone avoids this by taking a new
    node id (rns_bridge._build_mesh); the gateway is told its id, so it keeps
    a map beside the epoch file, `given id -> id in use`:

    * first run (no map): the given id, recorded
    * the epoch file is missing or unreadable but the map is there: a fresh
      random id, recorded and announced
    * otherwise: whatever the map says for the given id
    """
    id_path = epoch_path + ".node_id"
    first_run = not os.path.exists(id_path)
    ids = _read_id_map(id_path)
    active = ids.get(given, given)
    if counter_reset and not first_run:
        active = os.urandom(3).hex()
        log("WARNING: the gateway's transmit counter (%s) was lost. Peers would "
            "refuse node id %s from epoch 0, so this gateway now transmits as "
            "%s." % (epoch_path, ids.get(given, given), active))
    elif counter_reset and first_run:
        log("Starting a new transmit counter for node id %s. If that id has "
            "run before on another machine, peers will refuse it: give this "
            "gateway a new --node-id, or copy %s and %s across with it."
            % (given, epoch_path, id_path))
    ids[given] = active
    try:
        _write_id_map(id_path, ids)
    except OSError as e:
        log("could not record the node id map at %s: %s" % (id_path, e))
    return active


def build_mesh(passphrase, node_id, epoch_path=None, log=print):
    """A `mesh.Mesh` from a passphrase and a 6-hex node id.

    With an `epoch_path` the transmit counter is persisted (load_epoch /
    save_epoch) so a restart cannot reuse a nonce; without one it starts fresh,
    which is only right for a throwaway identity. The counter is keyed on the
    passphrase's fingerprint, so going passphrase A -> B -> A continues A's
    count rather than restarting it. A lost counter file changes the node id
    (resolve_node_id), and peers' epochs are remembered across restarts.
    """
    key = mesh.derive_key(passphrase)
    if epoch_path is None:
        return mesh.Mesh(node_id, key)
    fp = mesh.key_fingerprint(key)
    claim = mesh.load_epoch(epoch_path, fp=fp)
    node_id = resolve_node_id(node_id, epoch_path, claim.counter_reset, log=log)
    replay = mesh.ReplayWindow(
        floors=mesh.PeerEpochStore(fp, path=epoch_path + ".peers"))
    return mesh.Mesh(node_id, key, epoch=claim.counter,
                     exhausted=claim.exhausted,
                     counter_reset=claim.counter_reset,
                     on_epoch_change=lambda c: mesh.save_epoch(c, fp=fp,
                                                               path=epoch_path),
                     replay=replay)


class RnsTransport(object):
    """RNS + RNode: send sealed frames, deliver received ones to a callback.

    One method (`send`) out, one callback in (`on_sealed`). Everything else is
    Reticulum's own. The radio settings must match the mesh's, or nothing
    decrypts -- the same rule as every node.
    """

    def __init__(self, port, frequency_hz, bandwidth_hz, txpower_dbm,
                 spreading_factor, coding_rate, on_sealed=None):
        import RNS                                            # device-only
        from RNS.Interfaces.Interface import Interface
        from RNS.Interfaces.RNodeInterface import RNodeInterface

        self.on_sealed = on_sealed
        self.last_rssi = None
        self.last_snr = None
        RNS.Reticulum()
        config = {
            "name": "tak-gateway",
            "port": port,
            "frequency": str(frequency_hz),
            "bandwidth": str(bandwidth_hz),
            "txpower": str(txpower_dbm),
            "spreadingfactor": str(spreading_factor),
            "codingrate": str(coding_rate),
        }
        self._iface = RNodeInterface(RNS.Transport, config)
        # Building the interface by hand bypasses Reticulum's config-file
        # interface_post_init(), which is what normally sets these. Without
        # them OUTBOUND silently skips the interface (OUT defaults False) and
        # the inbound path crashes on the unset ifac_size. The full list is
        # what rns_bridge sets, one-for-one.
        self._iface.OUT = True
        self._iface.IN = True
        self._iface.mode = Interface.MODE_FULL
        self._iface.ifac_size = RNodeInterface.DEFAULT_IFAC_SIZE
        RNS.Transport.add_interface(self._iface)
        self._iface.final_init()
        self._dest = RNS.Destination(None, RNS.Destination.IN,
                                     RNS.Destination.PLAIN, APP_NAME, *ASPECTS)
        self._dest.set_packet_callback(self._on_packet)

    @property
    def online(self):
        return bool(getattr(self, "_iface", None)
                    and getattr(self._iface, "online", False))

    def send(self, sealed):
        import RNS                                            # device-only
        RNS.Packet(self._dest, sealed).send()

    def _on_packet(self, data, packet):
        # The RNode clears its signal stats the moment this callback returns,
        # so this is the only moment the current frame's reading exists. Filed
        # with THIS frame, never with the one after it.
        self.last_rssi = getattr(self._iface, "r_stat_rssi", None)
        self.last_snr = getattr(self._iface, "r_stat_snr", None)
        if self.on_sealed is not None:
            self.on_sealed(data)


def _hello(node_id):
    """The CoT client hello that identifies the gateway to a TAK server.

    A TAK server only treats a connection as a client once it has sent a
    t-x-c-t identity event, so this is what makes the gateway show up (and
    receive relayed CoT) rather than sit there as an anonymous socket.
    """
    root = ET.Element("event", {
        "version": "2.0", "uid": "GATEWAY-%s" % node_id, "type": "t-x-c-t",
        "time": "1970-01-01T00:00:00Z", "start": "1970-01-01T00:00:00Z",
        "stale": "1971-01-01T00:00:00Z", "how": "h-g-i-g-o",
    })
    d = ET.SubElement(root, "detail")
    ET.SubElement(d, "__group", {"name": "Cyan", "role": "Team Member"})
    ET.SubElement(d, "contact", {"callsign": "GATEWAY"})
    return ET.tostring(root, encoding="utf-8")


# The peer table's windows, matched to the mesh's beacon interval (peers.py
# explains why: a refresh window shorter than the connected one drops a quiet
# node out of every list on a cycle).
BEACON_INTERVAL_S = 60.0
PEER_CONNECTED_S = BEACON_INTERVAL_S * 3.0
PEER_FORGET_S = 600.0


def _hops_for(frame):
    """The hop budget the sender stamped, read off the frame type.

    The same mapping rns_bridge._hops_for uses: a relay spends one hop per
    transmission, so a frame still carrying its full budget came first-hand.
    """
    kind = frame[0] & 0x0F
    if kind == cot_codec.T_BEACON:
        return relay.HOPS_BEACON
    if kind in (cot_codec.T_ACK, cot_codec.T_PARTIAL):
        return relay.HOPS_ONESHOT
    if kind in cot_codec.COMPACT_KINDS:
        return relay.HOPS_POSITION
    return relay.HOPS_ONESHOT


def _note_beacon(peer_table, node_hex, frame):
    """A beacon carries the sender's name, callsign and neighbour digest on top
    of the frame-level sighting note_frame already recorded."""
    try:
        b = cot_codec.decode_beacon(frame)
        peer_table.note_beacon(node_hex, seq=b.seq, name=b.name,
                               callsign=b.callsign, digest=b.digest)
    except Exception:
        pass


def _write_mesh_status(path, me, peer_table, server_connected=None,
                       now=None):
    """The Mesh-tab picture (mesh_view.build) as JSON, written atomically.

    Stamped with `updated` (wall-clock seconds), so a reader can tell a live
    picture from one a crashed gateway left behind, and with the TAK server
    connection state."""
    import json
    view = mesh_view.build(me, peer_table.snapshot(),
                           connected_s=PEER_CONNECTED_S,
                           beacon_interval_s=BEACON_INTERVAL_S,
                           probable=peer_table.probable_pairs())
    view["updated"] = time.time() if now is None else now
    if server_connected is not None:
        view["server_connected"] = bool(server_connected)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(view, f)
    os.replace(tmp, path)


# The gateway's own beacon: without it the gateway is a pure listener, so every
# other node's Mesh tab shows nobody even while the gateway is hearing them.
# The slot grid is the app's (rns_bridge._beacon_slot_offset): quantised 2.5 s
# slots, re-drawn per cycle from a hash of the node id, so two nodes either
# share a slot for one cycle or are a whole slot apart -- never the permanent
# mutual blackout a fixed per-node slot can produce.
GATEWAY_NAME = "GATEWAY"
GATEWAY_CALLSIGN = "GATEWAY"
BEACON_SLOT_S = 2.5


def _beacon_slot(node_id, cycle, interval):
    """This node's offset (seconds past the cycle start) for one cycle."""
    slots = max(1, int(interval // BEACON_SLOT_S))
    digest = hashlib.sha256(
        ("%s:%d" % (node_id, cycle)).encode("ascii")).digest()
    return (int.from_bytes(digest[:4], "big") % slots) * BEACON_SLOT_S


def _next_beacon_at(node_id, interval, now):
    """The next wall-clock slot after `now`, on the shared grid."""
    cycle = int(now // interval)
    for c in (cycle, cycle + 1):
        due = c * interval + _beacon_slot(node_id, c, interval)
        if due > now:
            return due
    return (cycle + 2) * interval


def _beacon_loop(node_id, interval, send, online):
    """Beacon like a phone does, so every other node can list the gateway.

    The first frame goes out as soon as the radio is up (otherwise a fresh
    start would be invisible for a whole cycle); after that it follows the
    slotted grid. A failed send is logged and simply retried at the next slot.
    """
    seq = 0
    first = True
    while True:
        if first or not online():
            time.sleep(2.0)
            if not online():
                continue
        else:
            now = time.time()
            time.sleep(max(0.5, _next_beacon_at(node_id, interval, now) - now))
            if not online():
                continue
        first = False
        seq += 1
        try:
            send(cot_codec.encode_beacon(
                node_id, seq, callsign=GATEWAY_CALLSIGN, name=GATEWAY_NAME))
            print("gateway beacon sent (seq=%d)" % seq, flush=True)
        except Exception as e:
            print("gateway beacon failed: %s" % e, flush=True)


def serve(host, port, tls, passphrase, node_id, rnode_port, frequency_hz,
          bandwidth_hz, txpower_dbm, spreading_factor, coding_rate,
          epoch_path, duty, duty_link, on_frame=None, mesh_status_path=None,
          beacon_s=BEACON_INTERVAL_S):
    """Wire the two halves together and return the running gateway.

    `duty_link` is the airtime model for the mesh link (airtime.lora), reused
    for the eligibility gate and the budget charge. The caller owns the loop:
    `for event in gateway.server.receive(): gateway.on_server_event(event)`.
    """
    import airtime
    import eligibility

    # Built first: a lost transmit counter changes the node id this gateway
    # transmits under (resolve_node_id), and the hello, beacons and Mesh-tab
    # picture must all carry the id actually in use.
    gw_mesh = build_mesh(passphrase, node_id, epoch_path=epoch_path,
                         log=lambda m: print(m, flush=True))
    node_id = mesh.node_id_hex(gw_mesh.origin)

    server = tak_gateway.TakServer(host, port, tls=tls)
    try:
        server.connect()
        server.send(_hello(node_id))
    except (OSError, tak_gateway.ServerClosed) as e:
        # Not fatal: the mesh side still runs (peers, beacons, the Mesh tab)
        # and run_downlink keeps trying the server.
        server.close()
        print("TAK server unreachable at start (%s); will retry" % e, flush=True)

    downlink = tak_gateway.DownlinkGate(
        eligibility.lora_gate(duty_link),
        relay.RelayBudget.from_duty(duty),
        duty_link,
    )

    peer_table = peers.PeerTable(connected_s=PEER_CONNECTED_S,
                                 forget_s=PEER_FORGET_S)

    def _on_peer(inbound, rssi, snr):
        node_hex = mesh.node_id_hex(inbound.origin)
        budget = _hops_for(inbound.frame)
        peer_table.note_frame(
            node_hex, rssi=rssi, snr=snr, seq=inbound.seq,
            direct=inbound.hops >= budget,
            hops_away=max(1, budget - inbound.hops + 1),
            epoch=inbound.epoch, link="lora", radio="rnode")
        if inbound.frame and (inbound.frame[0] & 0x0F) == cot_codec.T_BEACON:
            _note_beacon(peer_table, node_hex, inbound.frame)

    transport = RnsTransport(rnode_port, frequency_hz, bandwidth_hz,
                             txpower_dbm, spreading_factor, coding_rate)
    rns_link = tak_gateway.RnsMeshLink(
        gw_mesh, transport,
        on_peer=_on_peer)
    gateway = tak_gateway.Gateway(server, rns_link, downlink)
    gateway.node_id = node_id

    # The two callbacks close the loop: radio -> mesh link -> gateway (uplink),
    # and the mesh link's on_frame -> gateway.on_mesh_frame (already the
    # default the Gateway calls). on_frame here is a hook for tests/logging.
    rns_link.on_frame = on_frame or gateway.on_mesh_frame
    transport.on_sealed = rns_link.on_packet

    if beacon_s and beacon_s > 0:
        threading.Thread(
            target=_beacon_loop,
            args=(node_id, float(beacon_s),
                  lambda frame: rns_link.send(frame, relay.HOPS_BEACON),
                  lambda: transport.online),
            name="gateway-beacon", daemon=True).start()

    if mesh_status_path:
        me = {"node_id": node_id, "name": GATEWAY_NAME, "callsign": GATEWAY_CALLSIGN,
              "radios": ["rnode"]}

        def _status_loop():
            while True:
                try:
                    _write_mesh_status(mesh_status_path, me, peer_table,
                                       server_connected=server.connected)
                except Exception:
                    pass
                time.sleep(2.0)

        threading.Thread(target=_status_loop, name="mesh-status",
                         daemon=True).start()
    return gateway


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="tak_gateway.py",
        description="Bridge the RNode mesh to a TAK server (see docs/OPENTAK-INTEGRATION.md).")
    ap.add_argument("--host", required=True, help="TAK server host")
    ap.add_argument("--port", type=int, default=8087, help="TAK server CoT port")
    ap.add_argument("--tls", action="store_true", help="TLS to the server")
    ap.add_argument("--passphrase", default=os.environ.get("RTAK_PASSPHRASE", ""),
                    help="the mesh passphrase (kept here; never sent anywhere; "
                         "defaults to $RTAK_PASSPHRASE)")
    ap.add_argument("--node-id", required=True, help="6-hex node id for the gateway")
    ap.add_argument("--rnode-port", default="/dev/ttyUSB0",
                    help="the RNode's serial port")
    ap.add_argument("--frequency-hz", type=int, required=True)
    ap.add_argument("--bandwidth-hz", type=int, required=True)
    ap.add_argument("--txpower-dbm", type=int, required=True)
    ap.add_argument("--spreading-factor", type=int, required=True)
    ap.add_argument("--coding-rate", type=int, required=True)
    ap.add_argument("--epoch-path", default=os.path.expanduser("~/.atakrns_mesh_epoch"))
    ap.add_argument("--duty", type=float, default=0.05,
                    help="share of the channel the downlink may spend (default 5%%)")
    ap.add_argument("--mesh-status", default=None,
                    help="write the live mesh view (like the app's Mesh tab) to this path")
    ap.add_argument("--beacon-s", type=float, default=BEACON_INTERVAL_S,
                    help="seconds between the gateway's own beacons (0 disables; "
                         "default %(default)s)")
    a = ap.parse_args(argv)

    if not a.passphrase:
        ap.error("--passphrase is required (or set $RTAK_PASSPHRASE)")

    import airtime
    # The duty budget and the eligibility gate are both in seconds of airtime,
    # so they need the radio's real rate. A fixed 3125 bps let the "5%" budget
    # spend about half the channel at SF12.
    link = airtime.lora(lambda: 0, fallback_bps=airtime.lora_bitrate_bps(
        a.spreading_factor, a.bandwidth_hz, a.coding_rate))
    gateway = serve(a.host, a.port, a.tls, a.passphrase, a.node_id,
                    a.rnode_port, a.frequency_hz, a.bandwidth_hz, a.txpower_dbm,
                    a.spreading_factor, a.coding_rate, a.epoch_path, a.duty, link,
                    mesh_status_path=a.mesh_status, beacon_s=a.beacon_s)

    print("tak gateway up: mesh <-> %s:%d (uplink free, downlink %d%% duty)"
          % (a.host, a.port, a.duty * 100), flush=True)
    try:
        tak_gateway.run_downlink(
            gateway, hello=_hello(gateway.node_id),
            log=lambda m: print(m, flush=True))
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
