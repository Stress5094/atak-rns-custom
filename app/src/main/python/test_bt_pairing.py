"""Putting an RNode into Bluetooth pairing mode from the app.

The radio keeps its own record of every phone it has paired with. A phone that
drops its side (the owner removes the radio from "remembered devices", or the
board is reflashed) leaves the radio holding an old key, and a radio holding an
old key does not run the code exchange: no code is reported, so the app has
nothing to type and the pairing times out. So a deliberate pairing request first
tells the radio to forget every phone, and only then asks it to pair.
"""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import rns_stub

rns_stub.install()

import rns_bridge


class _Serial:
    def __init__(self):
        self.writes = []

    def write(self, data):
        self.writes.append(bytes(data))
        return len(data)


class _Iface:
    online = True

    def __init__(self):
        self.serial = _Serial()


class PairingForgetsOldPairings(unittest.TestCase):
    def setUp(self):
        self.iface = _Iface()
        for name, value in (("_lora_iface", self.iface),
                            ("_radio_firmware", rns_bridge.RADIO_RNODE)):
            old = getattr(rns_bridge, name, None)
            setattr(rns_bridge, name, value)
            self.addCleanup(setattr, rns_bridge, name, old)
        patcher = mock.patch.object(rns_bridge, "get_bt_pairing_pin",
                                    return_value="123456")
        patcher.start()
        self.addCleanup(patcher.stop)
        sleeper = mock.patch.object(rns_bridge.time, "sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def test_pairing_clears_stored_pairings_first_then_pairs(self):
        rns_bridge.enable_rnode_bluetooth("pair")
        self.assertEqual(self.iface.serial.writes,
                         [b"\xc0\x70\x01\xc0", b"\xc0\x46\x02\xc0"])

    def test_switching_bluetooth_on_leaves_stored_pairings_alone(self):
        rns_bridge.enable_rnode_bluetooth("on")
        self.assertEqual(self.iface.serial.writes, [b"\xc0\x46\x01\xc0"])

    def test_switching_bluetooth_off_leaves_stored_pairings_alone(self):
        rns_bridge.enable_rnode_bluetooth("off")
        self.assertEqual(self.iface.serial.writes, [b"\xc0\x46\x00\xc0"])


if __name__ == "__main__":
    unittest.main()
