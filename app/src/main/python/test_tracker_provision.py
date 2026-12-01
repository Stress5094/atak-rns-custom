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


if __name__ == "__main__":
    unittest.main()
