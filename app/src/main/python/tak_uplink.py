"""Run the TAK gateway as a managed subprocess, from the console.

The gateway needs the Reticulum package, which the settings server does not
carry as a dependency, so it runs as a child process under a configured
interpreter (the venv that has RNS). This module manages that child -- start,
stop, and a status carrying the last lines of its output -- and is deliberately
free of both RNS and the web layer so it can be tested with a fake interpreter.
"""

import os
import subprocess
import sys
import threading

# The gateway script, next to this module. Run as `python tak_rns.py`, its own
# directory is sys.path[0], so its imports (mesh, tak_gateway, ...) resolve.
# A frozen console (tools/console_exe) overrides this because its modules are
# inside the exe; the bundled copy is extracted under gateway/ and named by
# the launcher in RTAK_GATEWAY_SCRIPT.
_GATEWAY_SCRIPT = (os.environ.get("RTAK_GATEWAY_SCRIPT")
                   or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "tak_rns.py"))

# The mesh passphrase travels to the child over an environment variable rather
# than the command line, so it does not show up in `ps`.
_PASSPHRASE_ENV = "RTAK_PASSPHRASE"


def gateway_args(config, mesh_status_path=None):
    """The tak_rns.py argv for a config dict, excluding the passphrase."""
    args = [
        "--host", str(config["host"]),
        "--port", str(int(config.get("port") or 8087)),
        "--node-id", str(config["node_id"]),
        "--rnode-port", str(config.get("rnode_port") or "/dev/ttyUSB0"),
        "--frequency-hz", str(int(config.get("frequency_hz") or 915000000)),
        "--bandwidth-hz", str(int(config.get("bandwidth_hz") or 250000)),
        "--txpower-dbm", str(int(config.get("txpower_dbm") or 22)),
        "--spreading-factor", str(int(config.get("spreading_factor") or 8)),
        "--coding-rate", str(int(config.get("coding_rate") or 5)),
    ]
    if config.get("tls"):
        args.append("--tls")
    if mesh_status_path:
        args += ["--mesh-status", str(mesh_status_path)]
    if config.get("beacon_s") is not None:
        args += ["--beacon-s", str(float(config["beacon_s"]))]
    return args


class TakUplink(object):
    """One gateway child process: start, stop, and a live status."""

    def __init__(self, python=None, script=None, mesh_status_path=None):
        # Three ways to run the gateway, in order:
        #   1. an explicit interpreter (argument or RTAK_GATEWAY_PYTHON)
        #   2. the frozen console exe itself, with --gateway; RNS is bundled
        #   3. python3/python on PATH from a checkout, as on the bench
        explicit_python = python or os.environ.get("RTAK_GATEWAY_PYTHON")
        if explicit_python:
            self.python = explicit_python
            self.script = script or _GATEWAY_SCRIPT
        elif getattr(sys, "frozen", False):
            self.python = sys.executable
            self.script = "--gateway"
        else:
            # Windows installs "python" (or the py launcher), not "python3".
            self.python = "python" if os.name == "nt" else "python3"
            self.script = script or _GATEWAY_SCRIPT
        self.mesh_status_path = mesh_status_path
        # start/stop from concurrent HTTP threads: two quick Starts must not
        # both pass the `running` check and launch two children.
        self._lock = threading.Lock()
        self._proc = None
        self._log = []
        self._config = {}

    @property
    def running(self):
        return self._proc is not None and self._proc.poll() is None

    def _clear_mesh_status(self):
        """A previous gateway's picture must never be read as this one's."""
        if not self.mesh_status_path:
            return
        for path in (self.mesh_status_path, self.mesh_status_path + ".tmp"):
            try:
                os.remove(path)
            except OSError:
                pass

    def start(self, config):
        with self._lock:
            return self._start(config)

    def _start(self, config):
        if self.running:
            return False, "already running"
        self._clear_mesh_status()
        env = dict(os.environ)
        env[_PASSPHRASE_ENV] = str(config.get("passphrase") or "")
        # Unbuffered so the child's print() reaches the console log as it
        # happens rather than sitting in a block buffer until it exits.
        env["PYTHONUNBUFFERED"] = "1"
        cmd = [self.python, self.script] + gateway_args(
            config, self.mesh_status_path)
        self._log = []
        self._config = dict(config)
        self._proc = subprocess.Popen(
            cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1)
        threading.Thread(target=self._pump, daemon=True).start()
        return True, ""

    def stop(self):
        with self._lock:
            return self._stop()

    def _stop(self):
        if self._proc is None:
            self._clear_mesh_status()
            return False, "not running"
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait()
        self._proc = None
        self._clear_mesh_status()
        return True, ""

    def status(self):
        if self._proc is None:
            return {"running": False, "log": list(self._log)}
        rc = self._proc.poll()
        return {"running": rc is None, "exit": rc, "log": list(self._log)}

    def _pump(self):
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                self._log.append(line.rstrip())
                while len(self._log) > 200:
                    self._log.pop(0)
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass
