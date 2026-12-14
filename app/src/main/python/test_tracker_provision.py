"""tracker_provision: the phone's thin adapter over provision.Device.

The KISS protocol itself is tested in the tracker's test_provision.py; this
covers the phone-specific seam: the port factory adapter (re-open on every
call, the re-enumeration contract), the two provision paths' passphrase
handling, and that failures return a code and a clean error rather than
raising into Kotlin. No board, no phone, no rns_bridge."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tracker_provision as tp


class FakeBridge(object):
    """What AndroidUsbTransport needs from the Kotlin FlashPort."""

    def __init__(self):
        self.written = b""
        self.closed = False
        self.dtr = None
        self.rts = None

    def read(self, n):
        return b""

    def write(self, b):
        self.written += bytes(b)

    def setDtr(self, v):
        self.dtr = bool(v)

    def setRts(self, v):
        self.rts = bool(v)

    def close(self):
        self.closed = True


class FakeFactory(object):
    def __init__(self, fail=False):
        self.fail = fail
        self.opens = 0
        self.bridge = FakeBridge()

    def open(self):
        self.opens += 1
        if self.fail:
            raise RuntimeError("no board")
        return self.bridge


class Log(object):
    def __init__(self):
        self.lines = []

    def log(self, m):
        self.lines.append(m)


class _FakeRnsBridge(object):
    """Stands in for rns_bridge in sys.modules; no RNS, no passphrase file."""

    def __init__(self, phrase=""):
        self.phrase = phrase

    def get_mesh_passphrase(self):
        return self.phrase


class TrackerProvisionTest(unittest.TestCase):
    def _patch_rns(self, phrase=""):
        self._orig_rns = sys.modules.get("rns_bridge")
        sys.modules["rns_bridge"] = _FakeRnsBridge(phrase)
        self.addCleanup(self._restore_rns)

    def _restore_rns(self):
        if self._orig_rns is None:
            sys.modules.pop("rns_bridge", None)
        else:
            sys.modules["rns_bridge"] = self._orig_rns

    def test_factory_adapter_reopens_and_wraps(self):
        factory = FakeFactory()
        port_factory = tp._factory_adapter(factory)
        transport = port_factory()
        self.assertEqual(factory.opens, 1)
        transport.write(b"hi")
        self.assertEqual(factory.bridge.written, b"hi")
        transport.close()
        self.assertTrue(factory.bridge.closed)
        # A second call opens afresh: reconnect() must re-acquire the device
        # after a reboot re-enumerates it.
        port_factory()
        self.assertEqual(factory.opens, 2)

    def test_provision_empty_passphrase_refuses_without_a_port(self):
        log = Log()
        rc = tp.provision(FakeFactory(fail=True), "", node_name=None, log=log)
        self.assertEqual(rc, 2)
        self.assertTrue(any("no passphrase" in l for l in log.lines))

    def test_provision_no_board_returns_a_code_not_a_raise(self):
        log = Log()
        rc = tp.provision(FakeFactory(fail=True), "some-pass", log=log)
        self.assertNotEqual(rc, 0)
        self.assertTrue(any("no board" in l for l in log.lines))

    def test_provision_current_without_a_key_refuses(self):
        self._patch_rns(phrase="")
        log = Log()
        rc = tp.provision_current(FakeFactory(fail=True), log=log)
        self.assertEqual(rc, 2)
        self.assertTrue(any("no mesh passphrase" in l for l in log.lines))

    def test_current_key_fingerprint_empty_without_a_key(self):
        self._patch_rns(phrase="")
        self.assertEqual(tp.current_key_fingerprint(), "")

    def test_generate_passphrase_is_dash_joined(self):
        phrase = tp.generate_passphrase()
        self.assertIsInstance(phrase, str)
        self.assertIn("-", phrase)
        self.assertGreaterEqual(len(phrase.split("-")), 4)

    # -- names ---------------------------------------------------------------

    def test_suggest_name_is_a_word_then_trkr(self):
        for _ in range(50):
            word, suffix = tp.suggest_name().rsplit("-", 1)
            self.assertEqual(suffix, "trkr")
            self.assertTrue(word.isalpha())

    def _capture_provision_mesh(self):
        calls = []
        real_mesh, real_device = tp._provision.provision_mesh, tp._provision.Device

        class Dev(object):
            def __init__(self, factory):
                pass

            def close(self):
                pass

        self.raw_args = []

        def fake(dev, passphrase, node_name=None, callsign=None, emit=None,
                 lora_raw_tx=None):
            calls.append((passphrase, node_name, callsign))
            self.raw_args.append(lora_raw_tx)
            return 0
        tp._provision.provision_mesh, tp._provision.Device = fake, Dev

        def restore():
            tp._provision.provision_mesh, tp._provision.Device = real_mesh, real_device
        self.addCleanup(restore)
        return calls

    def test_rename_changes_the_names_and_never_the_key(self):
        calls = self._capture_provision_mesh()
        self.assertEqual(tp.rename(FakeFactory(), "maple-trkr", "maple-trkr"), 0)
        self.assertEqual(calls, [("", "maple-trkr", "maple-trkr")])

    def test_rename_can_change_just_one_name(self):
        calls = self._capture_provision_mesh()
        tp.rename(FakeFactory(), callsign="Alpha 1")
        self.assertEqual(calls, [("", None, "Alpha 1")])

    def test_rename_with_nothing_to_change_refuses_without_a_port(self):
        factory, log = FakeFactory(), Log()
        self.assertNotEqual(tp.rename(factory, log=log), 0)
        self.assertEqual(factory.opens, 0)
        self.assertTrue(any("nothing to change" in m for m in log.lines))

    def test_provision_passes_the_callsign_through(self):
        calls = self._capture_provision_mesh()
        tp.provision(FakeFactory(), "a-b-c", "maple-trkr", callsign="Alpha 1")
        self.assertEqual(calls, [("a-b-c", "maple-trkr", "Alpha 1")])

    def test_provision_current_passes_the_callsign_through(self):
        calls = self._capture_provision_mesh()
        self._patch_rns(phrase="the current phrase")
        tp.provision_current(FakeFactory(), "maple-trkr", callsign="Alpha 1")
        self.assertEqual(calls, [("the current phrase", "maple-trkr", "Alpha 1")])

    def test_provision_current_copies_the_phones_lora_format(self):
        # A tracker joining this phone's mesh must send the format it sends.
        for phone_raw in (True, False):
            self._capture_provision_mesh()
            self._patch_rns(phrase="the current phrase")
            sys.modules["rns_bridge"]._lora_raw_tx = phone_raw
            tp.provision_current(FakeFactory(), "maple-trkr")
            self.assertEqual(self.raw_args, [phone_raw])

    def test_a_new_key_or_a_rename_leaves_the_lora_format_alone(self):
        self._capture_provision_mesh()
        tp.provision(FakeFactory(), "a-b-c", "maple-trkr")
        tp.rename(FakeFactory(), "maple-trkr")
        self.assertEqual(self.raw_args, [None, None])

    def test_a_label_the_firmware_cannot_hold_comes_back_as_a_code(self):
        log = Log()
        self.assertNotEqual(tp.rename(FakeFactory(), "n" * 40, log=log), 0)
        self.assertTrue(any("too long" in m for m in log.lines))


class FakeBoard(object):
    """A KISS board that behaves like the firmware where it matters: it saves
    the boot config only while its radio is on, and answers an EEPROM read."""

    def __init__(self, conf_ok=False, answers=True):
        self.conf_ok = conf_ok
        self.answers = answers
        self.radio_on = False
        self.params = {}
        self.bt = None
        self.reset = False
        self.slept = None
        self.closed = False
        self._in = b""
        self._out = b""

    def read(self, n):
        out, self._out = self._out[:n], self._out[n:]
        return out

    def write(self, b):
        self._in += bytes(b)
        parts = self._in.split(b"\xc0")
        self._in = b"\xc0" + parts[-1] if parts[-1] else b""
        for seg in parts[:-1]:
            if len(seg) >= 1:
                self._cmd(seg[0], tp._unescape(seg[1:]))

    def _cmd(self, c, d):
        if c in (1, 2, 3, 4, 5):
            self.params[c] = d
        elif c == 6:
            self.radio_on = d == b"\x01"
        elif c == 0x53:
            if self.radio_on:
                self.conf_ok = True
        elif c == 0x54:
            self.conf_ok = False
        elif c == 0x46:
            self.bt = d
        elif c == 0x71 and self.answers:
            self.slept = d
            self._out += b"\xc0\x71" + d + b"\xc0"
        elif c == 0x55 and d == b"\xf8":
            self.reset = True
        elif c == 0x51 and self.answers:
            rom = bytearray(0xB8)
            rom[0xA7] = 0x73 if self.conf_ok else 0x00
            body = b"".join(b"\xdb\xdc" if x == 0xC0 else b"\xdb\xdd" if x == 0xDB
                            else bytes([x]) for x in rom)
            self._out += b"\xc0\x51" + body + b"\xc0"

    def setDtr(self, v):
        pass

    def setRts(self, v):
        pass

    def close(self):
        self.closed = True


class OneBoardFactory(object):
    def __init__(self, board):
        self.board = board

    def open(self):
        return self.board


class SetRoleTests(unittest.TestCase):
    def run_role(self, board, role):
        log = Log()
        rc = tp.set_role(OneBoardFactory(board), role, log=log,
                         sleep=lambda s: None, clock=self._clock())
        return rc, log

    @staticmethod
    def _clock():
        t = [0.0]
        def clock():
            t[0] += 0.01
            return t[0]
        return clock

    def test_tracker_saves_the_phones_radio_settings_and_turns_bluetooth_off(self):
        b = FakeBoard()
        rc, log = self.run_role(b, "tracker")
        self.assertEqual(rc, 0, log.lines)
        self.assertTrue(b.conf_ok)
        self.assertEqual(b.bt, b"\x00")
        self.assertTrue(b.reset)
        self.assertEqual(int.from_bytes(b.params[1], "big"), 915000000)

    def test_tracker_can_keep_the_radio_settings_the_board_already_has(self):
        b = FakeBoard()
        log = Log()
        rc = tp.make_tracker(OneBoardFactory(b), False, log,
                             sleep=lambda s: None, clock=self._clock())
        self.assertEqual(rc, 0, log.lines)
        self.assertTrue(b.conf_ok)          # still saved and still a tracker
        self.assertEqual(b.bt, b"\x00")
        self.assertEqual(b.params, {})      # but no frequency, bandwidth ... sent
        self.assertTrue(any("keeping the radio settings" in m for m in log.lines))

    def test_radio_clears_the_boot_setting_and_turns_bluetooth_back_on(self):
        b = FakeBoard(conf_ok=True)
        rc, log = self.run_role(b, "radio")
        self.assertEqual(rc, 0, log.lines)
        self.assertFalse(b.conf_ok)
        self.assertEqual(b.bt, b"\x01")
        self.assertTrue(b.reset)

    def test_a_save_the_board_refused_is_reported_and_nothing_is_reset(self):
        class Refusing(FakeBoard):
            def _cmd(self, c, d):
                if c == 0x53:
                    return              # radio never came online: no save
                FakeBoard._cmd(self, c, d)
        b = Refusing()
        rc, log = self.run_role(b, "tracker")
        self.assertNotEqual(rc, 0)
        self.assertFalse(b.reset)
        self.assertIsNone(b.bt)
        self.assertTrue(any("did not save" in m for m in log.lines))

    def test_a_refused_save_with_no_radio_settings_sent_names_the_likely_cause(self):
        # Same refusal as above, but with send_radio=False -- the shape a
        # never-configured board actually fails in (review finding 7: the
        # hint first landed on the "board did not answer at all" branch,
        # which this is not; `got` is a real byte here, just not the OK one).
        class Refusing(FakeBoard):
            def _cmd(self, c, d):
                if c == 0x53:
                    return              # radio never came online: no save
                FakeBoard._cmd(self, c, d)
        b = Refusing()
        log = Log()
        rc = tp.make_tracker(OneBoardFactory(b), False, log,
                             sleep=lambda s: None, clock=self._clock())
        self.assertNotEqual(rc, 0)
        self.assertTrue(any("did not save" in m for m in log.lines))
        self.assertTrue(any("This phone's radio settings" in m for m in log.lines),
                        log.lines)

    def test_a_silent_board_is_not_reported_as_done(self):
        b = FakeBoard(answers=False)
        rc, log = self.run_role(b, "tracker")
        self.assertNotEqual(rc, 0)
        self.assertFalse(b.reset)

    def test_unknown_role_never_opens_a_port(self):
        f = FakeFactory()
        self.assertNotEqual(tp.set_role(f, "relay"), 0)
        self.assertEqual(f.opens, 0)

    def test_the_port_is_closed_afterwards(self):
        b = FakeBoard()
        self.run_role(b, "tracker")
        self.assertTrue(b.closed)




class SleepBoardTests(unittest.TestCase):
    def _run(self, board, mode):
        return tp.sleep_board(OneBoardFactory(board), mode, sleep=lambda s: None,
                              clock=iter([i * 0.1 for i in range(1000)]).__next__)

    def test_button_only(self):
        b = FakeBoard()
        self.assertEqual(self._run(b, tp.SLEEP_BUTTON), 0)
        self.assertEqual(b.slept, b"\x01")

    def test_wake_on_plug(self):
        b = FakeBoard()
        self.assertEqual(self._run(b, tp.SLEEP_BUTTON_OR_PLUG), 0)
        self.assertEqual(b.slept, b"\x02")

    def test_no_echo_is_a_failure(self):
        b = FakeBoard(answers=False)
        self.assertEqual(self._run(b, tp.SLEEP_BUTTON), 1)

    def test_unknown_mode_never_opens_the_port(self):
        b = FakeBoard()
        self.assertEqual(self._run(b, 9), 2)
        self.assertIsNone(b.slept)

    def test_port_closed(self):
        b = FakeBoard()
        self._run(b, tp.SLEEP_BUTTON)
        self.assertTrue(b.closed)


if __name__ == "__main__":
    unittest.main()
