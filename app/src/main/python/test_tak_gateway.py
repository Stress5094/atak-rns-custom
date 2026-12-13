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


class ScriptedSocket(object):
    """recv() returns each scripted chunk in turn; b"" means the peer hung up.
    An exception instance in the script is raised instead."""

    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.sent = b""
        self.closed = False

    def sendall(self, data):
        if self.closed:
            raise OSError("closed")
        self.sent += bytes(data)

    def recv(self, n):
        if not self.chunks:
            return b""
        c = self.chunks.pop(0)
        if isinstance(c, Exception):
            raise c
        return c

    def close(self):
        self.closed = True


class ServerDisconnectTest(unittest.TestCase):
    """Review finding 2: an empty read is a closed connection, not no data."""

    def test_an_empty_read_raises_and_marks_disconnected(self):
        srv = tak_gateway.TakServer("h", 1, sock=ScriptedSocket([b""]))
        with self.assertRaises(tak_gateway.ServerClosed):
            srv.receive()
        self.assertFalse(srv.connected)

    def test_a_socket_error_is_a_disconnect_too(self):
        srv = tak_gateway.TakServer(
            "h", 1, sock=ScriptedSocket([ConnectionResetError("reset")]))
        with self.assertRaises(tak_gateway.ServerClosed):
            srv.receive()
        self.assertFalse(srv.connected)

    def test_send_after_a_disconnect_raises_rather_than_crashing(self):
        srv = tak_gateway.TakServer("h", 1, sock=ScriptedSocket([b""]))
        with self.assertRaises(tak_gateway.ServerClosed):
            srv.receive()
        with self.assertRaises(tak_gateway.ServerClosed):
            srv.send("<event/>")

    def test_uplink_survives_a_dead_server_and_counts_the_drop(self):
        srv = tak_gateway.TakServer("h", 1, sock=ScriptedSocket([b""]))
        with self.assertRaises(tak_gateway.ServerClosed):
            srv.receive()
        gw = tak_gateway.Gateway(srv, FakeMesh(), lora_downlink())
        uid = gw.on_mesh_frame(cot_codec.encode(position_cot()))
        self.assertEqual(uid, "TEST-UID-123")
        self.assertEqual(gw.stats["uplink_dropped"], 1)

    def test_the_peer_table_updates_even_when_the_uplink_fails(self):
        a = mesh.Mesh("a1b2c3", mesh.derive_key("test-passphrase"))
        b = mesh.Mesh("d4e5f6", mesh.derive_key("test-passphrase"))
        seen = []

        def boom(frame):
            raise RuntimeError("server gone")

        link = tak_gateway.RnsMeshLink(
            a, FakeTransport(), on_frame=boom,
            on_peer=lambda inb, rssi, snr: seen.append(inb.origin))
        frame = cot_codec.encode(position_cot())
        self.assertEqual(link.on_packet(b.wrap(frame)), frame)
        self.assertEqual(seen, [b.origin])
        self.assertEqual(link.uplink_errors, 1)


class ReconnectTest(unittest.TestCase):
    def test_reconnects_with_backoff_and_resends_the_hello(self):
        sockets = [ScriptedSocket([b"<event uid='x'>a</event>", b""]),
                   ScriptedSocket([b"<event uid='y'>b</event>"])]
        attempts = []

        def connector():
            attempts.append(1)
            if len(attempts) in (2, 3):          # two failed attempts
                raise ConnectionRefusedError("down")
            return sockets.pop(0)

        srv = tak_gateway.TakServer("h", 1, connector=connector)
        got, sleeps, states = [], [], []
        gw = tak_gateway.Gateway(srv, FakeMesh(), lora_downlink())
        gw.on_server_event = lambda ev: (got.append(ev),
                                         tak_gateway.Decision(True, ""))[1]
        tak_gateway.run_downlink(
            gw, hello=b"<hello/>", log=lambda m: None, sleep=sleeps.append,
            should_stop=lambda: len(got) >= 2, on_state=states.append)
        self.assertEqual(len(got), 2)
        # The server delivered, so the backoff was back at the minimum when it
        # hung up; then two refused connects double it.
        m = tak_gateway.RECONNECT_MIN_S
        self.assertEqual(sleeps, [m, m * 2, m * 4])
        self.assertEqual(len(attempts), 4)
        self.assertEqual(states, [False, True, False, True])

    def test_accept_then_hang_up_is_backed_off_not_spun(self):
        # Review: a server that accepts and closes at once used to be
        # reconnected to with no delay at all.
        srv = tak_gateway.TakServer(
            "h", 1, connector=lambda: ScriptedSocket([b""]))
        sleeps = []
        gw = tak_gateway.Gateway(srv, FakeMesh(), lora_downlink())
        tak_gateway.run_downlink(gw, log=lambda m: None, sleep=sleeps.append,
                                 should_stop=lambda: len(sleeps) >= 8)
        m = tak_gateway.RECONNECT_MIN_S
        self.assertEqual(sleeps[:3], [m, m * 2, m * 4])
        self.assertEqual(max(sleeps), tak_gateway.RECONNECT_MAX_S)

    def test_the_backoff_is_capped(self):
        srv = tak_gateway.TakServer(
            "h", 1, connector=lambda: (_ for _ in ()).throw(OSError("down")))
        sleeps = []
        gw = tak_gateway.Gateway(srv, FakeMesh(), lora_downlink())
        tak_gateway.run_downlink(gw, log=lambda m: None, sleep=sleeps.append,
                                 should_stop=lambda: len(sleeps) >= 10)
        self.assertEqual(max(sleeps), tak_gateway.RECONNECT_MAX_S)
        self.assertEqual(sleeps[0], tak_gateway.RECONNECT_MIN_S)


class ReceiveBufferCapTest(unittest.TestCase):
    """Review finding 15: an event that never closes cannot grow memory."""

    def test_an_endless_partial_event_is_dropped(self):
        chunk = b"<event>" + b"x" * 65000
        n = tak_gateway.MAX_PARTIAL_EVENT // 65000 + 2
        srv = tak_gateway.TakServer("h", 1, sock=ScriptedSocket([chunk] * n))
        for _ in range(n):
            srv.receive()
            self.assertLessEqual(len(srv._rbuf), tak_gateway.MAX_PARTIAL_EVENT)
        self.assertGreaterEqual(srv.oversize_dropped, 1)

    def test_normal_events_still_split_across_reads(self):
        srv = tak_gateway.TakServer(
            "h", 1, sock=ScriptedSocket([b"<event>a</ev", b"ent><event>b"]))
        self.assertEqual(srv.receive(), [])
        self.assertEqual(srv.receive(), [b"<event>a</event>"])


class LoraBitrateTest(unittest.TestCase):
    """Review finding 3: the budget follows the radio, not a fixed 3125 bps."""

    def test_matches_reticulums_formula(self):
        self.assertAlmostEqual(airtime.lora_bitrate_bps(8, 250000, 5), 6250.0)
        self.assertAlmostEqual(airtime.lora_bitrate_bps(12, 125000, 5),
                               292.96875)

    def test_sf12_costs_ten_times_the_old_assumption(self):
        slow = airtime.lora(lambda: 0, airtime.lora_bitrate_bps(12, 125000, 5))
        old = airtime.lora(lambda: 0, 3125)
        self.assertGreater(slow.frame_s(60) / old.frame_s(60), 10)

    def test_nonsense_settings_are_refused(self):
        for args in ((4, 125000, 5), (13, 125000, 5), (8, 0, 5), (8, 125000, 9)):
            with self.assertRaises(ValueError):
                airtime.lora_bitrate_bps(*args)


if __name__ == "__main__":
    unittest.main()
