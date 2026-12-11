"""tak_uplink: start/stop the gateway child process and report its status,
driven with a fake gateway script -- no RNode, no RNS."""

import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tak_uplink


class TakUplinkTest(unittest.TestCase):
    def _fake_gateway(self):
        script = (
            "import os, time\n"
            "print('FAKE-GATEWAY-STARTED', flush=True)\n"
            "print('pass-set=%s' % bool(os.environ.get('RTAK_PASSPHRASE')),\n"
            "      flush=True)\n"
            "time.sleep(60)\n"
        )
        f = tempfile.NamedTemporaryFile("w", suffix=".py", delete=False)
        f.write(script)
        f.close()
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_start_runs_and_stop_kills(self):
        up = tak_uplink.TakUplink(python=sys.executable,
                                  script=self._fake_gateway())
        ok, err = up.start({"host": "h", "node_id": "abc123",
                            "passphrase": "secret"})
        self.assertTrue(ok, err)
        self.assertTrue(up.running)
        time.sleep(0.4)                    # let the output pump read a line
        st = up.status()
        self.assertTrue(st["running"])
        self.assertTrue(any("FAKE-GATEWAY-STARTED" in l for l in st["log"]))
        # The passphrase reaches the child as an env var, not on argv.
        self.assertTrue(any("pass-set=True" in l for l in st["log"]))
        self.assertTrue(up.stop()[0])
        self.assertFalse(up.running)

    def test_gateway_args_exclude_the_passphrase(self):
        args = tak_uplink.gateway_args({
            "host": "opentak.example.com", "port": 8087,
            "node_id": "abc123", "rnode_port": "/dev/ttyUSB0",
            "frequency_hz": 915000000, "bandwidth_hz": 250000,
            "txpower_dbm": 22, "spreading_factor": 8, "coding_rate": 5,
            "tls": True,
        })
        self.assertIn("--host", args)
        self.assertIn("opentak.example.com", args)
        self.assertIn("--tls", args)
        self.assertIn("--node-id", args)
        self.assertNotIn("passphrase", args)   # env-only

    def test_starting_and_stopping_clear_an_old_mesh_picture(self):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        status = os.path.join(d, "mesh_status.json")
        with open(status, "w") as f:
            f.write("{}")
        up = tak_uplink.TakUplink(python=sys.executable,
                                  script=self._fake_gateway(),
                                  mesh_status_path=status)
        ok, err = up.start({"host": "h", "node_id": "abc123"})
        self.assertTrue(ok, err)
        self.assertFalse(os.path.exists(status), "start left the old picture")
        with open(status, "w") as f:
            f.write("{}")
        up.stop()
        self.assertFalse(os.path.exists(status), "stop left the picture behind")

    def test_concurrent_starts_launch_one_child(self):
        import threading
        up = tak_uplink.TakUplink(python=sys.executable,
                                  script=self._fake_gateway())
        self.addCleanup(up.stop)
        results = []
        barrier = threading.Barrier(5)

        def go():
            barrier.wait()
            results.append(up.start({"host": "h", "node_id": "abc123"})[0])

        ts = [threading.Thread(target=go) for _ in range(5)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(results.count(True), 1)

    def test_stop_when_not_running(self):
        up = tak_uplink.TakUplink(python=sys.executable)
        self.assertFalse(up.stop()[0])
        self.assertFalse(up.running)


if __name__ == "__main__":
    unittest.main()
