"""rtak_console: one page serving the tracker boards and the phones admin,
over real HTTP on this machine. No board and no phones required: the tracker
endpoints are guarded and the phones half falls through to the admin socket,
which answers "no server running" when there is none."""

import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request

import rtak_console


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self._tmp.name, "state")
        os.makedirs(self.state, mode=0o700)
        self.console = rtak_console.Console(self.state, port=0, log=lambda m: None)
        self.console.start()
        self.base = "http://127.0.0.1:%d" % self.console.port
        self.token = self.console.token

    def tearDown(self):
        self.console.stop()
        self._tmp.cleanup()

    def req(self, path, body=None, token=True):
        h = {}
        if token:
            h["X-Token"] = self.token if token is True else token
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        r = urllib.request.Request(self.base + path, data=data, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                raw, code = resp.read(), resp.status
        except urllib.error.HTTPError as e:
            raw, code = e.read(), e.code
        try:
            return code, json.loads(raw)
        except ValueError:
            return code, raw.decode()

    def test_one_page_has_both_sections(self):
        code, page = self.req("/", token=False)
        self.assertEqual(code, 200)
        self.assertIn("Tracker boards", page)
        self.assertIn("Push to allowed phones", page)

    def test_page_offers_the_serial_scan_for_the_rnode(self):
        # The same /api/env port list the board section uses feeds the RNode
        # field, so a Windows COM port does not have to be typed.
        code, page = self.req("/", token=False)
        self.assertEqual(code, 200)
        self.assertIn('id="up-rnode"', page)
        self.assertIn('list="rnode-ports"', page)
        self.assertIn('id="rnode-ports"', page)

    def test_tracker_endpoints_need_the_key(self):
        for tok in (False, "wrong", self.token[:-1]):
            self.assertEqual(self.req("/api/env", token=tok)[0], 403)
            self.assertEqual(self.req("/api/state", token=tok)[0], 403)

    def test_env_lists_ports_and_images(self):
        code, env = self.req("/api/env")
        self.assertEqual(code, 200)
        self.assertIn("ports", env)
        self.assertIn("images", env)
        self.assertIn("methods", env)
        if rtak_console.flash_web is None:
            self.assertEqual(env["port_hint"], rtak_console._NO_TRACKER)
        else:
            code, gen = self.req("/api/generate")
            self.assertEqual(code, 200)
            self.assertIsInstance(gen["phrase"], str)
            self.assertIn("-", gen["phrase"])

    def test_flash_and_provision_guards(self):
        self.assertEqual(self.req("/api/flash",
                                  {"port_index": 0, "image_index": 0},
                                  token="wrong")[0], 403)
        self.assertEqual(self.req("/api/flash",
                                  {"port_index": 999, "image_index": 0})[0], 400)
        self.assertEqual(self.req("/api/provision",
                                  {"port_index": 0, "passphrase": "x"},
                                  token=None)[0], 403)
        self.assertEqual(self.req("/api/provision", {})[0], 400)
        # None of those started a flash: the board state stays idle.
        code, st = self.req("/api/state")
        self.assertEqual(code, 200)
        self.assertFalse(st["busy"])

    def test_node_endpoint_guards(self):
        self.assertEqual(self.req("/api/node", {"port_index": 0},
                                  token="wrong")[0], 403)
        # An out-of-range index is refused before any port is opened.
        self.assertEqual(self.req("/api/node", {"port_index": 999})[0], 400)

    def test_phones_fall_through_to_the_admin_socket(self):
        # No settings server runs against this state, so status says so rather
        # than crashing.
        code, out = self.req("/api/status")
        self.assertIn(code, (200, 500))
        self.assertIsInstance(out, dict)


if __name__ == "__main__":
    unittest.main()
