"""Raw LoRa frames: mesh frames on an RNode with no RNS header.

What is at risk, and what each group is for:

  * THE FORMAT TEST. Receive decides raw-vs-RNS on the first byte. Our own
    frames wrapped in RNS start 0x08; bare ones 0xFE/0xFF. A mistake either way
    loses every frame of one format.
  * THE RECEIVE ROUTE. Step 1 of the rollout: both formats always accepted,
    whatever this node sends. A raw arrival must reach the mesh handler and be
    attributed to the LoRa link; an RNS one must still reach RNS.
  * THE SEND SWITCH. Off: RNS.Packet, exactly as before. On: the interface
    directly. Only LoRa on an RNode changes -- FM, WiFi and a Meshtastic board
    keep their own paths.
  * THE SETTING. Persisted as a file, wiped with the group's settings, and it
    moves the airtime model's header charge with it.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import rns_stub

rns_stub.install()

import airtime
import cot_codec
import mesh
import rns_bridge


RNS_FLAGS_PLAIN_BROADCAST_DATA = 0x08


class FakeIface(object):
    def __init__(self, online=True):
        self.sent = []
        self.online = online
        self.rxb = 0

    def process_outgoing(self, data):
        # RNodeInterface.process_outgoing returns None, not True.
        self.sent.append(data)
        return None


class RestoresBridgeState(unittest.TestCase):
    NAMES = ("_radio_firmware", "_lora_iface", "_fm_iface", "_active_link",
             "_lora_raw_tx", "_LORA_RAW_TX_PATH", "_on_rns_packet_received",
             "_lora_rx_raw", "_lora_rx_rns", "_mesh")

    def setUp(self):
        self._saved = {n: getattr(rns_bridge, n) for n in self.NAMES}
        self._saved_header = rns_bridge._lora_link.header_bytes
        self.tmp = tempfile.mkdtemp()
        rns_bridge._LORA_RAW_TX_PATH = os.path.join(self.tmp, ".atakrns_lora_raw_tx")
        rns_bridge._mesh = None
        rns_bridge.set_radio_firmware("rnode")

    def tearDown(self):
        for n, v in self._saved.items():
            setattr(rns_bridge, n, v)
        rns_bridge._lora_link.header_bytes = self._saved_header
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestFormatTest(unittest.TestCase):

    def test_the_two_ctrl_bytes_are_what_the_codec_says(self):
        self.assertEqual(cot_codec.CTRL_MESH, 0xF6)
        self.assertEqual(cot_codec.CTRL_CLEAR, 0xFD)

    def test_bare_mesh_and_clear_frames_are_raw(self):
        self.assertTrue(mesh.is_raw_frame(bytes([0xF6]) + b"rest"))
        self.assertTrue(mesh.is_raw_frame(bytes([0xFD]) + b"rest"))

    def test_an_old_format_frame_is_routed_to_the_mesh_to_be_reported(self):
        # Frame format 2's envelope bytes: refused by unwrap(), but only
        # unwrap() can say "a peer needs updating", so they must reach it.
        self.assertTrue(mesh.is_raw_frame(bytes([0xFE]) + b"rest"))
        self.assertTrue(mesh.is_raw_frame(bytes([0xFF]) + b"rest"))

    def test_our_own_rns_wrapped_frame_is_not_raw(self):
        # flags, hops, 16-byte destination hash, context, then the mesh frame.
        legacy = (bytes([RNS_FLAGS_PLAIN_BROADCAST_DATA, 0]) + bytes(16)
                  + b"\x00" + bytes([0xF6]) + b"rest")
        self.assertFalse(mesh.is_raw_frame(legacy))

    def test_empty_and_none_are_not_raw(self):
        self.assertFalse(mesh.is_raw_frame(b""))
        self.assertFalse(mesh.is_raw_frame(None))

    def test_no_other_ctrl_byte_is_taken_for_raw(self):
        # Only the two envelope types ever go on the air bare.
        others = [v for k, v in vars(cot_codec).items()
                  if k.startswith("CTRL_") and isinstance(v, int)
                  and v not in (cot_codec.CTRL_MESH, cot_codec.CTRL_CLEAR)
                  and v not in cot_codec.LEGACY_ENVELOPE_CTRLS]
        self.assertTrue(others)
        for v in others:
            self.assertFalse(mesh.is_raw_frame(bytes([v, 0])), hex(v))

    def test_a_really_sealed_frame_is_raw(self):
        m = mesh.Mesh("aa11bb", mesh.derive_key("x", rounds=1), epoch=1)
        self.assertTrue(mesh.is_raw_frame(m.wrap(b"\x21hello")))


class TestReceiveRoute(RestoresBridgeState):

    def setUp(self):
        super().setUp()
        self.delivered = []
        rns_bridge._on_rns_packet_received = (
            lambda data, packet: self.delivered.append((data, packet)))
        self.rns = []
        self.iface = FakeIface()
        rns_bridge._lora_iface = self.iface
        rns_bridge._lora_rx_raw = rns_bridge._lora_rx_rns = 0

    def route(self, data):
        rns_bridge._route_lora_incoming(self.iface, data, self.rns.append)

    def test_a_raw_frame_skips_rns_and_reaches_the_mesh_handler(self):
        self.route(b"\xf6abc")
        self.assertEqual(self.delivered, [(b"\xf6abc", self.iface)])
        self.assertEqual(self.rns, [])
        self.assertEqual(self.iface.rxb, 4)
        self.assertEqual((rns_bridge._lora_rx_raw, rns_bridge._lora_rx_rns), (1, 0))

    def test_an_rns_packet_still_goes_to_rns(self):
        self.route(b"\x08\x00" + bytes(17) + b"\xf6abc")
        self.assertEqual(self.delivered, [])
        self.assertEqual(len(self.rns), 1)
        self.assertEqual((rns_bridge._lora_rx_raw, rns_bridge._lora_rx_rns), (0, 1))

    def test_both_formats_are_received_whatever_this_node_sends(self):
        for raw_tx in (False, True):
            rns_bridge._lora_raw_tx = raw_tx
            self.route(b"\xf6abc")
            self.route(b"\x08" + bytes(20))
        self.assertEqual(len(self.delivered), 2)
        self.assertEqual(len(self.rns), 2)

    def test_a_raw_arrival_is_attributed_to_lora_even_when_fm_is_active(self):
        rns_bridge._fm_iface = object()
        rns_bridge._active_link = rns_bridge.LINK_FM
        self.assertEqual(rns_bridge._link_of(self.iface), rns_bridge.LINK_LORA)

    def test_fm_is_still_recognised_first(self):
        fm = object()
        rns_bridge._fm_iface = fm
        self.assertEqual(rns_bridge._link_of(fm), rns_bridge.LINK_FM)

    def test_no_lora_interface_does_not_match_a_none_packet(self):
        rns_bridge._lora_iface = None
        rns_bridge._fm_iface = object()
        rns_bridge._active_link = rns_bridge.LINK_WIFI
        self.assertEqual(rns_bridge._link_of(None), rns_bridge.LINK_WIFI)


class TestSendSwitch(RestoresBridgeState):

    def setUp(self):
        super().setUp()
        self.iface = FakeIface()
        rns_bridge._lora_iface = self.iface

    def test_off_goes_through_rns_packet_as_before(self):
        rns_bridge._lora_raw_tx = False
        self.assertTrue(rns_bridge._transmit_sealed(b"\xfex", link=rns_bridge.LINK_LORA))
        self.assertEqual(self.iface.sent, [])   # the stub Packet took it

    def test_on_goes_straight_to_the_interface(self):
        rns_bridge._lora_raw_tx = True
        self.assertIs(rns_bridge._transmit_sealed(b"\xfex", link=rns_bridge.LINK_LORA), True)
        self.assertEqual(self.iface.sent, [b"\xfex"])

    def test_on_with_the_radio_offline_reports_false(self):
        rns_bridge._lora_raw_tx = True
        self.iface.online = False
        self.assertIs(rns_bridge._transmit_sealed(b"\xfex", link=rns_bridge.LINK_LORA), False)
        self.assertEqual(self.iface.sent, [])

    def test_on_with_no_interface_reports_false_rather_than_raising(self):
        rns_bridge._lora_raw_tx = True
        rns_bridge._lora_iface = None
        self.assertIs(rns_bridge._transmit_sealed(b"\xfex", link=rns_bridge.LINK_LORA), False)

    def test_wifi_keeps_rns_even_with_raw_on(self):
        rns_bridge._lora_raw_tx = True
        rns_bridge._transmit_sealed(b"\xfex", link=rns_bridge.LINK_WIFI)
        self.assertEqual(self.iface.sent, [])

    def test_a_meshtastic_board_is_unaffected(self):
        rns_bridge.set_radio_firmware("meshtastic")
        rns_bridge._lora_raw_tx = False
        rns_bridge._transmit_sealed(b"\xfex", link=rns_bridge.LINK_LORA)
        self.assertEqual(self.iface.sent, [b"\xfex"])   # its own bypass, as before

    def test_the_active_link_default_follows_the_switch(self):
        rns_bridge._lora_raw_tx = True
        rns_bridge._active_link = rns_bridge.LINK_LORA
        rns_bridge._transmit_sealed(b"\xfex")
        self.assertEqual(self.iface.sent, [b"\xfex"])


class TestSetting(RestoresBridgeState):

    def test_default_is_off_with_no_file(self):
        self.assertFalse(rns_bridge._load_lora_raw_tx())
        self.assertEqual(rns_bridge._lora_link.header_bytes, airtime.RNS_HEADER_BYTES)

    def test_on_persists_and_stops_charging_the_header(self):
        self.assertTrue(rns_bridge.set_lora_raw_tx(True))
        self.assertTrue(os.path.exists(rns_bridge._LORA_RAW_TX_PATH))
        self.assertEqual(rns_bridge._lora_link.header_bytes, 0)
        rns_bridge._lora_raw_tx = False
        self.assertTrue(rns_bridge._load_lora_raw_tx())   # survives a restart

    def test_off_removes_the_file_and_charges_the_header_again(self):
        rns_bridge.set_lora_raw_tx(True)
        self.assertFalse(rns_bridge.set_lora_raw_tx(False))
        self.assertFalse(os.path.exists(rns_bridge._LORA_RAW_TX_PATH))
        self.assertEqual(rns_bridge._lora_link.header_bytes, airtime.RNS_HEADER_BYTES)

    def test_kotlin_strings_are_parsed_not_truth_tested(self):
        # callPython passes strings; bool("0") would be True.
        self.assertTrue(rns_bridge.set_lora_raw_tx("1"))
        self.assertFalse(rns_bridge.set_lora_raw_tx("0"))
        self.assertFalse(rns_bridge.set_lora_raw_tx("false"))
        self.assertTrue(rns_bridge.set_lora_raw_tx("true"))

    def test_the_dialog_reads_the_saved_setting(self):
        import json
        self.assertFalse(json.loads(rns_bridge.get_radio_config())["lora_raw_tx"])
        rns_bridge.set_lora_raw_tx(True)
        self.assertTrue(json.loads(rns_bridge.get_radio_config())["lora_raw_tx"])

    def test_a_meshtastic_boards_header_charge_is_left_alone(self):
        rns_bridge.set_radio_firmware("meshtastic")
        rns_bridge._lora_link.header_bytes = 24
        rns_bridge.set_lora_raw_tx(True)
        self.assertEqual(rns_bridge._lora_link.header_bytes, 24)

    def test_the_setting_is_wiped_with_the_group(self):
        self.assertIn(self._saved["_LORA_RAW_TX_PATH"], rns_bridge._WIPE_FILES)

    def test_saving_is_cheaper_than_rns_by_exactly_the_header(self):
        rns_bridge._lora_link.header_bytes = airtime.RNS_HEADER_BYTES
        with_rns = rns_bridge._lora_link.frame_s(61)
        rns_bridge._lora_link.header_bytes = 0
        raw = rns_bridge._lora_link.frame_s(61)
        bps = rns_bridge._lora_link.bitrate()
        self.assertAlmostEqual(with_rns - raw, 19 * 8.0 / bps)


if __name__ == "__main__":
    unittest.main()
