"""tak_gateway: CoT framing, the downlink gate, and the two directions, all
with fakes -- no RNode, no server, no RNS."""

import os
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import airtime
import cot_codec
import eligibility
import mesh
import relay
import tak_gateway


def position_cot(uid="TEST-UID-123", lat="12.3456789", lon="-98.7654321"):
    root = ET.Element("event", {
        "version": "2.0", "uid": uid, "type": "a-f-G-U-C",
        "time": "2026-01-01T00:00:00Z", "start": "2026-01-01T00:00:00Z",
        "stale": "2026-01-01T01:00:00Z", "how": "m-g",
    })
    ET.SubElement(root, "point", {"lat": lat, "lon": lon, "hae": "0",
                                  "ce": "10", "le": "10"})
    ET.SubElement(ET.SubElement(root, "detail"), "contact", {"callsign": "TEST"})
    return ET.tostring(root, encoding="utf-8")


class FakeMesh(object):
    def __init__(self):
        self.sent = []

    def send(self, frame):
        self.sent.append(bytes(frame))


class FakeSocket(object):
    def __init__(self, to_recv=b""):
        self.sent = b""
        self.to_recv = to_recv

    def sendall(self, data):
        self.sent += bytes(data)

    def recv(self, n):
        out, self.to_recv = self.to_recv, b""
        return out


class FakeTransport(object):
    """The RNS send side, recording what the mesh link asked it to transmit."""

    def __init__(self):
        self.sent = []

    def send(self, sealed):
        self.sent.append(bytes(sealed))


def lora_downlink(duty=0.05, seen=None):
    link = airtime.lora(lambda: 1074, fallback_bps=3125)
    gate = eligibility.lora_gate(link)
    budget = relay.RelayBudget.from_duty(duty)
    return tak_gateway.DownlinkGate(gate, budget, link, seen=seen)


class SplitEventsTest(unittest.TestCase):
    def test_splits_on_close_and_keeps_a_partial(self):
        a = b"<event>one</event>"
        b = b"<event>two</event><event>thr"
        events, rest = tak_gateway.split_events(a + b)
        self.assertEqual(events, [a, b"<event>two</event>"])
        self.assertEqual(rest, b"<event>thr")


class TakServerTest(unittest.TestCase):
    def test_send_writes_raw_xml(self):
        sock = FakeSocket()
        srv = tak_gateway.TakServer("h", 1, sock=sock)
        srv.send("<event>x</event>")
        self.assertEqual(sock.sent, b"<event>x</event>")

    def test_receive_splits_events(self):
        sock = FakeSocket(b"<event>a</event><event>b</event>")
        srv = tak_gateway.TakServer("h", 1, sock=sock)
        self.assertEqual(srv.receive(),
                         [b"<event>a</event>", b"<event>b</event>"])


class DownlinkGateTest(unittest.TestCase):
    def test_loop_prevention_refuses_mesh_origin(self):
        gate = lora_downlink(seen={"TEST-UID-123"})
        ok, reason = gate.decide("TEST-UID-123", cot_codec.T_COMPACT, 50)
        self.assertFalse(ok)
        self.assertIn("mesh", reason)

    def test_admit_charges_the_budget_once(self):
        gate = lora_downlink()
        ok, reason = gate.decide("OTHER", cot_codec.T_COMPACT, 50)
        self.assertTrue(ok, reason)
        self.assertGreater(gate.budget.spent, 0.0)

    def test_empty_budget_refuses(self):
        link = airtime.lora(lambda: 1074, fallback_bps=3125)
        gate = eligibility.lora_gate(link)
        budget = relay.RelayBudget(per_minute_s=0.0001)   # nothing to spend
        down = tak_gateway.DownlinkGate(gate, budget, link)
        ok, reason = down.decide("OTHER", cot_codec.T_COMPACT, 50)
        self.assertFalse(ok)
        self.assertIn("budget", reason)


class GatewayTest(unittest.TestCase):
    def test_uplink_decodes_and_records_the_uid(self):
        mesh = FakeMesh()
        sock = FakeSocket()
        srv = tak_gateway.TakServer("h", 1, sock=sock)
        down = lora_downlink()
        gw = tak_gateway.Gateway(srv, mesh, down)

        frame = cot_codec.encode(position_cot())
        uid = gw.on_mesh_frame(frame)
        self.assertEqual(uid, "TEST-UID-123")
        self.assertIn("TEST-UID-123", down.seen)
        self.assertTrue(sock.sent.startswith(b"<event"))
        self.assertIn(b'uid="TEST-UID-123"', sock.sent)

    def test_downlink_admits_a_new_event(self):
        mesh = FakeMesh()
        sock = FakeSocket()
        gw = tak_gateway.Gateway(tak_gateway.TakServer("h", 1, sock=sock),
                                 mesh, lora_downlink())
        decision = gw.on_server_event(position_cot(uid="NEW-UID"))
        self.assertTrue(decision.ok, decision.reason)
        self.assertEqual(len(mesh.sent), 1)

    def test_downlink_refuses_a_mesh_origin_event(self):
        mesh = FakeMesh()
        sock = FakeSocket()
        down = lora_downlink(seen={"TEST-UID-123"})
        gw = tak_gateway.Gateway(tak_gateway.TakServer("h", 1, sock=sock),
                                 mesh, down)
        decision = gw.on_server_event(position_cot(uid="TEST-UID-123"))
        self.assertFalse(decision.ok)
        self.assertIn("mesh", decision.reason)
        self.assertEqual(mesh.sent, [])

    def test_uplink_skips_non_cot_frames(self):
        # A beacon (T_BEACON) is not CoT; the codec refuses it, and the gateway
        # must skip it rather than raise.
        sock = FakeSocket()
        gw = tak_gateway.Gateway(tak_gateway.TakServer("h", 1, sock=sock),
                                 FakeMesh(), lora_downlink())
        beacon = bytes([(cot_codec.PROTOCOL_VERSION << 4) | cot_codec.T_BEACON])
        self.assertIsNone(gw.on_mesh_frame(beacon))
        self.assertEqual(sock.sent, b"")

    def test_downlink_type_filter(self):
        # The downlink carries only what the mesh itself carries: the same
        # drops TxPolicy makes for what RNodes send each other.
        def ev(uid, cot_type, lat="12.3", lon="-98.7"):
            root = ET.Element("event", {
                "version": "2.0", "uid": uid, "type": cot_type,
                "time": "2026-01-01T00:00:00Z", "start": "2026-01-01T00:00:00Z",
                "stale": "2026-01-01T01:00:00Z", "how": "m-g",
            })
            ET.SubElement(root, "point", {"lat": lat, "lon": lon, "hae": "0",
                                          "ce": "10", "le": "10"})
            return ET.tostring(root, encoding="utf-8")

        mesh = FakeMesh()
        gw = tak_gateway.Gateway(tak_gateway.TakServer("h", 1, sock=FakeSocket()),
                                 mesh, lora_downlink())
        # keepalives and chat receipts are never on the mesh
        self.assertFalse(gw.on_server_event(ev("X", "t-x-c-t")).ok)
        self.assertFalse(gw.on_server_event(ev("X", "b-t-f-d")).ok)
        self.assertFalse(gw.on_server_event(ev("X", "b-t-f-r")).ok)
        # a null-island position is not a position at all
        self.assertFalse(gw.on_server_event(
            ev("X", "a-f-G-U-C", "0", "0")).ok)
        self.assertEqual(mesh.sent, [])
        # a real position still goes through
        self.assertTrue(gw.on_server_event(ev("X", "a-f-G-U-C")).ok)
        self.assertEqual(len(mesh.sent), 1)


class RnsMeshLinkTest(unittest.TestCase):
    def _mesh(self, node_id):
        return mesh.Mesh(node_id, mesh.derive_key("test-passphrase"))

    def test_send_wraps_and_round_trips_through_a_peer(self):
        a = self._mesh("a1b2c3")
        b = self._mesh("d4e5f6")
        transport = FakeTransport()
        received = []
        link = tak_gateway.RnsMeshLink(a, transport, on_frame=received.append)

        frame = cot_codec.encode(position_cot())
        # A peer's frame unwraps and is delivered.
        self.assertEqual(link.on_packet(b.wrap(frame)), frame)
        self.assertEqual(received, [frame])
        # What we send is the sealed mesh envelope, not the bare frame.
        link.send(frame)
        self.assertEqual(len(transport.sent), 1)
        self.assertNotEqual(transport.sent[0], frame)
        self.assertEqual(transport.sent[0][0] & 0x0F, cot_codec.T_MESH)

    def test_ignores_our_own_echo_and_duplicates(self):
        a = self._mesh("a1b2c3")
        b = self._mesh("d4e5f6")
        received = []
        link = tak_gateway.RnsMeshLink(a, FakeTransport(), on_frame=received.append)

        frame = cot_codec.encode(position_cot())
        # Our own frame heard back: dropped.
        self.assertIsNone(link.on_packet(a.wrap(frame)))
        self.assertEqual(received, [])
        # A peer's frame delivered once, its repeat dropped as a duplicate.
        sealed = b.wrap(frame)
        self.assertEqual(link.on_packet(sealed), frame)
        self.assertIsNone(link.on_packet(sealed))
        self.assertEqual(received, [frame])

    def test_foreign_traffic_is_a_non_event(self):
        a = self._mesh("a1b2c3")
        received = []
        link = tak_gateway.RnsMeshLink(a, FakeTransport(), on_frame=received.append)
        self.assertIsNone(link.on_packet(b"\x00" * 40))     # noise
        self.assertEqual(received, [])

    def test_on_peer_called_for_a_peer_frame(self):
        a = self._mesh("a1b2c3")
        b = self._mesh("d4e5f6")
        seen = []
        link = tak_gateway.RnsMeshLink(
            a, FakeTransport(),
            on_peer=lambda inb, rssi, snr: seen.append(inb.origin))
        link.on_packet(b.wrap(cot_codec.encode(position_cot())))
        self.assertEqual(seen, [b.origin])


if __name__ == "__main__":
    unittest.main()
