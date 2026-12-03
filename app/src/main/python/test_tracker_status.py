"""tracker_status: the metrics read over a scripted port, no board.

Scripts the same two KISS/MsgPack exchanges read_metrics makes -- GET_SCHEMA
then GET_STATE -- and checks the {namespace: {field: value}} mapping comes
back with human field names. Mirrors the tracker's test_provision.py."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import provision
import tracker_status


class FakePort(object):
    def __init__(self, script=()):
        self.script = list(script)
        self.written = b""
        self.closed = False

    def read(self, n):
        return self.script.pop(0) if self.script else b""

    def write(self, data):
        self.written += bytes(data)
        return len(data)

    def close(self):
        self.closed = True


def _rsp(op, seq, payload):
    return provision.kiss_wrap(
        provision.CMD_PROVISION_RSP, provision.mp_pack([op, seq, payload]))


SCHEMA = {1: [
    [110, "Mesh Relay", 0, [
        [2, "Network Passphrase", 4, 0x08],      # FF_SECRET
        [3, "Node Name", 4, 0x02],
    ]],
    [111, "Mesh Relay Metrics", 0, [
        [1, "Key Fingerprint", 4, 0],
        [3, "Neighbours", 2, 0],
    ]],
]}

STATE = {1: {110: {3: "RTAK-RELAY"}, 111: {1: "abcd", 3: 2}}, 2: {}}


class TrackerStatusTest(unittest.TestCase):
    def test_read_metrics_maps_fields_to_names(self):
        port = FakePort([
            _rsp(provision.GET_SCHEMA, 1, SCHEMA),
            _rsp(provision.GET_STATE, 2, STATE),
        ])
        out = tracker_status.read_metrics(lambda: port)
        self.assertEqual(out["Mesh Relay"], {"Node Name": "RTAK-RELAY"})
        self.assertEqual(out["Mesh Relay Metrics"],
                         {"Key Fingerprint": "abcd", "Neighbours": 2})
        # The secret passphrase field was withheld by the firmware (and is not
        # in the scripted state), so it must never appear.
        self.assertNotIn("Network Passphrase", out["Mesh Relay"])
        self.assertTrue(port.closed)

    def test_read_metrics_closes_the_port_on_error(self):
        # A port that never answers: read_metrics must still close it.
        port = FakePort([])
        with self.assertRaises(provision.ProvisionError):
            tracker_status.read_metrics(lambda: port, namespaces=(110,))
        self.assertTrue(port.closed)


if __name__ == "__main__":
    unittest.main()
