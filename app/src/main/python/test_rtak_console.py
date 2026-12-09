"""rtak_console: one page serving the tracker boards and the phones admin,
over real HTTP on this machine. No board and no phones required: the tracker
endpoints are guarded and the phones half falls through to the admin socket,
which answers "no server running" when there is none."""

import json
import os
import re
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

    def test_page_has_rnode_firmware_section(self):
        code, page = self.req("/", token=False)
        self.assertEqual(code, 200)
        self.assertIn("RNode firmware", page)
        self.assertIn('id="rport"', page)
        self.assertIn('id="rgo"', page)
        self.assertIn('id="iboard"', page)
        self.assertIn('id="iband"', page)
        self.assertIn('id="igo"', page)
        # The RNode log scrolls instead of stretching the page forever.
        self.assertIn("pre#log, pre#rlog, pre#uplog", page)
        style = page.split("pre#log, pre#rlog, pre#uplog", 1)[1].split("}", 1)[0]
        self.assertIn("max-height:260px", style)
        self.assertIn("overflow:auto", style)

    def test_console_can_generate_a_mesh_passphrase(self):
        code, page = self.req("/", token=False)
        self.assertEqual(code, 200)
        self.assertIn('id="genpass"', page)
        self.assertIn('id="passbits"', page)
        self.assertEqual(self.req("/api/passphrase", token=None)[0], 403)
        code, out = self.req("/api/passphrase")
        self.assertEqual(code, 200)
        self.assertEqual(len(out["phrase"].split("-")), 6)
        self.assertFalse(out["weak"])

    def test_server_card_address_is_prefilled_but_editable(self):
        code, page = self.req("/", token=False)
        self.assertEqual(code, 200)
        self.assertNotIn("__LAN_ADDR__", page)
        m = re.search(r'<input id="addr"[^>]*value="([^"]*)"', page)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), rtak_console.settings_web.lan_ipv4())

    def test_rnode_env_and_guards(self):
        self.assertEqual(self.req("/api/rnode/env", token="wrong")[0], 403)
        self.assertEqual(self.req("/api/rnode/state", token=None)[0], 403)
        code, env = self.req("/api/rnode/env")
        self.assertEqual(code, 200)
        for key in ("ports", "tool", "latest", "boards", "state", "note"):
            self.assertIn(key, env)
        self.assertIn("busy", env["state"])
        self.assertEqual(self.req("/api/rnode/flash",
                                  {"port": "/dev/ttyNOPE"}, token="wrong")[0], 403)
        self.assertEqual(self.req("/api/rnode/flash",
                                  {"port": "/dev/ttyNOPE"})[0], 400)
        self.assertEqual(self.req("/api/rnode/install",
                                  {"port": "/dev/ttyNOPE", "board": "heltec-v4",
                                   "band": 2}, token="wrong")[0], 403)
        self.assertEqual(self.req("/api/rnode/install",
                                  {"port": "/dev/ttyNOPE", "board": "heltec-v4",
                                   "band": 2})[0], 400)

    def test_board_catalogue_matches_rnodeconf(self):
        # Every board must name a model and at least one band; the menu
        # numbers are what rnodeconf reads, so duplicates would be a bug.
        ids = [b["id"] for b in rtak_console.RNODE_BOARDS]
        self.assertEqual(len(ids), len(set(ids)))
        for b in rtak_console.RNODE_BOARDS:
            self.assertTrue(b["bands"], b["id"])
            values = [x["value"] for x in b["bands"]]
            self.assertEqual(len(values), len(set(values)), b["id"])
            self.assertEqual(min(values), 1, b["id"])
            self.assertEqual(max(values), len(values), b["id"])
        v4 = [b for b in rtak_console.RNODE_BOARDS if b["id"] == "heltec-v4"][0]
        self.assertEqual(v4["product"], 9)
        self.assertEqual([x["value"] for x in v4["bands"]], [1, 2, 3])

    def test_rnode_update_worker_streams_without_a_board(self):
        # A fake rnodeconf proves the backend runs the same command and keeps
        # its output, without needing a real RNode or network in the test.
        import stat
        import time
        script = os.path.join(self._tmp.name, "fake-rnodeconf")
        with open(script, "w") as f:
            f.write("#!/bin/sh\n"
                    "echo 'checking release'\n"
                    "echo 'flashing /dev/fake0'\n"
                    "exit 0\n")
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        old_ports, old_tool = rtak_console._rnode_ports, rtak_console._rnodeconf_path
        rtak_console._rnode_ports = lambda: ["/dev/fake0"]
        rtak_console._rnodeconf_path = lambda: script
        try:
            updater = rtak_console.RNodeUpdater()
            updater.start("/dev/fake0")
            deadline = time.time() + 10
            while updater.state.snapshot()["busy"] and time.time() < deadline:
                time.sleep(0.02)
            state = updater.state.snapshot()
        finally:
            rtak_console._rnode_ports, rtak_console._rnodeconf_path = old_ports, old_tool
        self.assertFalse(state["busy"])
        self.assertTrue(state["done"])
        self.assertIn("flashing /dev/fake0", "\n".join(state["log"]))

    def test_rnode_install_worker_feeds_board_and_band(self):
        # The installer is interactive-only, so the test proves the exact
        # answers and command order, still without a board or network.
        import stat
        import time
        log = os.path.join(self._tmp.name, "fake.log")
        script = os.path.join(self._tmp.name, "fake-rnodeconf")
        with open(script, "w") as f:
            f.write("#!/bin/sh\n"
                    "{ echo \"ARGS:$*\"; cat; echo \"END\"; } >> \"$FAKE_RNODECONF_LOG\"\n"
                    "exit 0\n")
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        old_ports, old_tool = rtak_console._rnode_ports, rtak_console._rnodeconf_path
        rtak_console._rnode_ports = lambda: ["/dev/fake0"]
        rtak_console._rnodeconf_path = lambda: script
        os.environ["FAKE_RNODECONF_LOG"] = log
        try:
            updater = rtak_console.RNodeUpdater()
            updater.install("/dev/fake0", "heltec-v4", 2, wipe=True)
            deadline = time.time() + 10
            while updater.state.snapshot()["busy"] and time.time() < deadline:
                time.sleep(0.02)
            state = updater.state.snapshot()
        finally:
            rtak_console._rnode_ports, rtak_console._rnodeconf_path = old_ports, old_tool
            del os.environ["FAKE_RNODECONF_LOG"]
        self.assertFalse(state["busy"])
        self.assertTrue(state["done"])
        with open(log, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("ARGS:--eeprom-wipe /dev/fake0", text)
        # 9 = Heltec v4, blank line = its "hit enter" warning, 2 = 915 MHz, y.
        self.assertIn("ARGS:--autoinstall /dev/fake0\n9\n\n2\ny\nEND", text)

    def test_install_plan_matches_rnodeconf_prompts(self):
        # Product, its warning line where the menu has one, band, confirm.
        _b, label, plan = rtak_console.rnode_install_plan("heltec-v4", 2)
        self.assertEqual(label, "915 MHz")
        self.assertEqual(plan, ["9", "", "2", "y"])
        # The plain RNode menu has no warning line.
        _b, _label, plan = rtak_console.rnode_install_plan("rnode", 4)
        self.assertEqual(plan, ["1", "4", "y"])

    def test_rnode_install_refuses_unknown_board_or_band(self):
        old_ports, old_tool = rtak_console._rnode_ports, rtak_console._rnodeconf_path
        rtak_console._rnode_ports = lambda: ["/dev/fake0"]
        rtak_console._rnodeconf_path = lambda: "/bin/true"
        try:
            updater = rtak_console.RNodeUpdater()
            for board, band in (("no-such-board", 1), ("heltec-v4", 9)):
                with self.assertRaises(ValueError):
                    updater.install("/dev/fake0", board, band)
            self.assertFalse(updater.state.snapshot()["busy"])
        finally:
            rtak_console._rnode_ports, rtak_console._rnodeconf_path = old_ports, old_tool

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
                                  {"port": "/dev/ttyNOPE", "image": "x.bin"},
                                  token="wrong")[0], 403)
        self.assertEqual(self.req("/api/flash",
                                  {"port": "/dev/ttyNOPE", "image": "x.bin"})[0], 400)
        # The old index form is refused, never guessed at (review finding 8).
        self.assertEqual(self.req("/api/flash",
                                  {"port_index": 0, "image_index": 0})[0], 400)
        self.assertEqual(self.req("/api/provision",
                                  {"port": "/dev/ttyNOPE", "passphrase": "x"},
                                  token=None)[0], 403)
        self.assertEqual(self.req("/api/provision", {})[0], 400)
        # None of those started a flash: the board state stays idle.
        code, st = self.req("/api/state")
        self.assertEqual(code, 200)
        self.assertFalse(st["busy"])

    def test_the_console_suggests_a_tracker_name(self):
        self.assertEqual(self.req("/api/suggest-name", token=None)[0], 403)
        if rtak_console.flash_web is None:
            self.assertEqual(self.req("/api/suggest-name")[0], 500)
            return
        seen = set()
        for _ in range(10):
            code, out = self.req("/api/suggest-name")
            self.assertEqual(code, 200)
            word, suffix = out["name"].rsplit("-", 1)
            self.assertEqual(suffix, "trkr")
            self.assertTrue(word.isalpha())
            seen.add(out["name"])
        self.assertGreater(len(seen), 1)

    def test_the_page_has_the_name_boxes_and_the_suggest_button(self):
        code, page = self.req("/", token=False)
        self.assertEqual(code, 200)
        for needle in ('id="nodename"', 'id="callsign"', 'id="suggest"',
                       "/api/suggest-name"):
            self.assertIn(needle, page)

    def test_node_endpoint_guards(self):
        self.assertEqual(self.req("/api/node", {"port": "/dev/ttyNOPE"},
                                  token="wrong")[0], 403)
        # A port not in the current scan is refused before anything opens.
        self.assertEqual(self.req("/api/node", {"port": "/dev/ttyNOPE"})[0], 400)

    def test_phones_fall_through_to_the_admin_socket(self):
        # No settings server runs against this state, so status says so rather
        # than crashing.
        code, out = self.req("/api/status")
        self.assertIn(code, (200, 500))
        self.assertIsInstance(out, dict)


class _FakeUplink(object):
    """Stands in for TakUplink: no child process."""

    def __init__(self):
        self.running = False
        self.starts = 0

    def start(self, config):
        if self.running:
            return False, "already running"
        self.starts += 1
        self.running = True
        return True, ""

    def stop(self):
        was, self.running = self.running, False
        return (True, "") if was else (False, "not running")

    def status(self):
        return {"running": self.running, "log": []}


class PortOwnershipTest(unittest.TestCase):
    """Review finding 13: one job per serial port across the whole console."""

    PORT = "/dev/ttyFAKE0"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.console = rtak_console.Console(self._tmp.name, port=0,
                                            log=lambda m: None)
        self.console.uplink = _FakeUplink()
        self._ports = rtak_console._rnode_ports
        rtak_console._rnode_ports = lambda: [self.PORT]

    def tearDown(self):
        rtak_console._rnode_ports = self._ports
        self._tmp.cleanup()

    def test_an_rnode_update_cannot_take_the_gateways_port(self):
        code, _ = self.console.api("POST", "/api/uplink/start",
                                   {"rnode_port": self.PORT})
        self.assertEqual(code, 200)
        code, out = self.console.api("POST", "/api/rnode/flash",
                                     {"port": self.PORT})
        self.assertEqual(code, 409)
        self.assertIn("TAK gateway", out["error"])

    def test_a_second_start_does_not_launch_a_second_gateway(self):
        self.assertEqual(self.console.api("POST", "/api/uplink/start",
                                          {"rnode_port": self.PORT})[0], 200)
        self.assertEqual(self.console.api("POST", "/api/uplink/start",
                                          {"rnode_port": self.PORT})[0], 409)
        self.assertEqual(self.console.uplink.starts, 1)

    def test_stopping_frees_the_port(self):
        self.console.api("POST", "/api/uplink/start", {"rnode_port": self.PORT})
        self.console.api("POST", "/api/uplink/stop", {})
        self.assertIsNone(self.console.ports.holder(self.PORT))

    def test_a_gateway_that_died_frees_its_port(self):
        self.console.api("POST", "/api/uplink/start", {"rnode_port": self.PORT})
        self.console.uplink.running = False          # the child exited
        self.assertIsNone(self.console.ports.holder(self.PORT))

    def test_the_console_stopping_stops_the_gateway(self):
        self.console.start()
        self.console.api("POST", "/api/uplink/start", {"rnode_port": self.PORT})
        self.console.stop()
        self.assertFalse(self.console.uplink.running)

    def test_a_second_rnode_job_does_not_strand_the_first_jobs_port(self):
        # Review: the refused second request used to overwrite and then clear
        # the running job's on_finish, so its port stayed locked for good.
        rtak_console._rnode_ports = lambda: [self.PORT, "/dev/ttyFAKE1"]
        self.console.ports.claim(self.PORT, self.console.RNODE_OWNER)
        released = []
        self.console.rnode.state.busy = True
        self.console.rnode.state.on_finish = lambda: released.append(1)
        code, _ = self.console.api("POST", "/api/rnode/flash",
                                   {"port": "/dev/ttyFAKE1"})
        self.assertEqual(code, 409)
        self.assertIsNone(self.console.ports.holder("/dev/ttyFAKE1"))
        self.console.rnode.state.finish(True)
        self.assertEqual(released, [1])

    def test_a_failed_rnode_start_releases_the_port(self):
        rtak_console._rnodeconf_path_orig = rtak_console._rnodeconf_path
        rtak_console._rnodeconf_path = lambda: None
        try:
            code, _ = self.console.api("POST", "/api/rnode/flash",
                                       {"port": self.PORT})
        finally:
            rtak_console._rnodeconf_path = rtak_console._rnodeconf_path_orig
        self.assertEqual(code, 400)
        self.assertIsNone(self.console.ports.holder(self.PORT))


class MeshViewStalenessTest(unittest.TestCase):
    """Review finding 14: a dead gateway's picture is never shown as live."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.console = rtak_console.Console(self._tmp.name, port=0,
                                            log=lambda m: None)
        self.console.uplink = _FakeUplink()
        self.path = os.path.join(self._tmp.name, "mesh_status.json")

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, **view):
        with open(self.path, "w") as f:
            json.dump(dict({"ok": True, "nodes": [{"node_id": "aa"}],
                            "lines": []}, **view), f)

    def test_not_running_is_stale_even_with_a_file(self):
        self.write(updated=1000.0)
        v = self.console._mesh_view(now=1001.0)
        self.assertTrue(v["stale"])
        self.assertEqual(v["nodes"], [])

    def test_fresh_while_running(self):
        self.console.uplink.running = True
        self.write(updated=1000.0, server_connected=True)
        v = self.console._mesh_view(now=1003.0)
        self.assertFalse(v["stale"])
        self.assertTrue(v["server_connected"])

    def test_a_file_that_is_not_an_object_reads_as_stale(self):
        self.console.uplink.running = True
        for junk in ("[]", "null", "3"):
            with open(self.path, "w") as f:
                f.write(junk)
            self.assertTrue(self.console._mesh_view(now=1000.0)["stale"], junk)

    def test_old_or_unstamped_reads_as_stale(self):
        self.console.uplink.running = True
        self.write(updated=1000.0)
        self.assertTrue(self.console._mesh_view(now=1000.0 + 60)["stale"])
        self.write()
        self.assertTrue(self.console._mesh_view(now=1000.0)["stale"])


if __name__ == "__main__":
    unittest.main()
