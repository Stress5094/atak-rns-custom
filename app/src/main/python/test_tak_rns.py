"""tak_rns.build_mesh: the passphrase -> Mesh with the epoch persisted.

The RnsTransport needs the Reticulum package (device-only), so it is not
tested here; build_mesh is pure and is."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cot_codec
import mesh
import peers
import relay
import tak_rns


class BuildMeshTest(unittest.TestCase):
    def test_builds_a_mesh_that_round_trips(self):
        m = tak_rns.build_mesh("test-passphrase", "a1b2c3")
        peer = mesh.Mesh("d4e5f6", mesh.derive_key("test-passphrase"))
        frame = b"\x00\x01\x02"     # the mesh envelope does not parse the inner frame
        self.assertEqual(peer.unwrap(m.wrap(frame)).frame, frame)

    def test_epoch_path_persists_across_builds(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "epoch")
            first = tak_rns.build_mesh("pass", "a1b2c3", epoch_path=path)
            second = tak_rns.build_mesh("pass", "a1b2c3", epoch_path=path)
            # A restart must not reuse the previous start's counter.
            self.assertNotEqual(first._counter, second._counter)
            self.assertTrue(os.path.exists(path))

    def test_epoch_is_keyed_on_the_passphrase(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "epoch")
            a1 = tak_rns.build_mesh("passphrase-a", "a1b2c3", epoch_path=path)
            b = tak_rns.build_mesh("passphrase-b", "a1b2c3", epoch_path=path)
            a2 = tak_rns.build_mesh("passphrase-a", "a1b2c3", epoch_path=path)
            # A -> B starts B fresh; B -> A continues A's own count.
            self.assertEqual(b._counter, 0)
            self.assertEqual(a2._counter, a1._counter + 1)

    def test_a_lost_counter_changes_the_node_id_and_sticks(self):
        # Review: peers remember each origin's newest epoch, so coming back
        # at epoch 0 under the same id would be refused by all of them.
        with tempfile.TemporaryDirectory() as d:
            ep = os.path.join(d, "epoch")
            quiet = lambda m: None
            first = tak_rns.build_mesh("pw", "a1b2c3", epoch_path=ep, log=quiet)
            self.assertEqual(first.origin.hex(), "a1b2c3")
            again = tak_rns.build_mesh("pw", "a1b2c3", epoch_path=ep, log=quiet)
            self.assertEqual(again.origin.hex(), "a1b2c3")
            os.remove(ep)                                    # counter lost
            moved = tak_rns.build_mesh("pw", "a1b2c3", epoch_path=ep, log=quiet)
            self.assertNotEqual(moved.origin.hex(), "a1b2c3")
            kept = tak_rns.build_mesh("pw", "a1b2c3", epoch_path=ep, log=quiet)
            self.assertEqual(kept.origin, moved.origin)
            other = tak_rns.build_mesh("pw", "d4e5f6", epoch_path=ep, log=quiet)
            self.assertEqual(other.origin.hex(), "d4e5f6")

    def test_no_epoch_path_starts_fresh(self):
        m = tak_rns.build_mesh("pass", "a1b2c3")
        self.assertEqual(m._counter, 0)


class BeaconTest(unittest.TestCase):
    def test_slots_stay_inside_the_cycle_and_are_deterministic(self):
        for cycle in (0, 1, 12345):
            a = tak_rns._beacon_slot("abc123", cycle, 60.0)
            b = tak_rns._beacon_slot("abc123", cycle, 60.0)
            self.assertEqual(a, b)
            self.assertGreaterEqual(a, 0.0)
            self.assertLess(a, 60.0)
            self.assertEqual(a % tak_rns.BEACON_SLOT_S, 0.0)

    def test_next_beacon_is_in_the_future_and_within_the_interval(self):
        now = 1_000_000.0
        due = tak_rns._next_beacon_at("abc123", 60.0, now)
        self.assertGreater(due, now)
        self.assertLessEqual(due, now + 60.0)

    def test_two_nodes_usually_take_different_slots(self):
        # Not guaranteed every cycle (that is the point of re-drawing), but a
        # fixed collision on every cycle is what this design exists to avoid.
        same = sum(tak_rns._beacon_slot("abc123", c, 60.0)
                   == tak_rns._beacon_slot("beef42", c, 60.0)
                   for c in range(200))
        self.assertLess(same, 200)

    def test_the_gateway_beacon_decodes_with_its_name(self):
        frame = cot_codec.encode_beacon(
            "abc123", 7, callsign=tak_rns.GATEWAY_CALLSIGN,
            name=tak_rns.GATEWAY_NAME)
        b = cot_codec.decode_beacon(frame)
        self.assertEqual(b.seq, 7)
        self.assertEqual(b.name, "GATEWAY")
        self.assertEqual(b.callsign, "GATEWAY")


class MeshViewTest(unittest.TestCase):
    def test_hops_for_reads_the_frame_type(self):
        beacon = bytes([(cot_codec.PROTOCOL_VERSION << 4) | cot_codec.T_BEACON])
        self.assertEqual(tak_rns._hops_for(beacon), relay.HOPS_BEACON)
        # a compact position frame (T_COMPACT) gets the position budget
        compact = bytes([(cot_codec.PROTOCOL_VERSION << 4) | cot_codec.T_COMPACT])
        self.assertEqual(tak_rns._hops_for(compact), relay.HOPS_POSITION)

    def test_write_mesh_status_produces_a_node(self):
        import json
        pt = peers.PeerTable(connected_s=180.0, forget_s=600.0)
        pt.note_frame("d4e5f6", rssi=-40, snr=12.5, direct=True, hops_away=1,
                      epoch=1, link="lora", radio="rnode")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "mesh.json")
            tak_rns._write_mesh_status(
                path, {"node_id": "a1b2c3", "name": "GATEWAY",
                       "callsign": "", "radios": ["rnode"]}, pt)
            with open(path, encoding="utf-8") as f:
                view = json.load(f)
        self.assertEqual(len(view["nodes"]), 1)
        self.assertEqual(view["nodes"][0]["node_id"], "d4e5f6")
        self.assertIn("rnode", view["me"]["radios"])

    def test_mesh_status_is_stamped_for_staleness_and_server_state(self):
        import json
        pt = peers.PeerTable(connected_s=180.0, forget_s=600.0)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "mesh.json")
            tak_rns._write_mesh_status(path, {"node_id": "a1b2c3"}, pt,
                                       server_connected=False, now=1234.5)
            with open(path, encoding="utf-8") as f:
                view = json.load(f)
        self.assertEqual(view["updated"], 1234.5)
        self.assertIs(view["server_connected"], False)


if __name__ == "__main__":
    unittest.main()
