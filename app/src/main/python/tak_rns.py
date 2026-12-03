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
import os
import xml.etree.ElementTree as ET

import mesh
import tak_gateway

# The mesh's shared broadcast namespace, exactly as the phones and trackers use
# it. PLAIN because all confidentiality lives in the mesh envelope on top.
APP_NAME = "atakrns"
ASPECTS = ("cot", "broadcast")


def build_mesh(passphrase, node_id, epoch_path=None):
    """A `mesh.Mesh` from a passphrase and a 6-hex node id.

    With an `epoch_path` the transmit counter is persisted (load_epoch /
    save_epoch) so a restart cannot reuse a nonce; without one it starts fresh,
    which is only right for a throwaway identity. The counter is keyed on the
    passphrase's fingerprint, so going passphrase A -> B -> A continues A's
    count rather than restarting it.
    """
    key = mesh.derive_key(passphrase)
    if epoch_path is None:
        return mesh.Mesh(node_id, key)
    fp = mesh.key_fingerprint(key)
    claim = mesh.load_epoch(epoch_path, fp=fp)
    return mesh.Mesh(node_id, key, epoch=claim.counter,
                     exhausted=claim.exhausted,
                     counter_reset=claim.counter_reset,
                     on_epoch_change=lambda c: mesh.save_epoch(c, fp=fp,
                                                               path=epoch_path))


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


def serve(host, port, tls, passphrase, node_id, rnode_port, frequency_hz,
          bandwidth_hz, txpower_dbm, spreading_factor, coding_rate,
          epoch_path, duty, duty_link, on_frame=None):
    """Wire the two halves together and return the running gateway.

    `duty_link` is the airtime model for the mesh link (airtime.lora), reused
    for the eligibility gate and the budget charge. The caller owns the loop:
    `for event in gateway.server.receive(): gateway.on_server_event(event)`.
    """
    import airtime
    import eligibility
    import relay

    server = tak_gateway.TakServer(host, port, tls=tls)
    server.connect()
    server.send(_hello(node_id))

    downlink = tak_gateway.DownlinkGate(
        eligibility.lora_gate(duty_link),
        relay.RelayBudget.from_duty(duty),
        duty_link,
    )

    transport = RnsTransport(rnode_port, frequency_hz, bandwidth_hz,
                             txpower_dbm, spreading_factor, coding_rate)
    rns_link = tak_gateway.RnsMeshLink(
        build_mesh(passphrase, node_id, epoch_path=epoch_path), transport)
    gateway = tak_gateway.Gateway(server, rns_link, downlink)

    # The two callbacks close the loop: radio -> mesh link -> gateway (uplink),
    # and the mesh link's on_frame -> gateway.on_mesh_frame (already the
    # default the Gateway calls). on_frame here is a hook for tests/logging.
    rns_link.on_frame = on_frame or gateway.on_mesh_frame
    transport.on_sealed = rns_link.on_packet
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
    a = ap.parse_args(argv)

    if not a.passphrase:
        ap.error("--passphrase is required (or set $RTAK_PASSPHRASE)")

    import airtime
    link = airtime.lora(lambda: 0, fallback_bps=3125)   # bitrate from the radio
    gateway = serve(a.host, a.port, a.tls, a.passphrase, a.node_id,
                    a.rnode_port, a.frequency_hz, a.bandwidth_hz, a.txpower_dbm,
                    a.spreading_factor, a.coding_rate, a.epoch_path, a.duty, link)

    print("tak gateway up: mesh <-> %s:%d (uplink free, downlink %d%% duty)"
          % (a.host, a.port, a.duty * 100), flush=True)
    try:
        while True:
            for event in gateway.server.receive():
                decision = gateway.on_server_event(event)
                if not decision.ok:
                    print("downlink refused: %s" % decision.reason, flush=True)
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
