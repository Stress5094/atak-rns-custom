"""The one web page: tracker boards, RNode firmware and the settings server.

`settings_server.py serve --web-port 47813` serves this instead of the
phones-only page. It is the same page as `settings_web` (same token, same
host check, same admin socket for the phones) plus a "Tracker boards" section
that flashes and provisions a board over USB, reusing the flasher's own code
(`flash_web`), so the page and the command line cannot disagree, and an
"RNode firmware" section that runs `rnodeconf --update` on a provisioned board
or `rnodeconf --autoinstall` on a blank one, after choosing the board model and
band.

WHY ONE PAGE. Flashing a board and pushing settings to the phones used to be
two pages on two ports with two different keys. In the field the same person
does both from the same laptop, and a second page to remember is a second
thing to leave running with a key in its URL. One page, one key.

THE TRACKER HALF IS OPTIONAL. `flash_web` lives under tracker/, so a packaged
server copy (server/package.sh) that does not carry the tracker tree still
serves this page: the boards section reports "tracker tools not bundled here"
and everything else keeps working. The full console needs the checkout.
"""

import glob
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

import settings_web

import port_locks
import tak_uplink
import tracker_status

# The flasher + provisioner live under tracker/rtak-mesh-relay/tools, not in
# this (app/src/main/python) directory. Resolve it relative to this file so the
# checkout can move. In a packaged server copy the directory is absent, which
# is handled: flash_web stays None and the boards section degrades.
def _tracker_tools():
    here = os.path.dirname(os.path.abspath(__file__))
    cand = os.path.normpath(os.path.join(
        here, "..", "..", "..", "..", "tracker", "rtak-mesh-relay", "tools"))
    return cand if os.path.isdir(cand) else None


_TOOLS = _tracker_tools()
if _TOOLS is not None:
    sys.path.insert(0, _TOOLS)
try:
    import flash_web                                             # noqa: E402
except Exception:                                                # pragma: no cover
    flash_web = None


RNODE_LATEST_URL = (
    "https://github.com/markqvist/rnode_firmware/releases/latest/download/release.json")
RNODE_LATEST_TTL_S = 300

# Board types rnodeconf's installer offers, in the order it lists them.
# `product` is the answer to "What kind of device is this?", and each `bands`
# value is the answer to its band question. rnodeconf's installer has no
# non-interactive switch for a blank board, so these numbers are sent on its
# stdin in exactly this order. Keep them in step with `rnodeconf --autoinstall`
# (RNS/Utilities/rnodeconf.py). `pause` records whether that menu entry shows
# an "Hit enter to continue" warning first, which consumes one more line.
RNODE_BOARDS = [
    {"id": "heltec-v4", "label": "Heltec LoRa32 v4 (SX1262, 28 dBm)",
     "product": 9, "bands": [
         {"value": 1, "label": "868 MHz"},
         {"value": 2, "label": "915 MHz"},
         {"value": 3, "label": "923 MHz"}]},
    {"id": "heltec-v3", "label": "Heltec LoRa32 v3", "product": 8, "bands": [
         {"value": 1, "label": "433 MHz (SX1268)"},
         {"value": 2, "label": "868 MHz (SX1262)"},
         {"value": 3, "label": "915 MHz (SX1262)"},
         {"value": 4, "label": "923 MHz (SX1262)"}]},
    {"id": "heltec-v2", "label": "Heltec LoRa32 v2", "product": 7, "bands": [
         {"value": 1, "label": "433 MHz (SX1278)"},
         {"value": 2, "label": "868 MHz (SX1276)"},
         {"value": 3, "label": "915 MHz (SX1276)"},
         {"value": 4, "label": "923 MHz (SX1276)"}]},
    {"id": "rak4631", "label": "RAK4631 (nRF52)", "product": 11, "bands": [
         {"value": 1, "label": "433 MHz"},
         {"value": 2, "label": "868 MHz"},
         {"value": 3, "label": "915 MHz"},
         {"value": 4, "label": "923 MHz"}]},
    {"id": "tbeam", "label": "LilyGO T-Beam", "product": 6, "bands": [
         {"value": 1, "label": "433 MHz (SX1278)"},
         {"value": 2, "label": "868/915/923 MHz (SX1276)"},
         {"value": 3, "label": "433 MHz (SX1268)"},
         {"value": 4, "label": "868/915/923 MHz (SX1262)"}]},
    {"id": "tbeam-supreme", "label": "LilyGO T-Beam Supreme", "product": 13,
     "bands": [
         {"value": 1, "label": "433 MHz (SX1268)"},
         {"value": 2, "label": "868/915/923 MHz (SX1262)"}]},
    {"id": "tdeck", "label": "LilyGO T-Deck", "product": 14, "bands": [
         {"value": 1, "label": "433 MHz (SX1268)"},
         {"value": 2, "label": "868/915/923 MHz (SX1262)"}]},
    {"id": "lora32-v21", "label": "LilyGO LoRa32 v2.1 (T3 v1.6)", "product": 3,
     "bands": [
         {"value": 1, "label": "433 MHz"},
         {"value": 2, "label": "868/915/923 MHz"},
         {"value": 3, "label": "433 MHz, TCXO"},
         {"value": 4, "label": "868/915/923 MHz, TCXO"}]},
    {"id": "lora32-v20", "label": "LilyGO LoRa32 v2.0", "product": 4, "bands": [
         {"value": 1, "label": "433 MHz"},
         {"value": 2, "label": "868 MHz"},
         {"value": 3, "label": "915 MHz"},
         {"value": 4, "label": "923 MHz"}]},
    {"id": "lora32-v10", "label": "LilyGO LoRa32 v1.0", "product": 5, "bands": [
         {"value": 1, "label": "433 MHz"},
         {"value": 2, "label": "868 MHz"},
         {"value": 3, "label": "915 MHz"},
         {"value": 4, "label": "923 MHz"}]},
    {"id": "t3s3", "label": "LilyGO LoRa T3S3", "product": 10, "bands": [
         {"value": 1, "label": "433 MHz (SX1278)"},
         {"value": 2, "label": "868/915/923 MHz (SX1276)"},
         {"value": 3, "label": "433 MHz (SX1268)"},
         {"value": 4, "label": "868/915/923 MHz (SX1262)"},
         {"value": 5, "label": "2.4 GHz (SX1280 + PA)"}]},
    {"id": "techo", "label": "LilyGO T-Echo (nRF52)", "product": 12, "bands": [
         {"value": 1, "label": "433 MHz"},
         {"value": 2, "label": "868 MHz"},
         {"value": 3, "label": "915 MHz"},
         {"value": 4, "label": "923 MHz"}]},
    {"id": "heltec-t114", "label": "Heltec Mesh Node T114 (nRF52)", "product": 15,
     "bands": [
         {"value": 1, "label": "433 MHz"},
         {"value": 2, "label": "868 MHz"},
         {"value": 3, "label": "915 MHz"},
         {"value": 4, "label": "923 MHz"}]},
    {"id": "xiao-s3", "label": "Seeed XIAO ESP32S3 + Wio-SX1262", "product": 16,
     "bands": [
         {"value": 1, "label": "433 MHz"},
         {"value": 2, "label": "868 MHz"}]},
    {"id": "rnode", "label": "RNode (handheld / original / prototype)", "product": 1,
     "pause": False, "bands": [
         {"value": 1, "label": "Handheld v2.1, 410–525 MHz"},
         {"value": 2, "label": "Handheld v2.1, 820–1020 MHz"},
         {"value": 3, "label": "Original v1.x, 410–525 MHz"},
         {"value": 4, "label": "Original v1.x, 820–1020 MHz"},
         {"value": 5, "label": "Prototype v2.2, 410–525 MHz"},
         {"value": 6, "label": "Prototype v2.2, 820–1020 MHz"}]},
]


def rnode_boards():
    """The installer catalogue, without the internal stdin details."""
    return [{"id": b["id"], "label": b["label"],
             "bands": [{"value": x["value"], "label": x["label"]}
                       for x in b["bands"]]}
            for b in RNODE_BOARDS]


def rnode_install_plan(board_id, band):
    """Translate a board and band into rnodeconf's installer answers.

    Returns (board, band_label, answers). The answers are, in order: the
    product menu number, a blank line when that entry shows its warning, the
    band number, and "y" for the final confirmation.
    """
    board = next((b for b in RNODE_BOARDS if b["id"] == board_id), None)
    if board is None:
        raise ValueError("unknown board type")
    try:
        band = int(band)
    except (TypeError, ValueError):
        raise ValueError("unknown band for this board")
    labels = [b["label"] for b in board["bands"] if b["value"] == band]
    if not labels:
        raise ValueError("unknown band for this board")
    answers = [str(board["product"])]
    if board.get("pause", True):
        answers.append("")
    answers.extend([str(band), "y"])
    return board, labels[0], answers


def _rnode_ports():
    """Serial ports the RNode updater may use.

    The tracker flasher already owns the pyserial scan; reuse it so the page
    and the board section cannot disagree. A packaged server without the
    tracker tools falls back to the OS device list.
    """
    if flash_web is not None:
        try:
            return list(flash_web.esp_flash.candidate_ports())
        except Exception:
            pass
    ports = []
    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/cu.usbserial*",
                    "/dev/cu.usbmodem*"):
        ports.extend(glob.glob(pattern))
    if os.name == "nt":
        try:
            import serial.tools.list_ports as list_ports
            ports.extend(p.device for p in list_ports.comports())
        except Exception:
            pass
    return sorted(set(ports))


def _rnodeconf_path():
    """The rnodeconf executable, if this install has one.

    The Windows console bundles `rns` (the module) but not the console script,
    so the page says what is missing rather than pretending an update can run.
    """
    path = os.environ.get("RTAK_RNODECONF") or shutil.which("rnodeconf")
    if path and os.path.isfile(path) and os.access(path, os.X_OK):
        return path
    return None


class RNodeState(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.busy = False
        self.status = "idle"
        self.log = []
        self.done = None
        self.port = None

    def emit(self, msg):
        with self.lock:
            self.log.append(msg)
            if len(self.log) > 400:
                del self.log[:-400]
            self.status = msg

    def finish(self, ok):
        with self.lock:
            self.busy = False
            self.done = bool(ok)
            self.status = "done" if ok else "failed"
            hook, self.on_finish = getattr(self, "on_finish", None), None
        if hook is not None:
            hook()

    def snapshot(self):
        with self.lock:
            return {"busy": self.busy, "status": self.status,
                    "log": list(self.log), "done": self.done,
                    "port": self.port}


class RNodeUpdater(object):
    """Update a provisioned RNode, or install one from scratch, with rnodeconf.

    An update is `rnodeconf --update --force-update <port>`. A fresh install is
    `rnodeconf --autoinstall <port>`, which has no non-interactive switch: it
    asks for the board type, the band and a confirmation, so those answers are
    written to its stdin. Either way the release metadata, downloads, checks
    and flashing are rnodeconf's own, and its output is streamed to the page.
    """

    def __init__(self, log=None):
        self.state = RNodeState()
        self._log = log or (lambda m: None)
        self._latest = None
        self._latest_at = 0.0
        self._lock = threading.Lock()

    def latest(self, force=False):
        now = time.time()
        with self._lock:
            if (not force and self._latest is not None
                    and now - self._latest_at < RNODE_LATEST_TTL_S):
                return dict(self._latest)
        out = {"version": None, "boards": 0, "error": None}
        try:
            req = urllib.request.Request(
                RNODE_LATEST_URL, headers={"User-Agent": "RTAK-console"})
            with urllib.request.urlopen(req, timeout=6) as r:
                data = json.load(r)
            versions = sorted({
                str(v.get("version")) for v in data.values()
                if isinstance(v, dict) and v.get("version")
            }, reverse=True)
            out["version"] = versions[0] if versions else None
            out["boards"] = len(data)
        except Exception as e:
            out["error"] = str(e)
        with self._lock:
            self._latest = dict(out)
            self._latest_at = now
        return out

    def _tool(self, port):
        ports = _rnode_ports()
        if port not in ports:
            raise ValueError("no such serial port")
        tool = _rnodeconf_path()
        if tool is None:
            raise RuntimeError(
                "rnodeconf is not installed on this machine; install it with "
                "`pip install rns` or set RTAK_RNODECONF to the executable")
        return tool

    def _begin(self, port, first_line):
        with self.state.lock:
            if self.state.busy:
                raise RuntimeError("an RNode update or install is already running")
            self.state.busy = True
            self.state.done = None
            self.state.port = port
            self.state.status = "starting"
            self.state.log = [first_line]

    def start(self, port):
        tool = self._tool(port)
        self._begin(port, "updating %s to the latest RNode firmware" % port)
        threading.Thread(target=self._run, args=(tool, port), daemon=True).start()

    def install(self, port, board_id, band, wipe=False):
        """Install stock RNode firmware and a fresh EEPROM on a blank board.

        `board_id` and `band` index RNODE_BOARDS; `wipe` clears an existing
        EEPROM first, which is what rnodeconf needs for a full reinstall of an
        already-provisioned board.
        """
        tool = self._tool(port)
        board, band_label, plan = rnode_install_plan(board_id, band)
        self._begin(port, "installing %s on %s" % (board["label"], port))
        self.state.emit("band: %s" % band_label)
        if wipe:
            self.state.emit("wiping the existing EEPROM first (serial and keys are lost)")
        threading.Thread(target=self._run_install, args=(tool, port, plan, wipe),
                         daemon=True).start()

    def _run(self, tool, port):
        try:
            rc = self._call(tool, ["--update", "--force-update", port], None)
            self.state.finish(rc == 0)
        except Exception as e:
            self.state.emit("error: %s" % e)
            self.state.finish(False)

    def _run_install(self, tool, port, plan, wipe):
        try:
            if wipe:
                rc = self._call(tool, ["--eeprom-wipe", port], None)
                if rc != 0:
                    self.state.emit("EEPROM wipe failed (exit %d); nothing was installed" % rc)
                    self.state.finish(False)
                    return
                time.sleep(2.0)
            self.state.emit("running rnodeconf --autoinstall (answers: %s)"
                            % " / ".join(a if a else "enter" for a in plan))
            rc = self._call(tool, ["--autoinstall", port], "\n".join(plan) + "\n")
            self.state.finish(rc == 0)
        except Exception as e:
            self.state.emit("error: %s" % e)
            self.state.finish(False)

    def _call(self, tool, argv, stdin_text):
        """Run rnodeconf, stream its output and return its exit code.

        Its prompts do not end in a newline, so the child is told not to buffer
        stdout; otherwise the page would stay silent until the install ends.
        """
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        stdin = subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL
        proc = subprocess.Popen(
            [tool] + argv, stdin=stdin, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1, errors="replace",
            env=env)
        try:
            if stdin_text is not None:
                proc.stdin.write(stdin_text)
                proc.stdin.flush()
                proc.stdin.close()
            for line in proc.stdout:
                line = line.rstrip()
                if line:
                    self.state.emit(line)
            proc.stdout.close()
        finally:
            if proc.poll() is None:
                proc.kill()
        return proc.wait()


class Console(settings_web.WebAdmin):
    """The phones admin page plus the tracker board section."""

    def __init__(self, state_dir, port=settings_web.DEFAULT_WEB_PORT,
                 bind="127.0.0.1", log=None):
        super().__init__(state_dir, port=port, bind=bind, log=log)
        self.uplink = tak_uplink.TakUplink(
            mesh_status_path=os.path.join(state_dir, "mesh_status.json"))
        self.rnode = RNodeUpdater(log=log)
        # One owner per serial port across every job below (review finding
        # 13): an RNode update must not start on the port the gateway holds.
        self.ports = port_locks.PortLocks()
        self._uplink_lock = threading.Lock()

    def stop(self):
        """Stop the gateway with the console: it holds a radio and a server
        connection, and nothing else would ever stop it."""
        try:
            self._uplink_stop()
        finally:
            super().stop()

    def page(self):
        return CONSOLE_PAGE.replace("__LAN_ADDR__", settings_web.lan_ipv4())

    def api(self, method, path, body):
        # Tracker routes first; everything else falls through to the phones
        # admin (status / push / allow / revoke / card). The token and the host
        # check have already been applied by settings_web's handler.
        if method == "GET" and path == "/api/env":
            return self._tracker_env()
        if method == "GET" and path == "/api/state":
            return 200, self._tracker_state()
        if method == "GET" and path == "/api/generate":
            return self._tracker_generate()
        if method == "GET" and path == "/api/suggest-name":
            return self._tracker_suggest_name()
        if method == "GET" and path == "/api/rnode/env":
            return self._rnode_env()
        if method == "GET" and path == "/api/rnode/state":
            return 200, self.rnode.state.snapshot()
        if method == "POST" and path == "/api/rnode/flash":
            return self._rnode_flash(body)
        if method == "POST" and path == "/api/rnode/install":
            return self._rnode_install(body)
        if method == "POST" and path == "/api/flash":
            return self._tracker_flash(body)
        if method == "POST" and path == "/api/provision":
            return self._tracker_provision(body)
        if method == "POST" and path == "/api/node":
            return self._tracker_node(body)
        if method == "GET" and path == "/api/uplink/status":
            return 200, self.uplink.status()
        if method == "GET" and path == "/api/mesh":
            return 200, self._mesh_view()
        if method == "POST" and path == "/api/uplink/start":
            return self._uplink_start(body or {})
        if method == "POST" and path == "/api/uplink/stop":
            ok, err = self._uplink_stop()
            return (200, {"stopped": True}) if ok else (409, {"error": err})
        return super().api(method, path, body)

    # -- TAK uplink ------------------------------------------------------------

    UPLINK_OWNER = "the TAK gateway"

    def _uplink_start(self, config):
        """Start the gateway, holding its RNode port for as long as it runs.
        Serialised, so two quick Start clicks cannot launch two gateways (the
        first of which could then never be stopped)."""
        port = str(config.get("rnode_port") or "/dev/ttyUSB0")
        with self._uplink_lock:
            if self.uplink.running:
                return 409, {"error": "already running"}
            try:
                self.ports.claim(port, self.UPLINK_OWNER)
            except port_locks.PortBusy as e:
                return 409, {"error": str(e)}
            try:
                ok, err = self.uplink.start(config)
            except Exception as e:
                ok, err = False, "could not start: %s" % e
            if not ok:
                self.ports.release(port, self.UPLINK_OWNER)
                return 409, {"error": err}
            # Freed automatically if the child dies on its own.
            self.ports.set_alive(port, self.UPLINK_OWNER,
                                 lambda: self.uplink.running)
            self._uplink_port = port
            return 200, {"started": True}

    def _uplink_stop(self):
        with self._uplink_lock:
            ok, err = self.uplink.stop()
            port = getattr(self, "_uplink_port", None)
            if port is not None:
                self.ports.release(port, self.UPLINK_OWNER)
                self._uplink_port = None
            return ok, err

    # The gateway rewrites its picture every 2 s; this long without a rewrite
    # means it has stopped or hung, and the picture must not read as live.
    MESH_STALE_S = 10.0

    def _mesh_view(self, now=None):
        """The gateway's live mesh picture (mesh_view.build), read from the file
        the gateway writes. Marked `stale` when the gateway is not running or
        the file has not been rewritten lately, so a dead gateway's last
        picture is never shown as live (review finding 14)."""
        import json
        empty = {"ok": False, "me": {}, "nodes": [], "lines": [],
                 "probable": [], "kinds": []}
        if not self.uplink.running:
            return dict(empty, stale=True, reason="gateway not running")
        try:
            with open(os.path.join(self.dir, "mesh_status.json"),
                      encoding="utf-8") as f:
                view = json.load(f)
        except (OSError, ValueError):
            return dict(empty, stale=False, reason="nothing heard yet")
        if not isinstance(view, dict):
            return dict(empty, stale=True, reason="the gateway's status file is unreadable")
        now = time.time() if now is None else now
        updated = view.get("updated")
        if not isinstance(updated, (int, float)) or now - updated > self.MESH_STALE_S:
            view["stale"] = True
            view["reason"] = "the gateway has not updated this picture lately"
        else:
            view["stale"] = False
        return view

    # -- RNode firmware --------------------------------------------------------

    def _rnode_env(self):
        ports = _rnode_ports()
        return 200, {
            "ports": ports,
            "port_hint": ("select the RNode's serial port" if ports
                          else "no serial port found — plug the RNode in and reload"),
            "tool": _rnodeconf_path() is not None,
            "latest": self.rnode.latest(),
            "boards": rnode_boards(),
            "state": self.rnode.state.snapshot(),
            "note": ("Updating needs a provisioned board in normal "
                     "(host-controlled) mode. Installing works on a blank "
                     "board: the band you pick is the board's radio range; "
                     "the exact channel is set by the app afterwards."),
        }

    def _rnode_port(self, body):
        if flash_web is not None:
            try:
                if flash_web.STATE.busy:
                    raise RuntimeError("a tracker flash or provision is running")
            except RuntimeError:
                raise
            except Exception:
                pass
        port = (body or {}).get("port")
        if not isinstance(port, str) or port not in _rnode_ports():
            raise ValueError("no such serial port")
        return port

    def _rnode_flash(self, body):
        try:
            port = self._rnode_port(body)
        except (ValueError, IndexError, KeyError, TypeError):
            return 400, {"error": "no such serial port"}
        except RuntimeError as e:
            return 409, {"error": str(e)}
        return self._rnode_job(port, lambda: self.rnode.start(port))

    def _rnode_install(self, body):
        try:
            port = self._rnode_port(body)
        except (ValueError, IndexError, KeyError, TypeError):
            return 400, {"error": "no such serial port"}
        except RuntimeError as e:
            return 409, {"error": str(e)}
        body = body or {}
        return self._rnode_job(port, lambda: self.rnode.install(
            port, body.get("board"), body.get("band"), bool(body.get("wipe"))))

    RNODE_OWNER = "an RNode update"

    def _rnode_job(self, port, start):
        """Start an rnodeconf job holding `port` until it finishes."""
        # Refuse a second job BEFORE touching on_finish: overwriting (then
        # clearing) the running job's hook left its port locked for good.
        if self.rnode.state.busy:
            return 409, {"error": "an RNode update or install is already running"}
        try:
            self.ports.claim(port, self.RNODE_OWNER)
        except port_locks.PortBusy as e:
            return 409, {"error": str(e)}
        self.rnode.state.on_finish = (
            lambda: self.ports.release(port, self.RNODE_OWNER))
        try:
            start()
        except (ValueError, RuntimeError) as e:
            self.rnode.state.on_finish = None
            self.ports.release(port, self.RNODE_OWNER)
            return 400, {"error": str(e)}
        return 202, {"started": True, "port": port}

    # -- tracker board section -------------------------------------------------

    def _tracker_env(self):
        if flash_web is None:
            return 200, {"ports": [], "port_hint": _NO_TRACKER,
                         "images": [], "methods": []}
        imgs = flash_web.images()
        n = os.path.getsize(imgs[0]) if imgs else None
        return 200, {
            "ports": flash_web.esp_flash.candidate_ports(),
            "port_hint": flash_web.port_hint(),
            "images": imgs,
            "methods": [list(r) for r in flash_web.fw_update.describe_methods(n)],
        }

    def _tracker_state(self):
        if flash_web is None:
            return {"busy": False, "status": "unavailable", "pct": 0,
                    "log": [_NO_TRACKER], "done": None}
        return flash_web.STATE.snapshot()

    def _tracker_suggest_name(self):
        """A "word-trkr" for a new tracker, for the two name boxes."""
        if flash_web is None:
            return 500, {"error": _NO_TRACKER}
        try:
            return 200, {"name": flash_web.provision.suggest_tracker_name()}
        except Exception as e:
            return 500, {"error": "suggest failed: %s" % e}

    def _tracker_generate(self):
        if flash_web is None:
            return 500, {"error": _NO_TRACKER}
        try:
            phrase, bits = flash_web.provision.new_passphrase()
            return 200, {"phrase": phrase, "bits": int(bits)}
        except Exception as e:
            return 500, {"error": "generate failed: %s" % e}

    TRACKER_OWNER = "a tracker flash or provision"

    def _tracker_job(self, port, first_line, worker, *args):
        """Start a flash_web worker holding `port`, releasing it when it ends.
        Both claims are atomic: the port (against the gateway and rnodeconf)
        and flash_web's own busy flag (against a second tracker job)."""
        try:
            self.ports.claim(port, self.TRACKER_OWNER)
        except port_locks.PortBusy as e:
            return 409, {"error": str(e)}
        if not flash_web.claim(first_line):
            self.ports.release(port, self.TRACKER_OWNER)
            return 409, {"error": "already flashing or provisioning"}
        threading.Thread(target=self.ports.run_holding,
                         args=(port, self.TRACKER_OWNER, worker, port) + args,
                         daemon=True).start()
        return 202, {"started": True}

    def _tracker_flash(self, body):
        if flash_web is None:
            return 500, {"error": _NO_TRACKER}
        if self.rnode.state.busy:
            return 409, {"error": "an RNode update is running"}
        body = body or {}
        # By NAME, checked against the lists as they are now (review finding
        # 8): a list index looked up in a freshly sorted list flashed the
        # wrong board when a second one was plugged in or reset.
        port = flash_web.pick(flash_web.esp_flash.candidate_ports(), body.get("port"))
        image = flash_web.pick(flash_web.images(), body.get("image"))
        if port is None or image is None:
            return 400, {"error": "no such port or image (reload the page)"}
        return self._tracker_job(
            port, "flashing %s to %s" % (os.path.basename(image), port),
            flash_web.flash_worker, image)

    def _tracker_provision(self, body):
        if flash_web is None:
            return 500, {"error": _NO_TRACKER}
        if self.rnode.state.busy:
            return 409, {"error": "an RNode update is running"}
        body = body or {}
        port = flash_web.pick(flash_web.esp_flash.candidate_ports(), body.get("port"))
        if port is None:
            return 400, {"error": "no such port (reload the page)"}
        passphrase = str(body.get("passphrase") or "")
        node_name = str(body.get("node_name") or "").strip()
        callsign = str(body.get("callsign") or "").strip()
        if not passphrase and not node_name and not callsign:
            return 400, {"error": "nothing to do: enter a passphrase and/or a node name"}
        return self._tracker_job(port, "provisioning %s" % port,
                                 flash_web.provision_worker,
                                 passphrase, node_name, callsign)

    def _tracker_node(self, body):
        """Read a node's live mesh status (no re-keying) and hand it back for
        display. A short synchronous read: it only asks the node a few
        questions, so it is finished in the time one HTTP request takes."""
        if flash_web is None:
            return 500, {"error": _NO_TRACKER}
        if self.rnode.state.busy:
            return 409, {"error": "an RNode update is running"}
        port = flash_web.pick(flash_web.esp_flash.candidate_ports(),
                              (body or {}).get("port"))
        if port is None:
            return 400, {"error": "no such port (reload the page)"}
        with flash_web.STATE.lock:
            if flash_web.STATE.busy:
                return 409, {"error": "flashing or provisioning in progress"}
        try:
            self.ports.claim(port, "a node read")
        except port_locks.PortBusy as e:
            return 409, {"error": str(e)}
        try:
            metrics = tracker_status.read_metrics(
                lambda: flash_web.esp_flash.open_port(port))
            return 200, {"port": port, "metrics": metrics}
        except Exception as e:
            # Includes the ProvisionError "no response / not a provisioning
            # firmware" cases, whose wording is already operator-facing.
            return 502, {"error": "node read failed: %s" % e}
        finally:
            self.ports.release(port, "a node read")


_NO_TRACKER = ("tracker tools are not bundled in this server copy; run from "
               "the checkout to flash and provision boards")


CONSOLE_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RTAK console</title>
<style>
:root { --bg:#f6f7f9; --card:#fff; --ink:#1d2330; --muted:#667085; --line:#e3e6eb;
        --accent:#1f6feb; --good:#1a7f37; --warn:#9a6700; --bad:#cf222e; --chip:#eef1f5; }
@media (prefers-color-scheme: dark) {
  :root { --bg:#0f1216; --card:#171b21; --ink:#e6e9ef; --muted:#97a0ae; --line:#2a3039;
          --accent:#4c8dff; --good:#3fb950; --warn:#d29922; --bad:#f85149; --chip:#222831; }
}
* { box-sizing:border-box }
body { margin:0; background:var(--bg); color:var(--ink);
       font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif }
main { max-width:1000px; margin:0 auto; padding:20px 16px 48px }
header { display:flex; flex-wrap:wrap; align-items:baseline; gap:8px 16px; margin-bottom:16px }
h1 { font-size:22px; margin:0 }
h2 { font-size:16px; margin:0 0 12px }
.muted { color:var(--muted) }
.key { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; letter-spacing:.02em }
section { background:var(--card); border:1px solid var(--line); border-radius:10px;
          padding:16px; margin-bottom:16px }
table { width:100%; border-collapse:collapse }
th, td { text-align:left; padding:8px 6px; border-top:1px solid var(--line); vertical-align:top }
th { color:var(--muted); font-weight:500; font-size:13px; border-top:none }
.chip { display:inline-block; padding:1px 8px; border-radius:99px; background:var(--chip);
        font-size:13px; white-space:nowrap }
.good { color:var(--good) } .warn { color:var(--warn) } .bad { color:var(--bad) }
button { font:inherit; border:1px solid var(--line); background:var(--card); color:var(--ink);
         border-radius:7px; padding:6px 12px; cursor:pointer }
button.primary { background:var(--accent); border-color:var(--accent); color:#fff }
button.danger { color:var(--bad) }
button:disabled { opacity:.5; cursor:default }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px }
label { display:block; font-size:13px; color:var(--muted) }
input, select { width:100%; font:inherit; color:var(--ink); background:var(--bg);
                border:1px solid var(--line); border-radius:7px; padding:7px 9px; margin-top:4px }
fieldset { border:1px solid var(--line); border-radius:8px; padding:10px 12px 12px; margin:0 0 12px }
legend { font-size:13px; color:var(--muted); padding:0 4px }
.row { display:flex; flex-wrap:wrap; gap:10px; align-items:center }
.row .grow { flex:1; min-width:180px }
.note { font-size:13px; color:var(--muted); margin-top:8px }
#msg { min-height:1.4em; margin-top:10px }
.qr svg { width:220px; height:220px; background:#fff; padding:6px; border-radius:6px }
.code { word-break:break-all; font-family:ui-monospace,monospace; font-size:12px;
        background:var(--bg); border:1px solid var(--line); border-radius:6px; padding:8px }
.wrap { overflow-x:auto }
#locked { display:none }
.tabs { display:flex; gap:8px; margin-bottom:16px }
.tabs button { padding:8px 16px; font-weight:600 }
.tabs button[aria-pressed="true"] { background:var(--accent); border-color:var(--accent); color:#fff }
.bar { height:8px; background:var(--bg); border:1px solid var(--line); border-radius:99px;
       overflow:hidden; margin:10px 0 6px }
.bar>i { display:block; height:100%; width:0; background:var(--accent); transition:width .3s }
.status { font-variant-numeric:tabular-nums; min-height:1.2em }
pre#log, pre#rlog, pre#uplog { background:var(--bg); border:1px solid var(--line); border-radius:8px; padding:12px;
          max-height:260px; overflow:auto; white-space:pre-wrap; font:12px/1.5 ui-monospace,monospace;
          margin:0 }
#meshsgv svg { width:100%; height:auto; max-height:420px; display:block;
          background:var(--card); border:1px solid var(--line); border-radius:10px }
.warnbox { background:var(--bg); border:1px solid var(--warn); color:var(--warn);
           padding:10px 12px; border-radius:8px; margin-top:12px; display:none }
</style>
</head>
<body>
<main>
  <header>
    <h1>RTAK console</h1>
    <span class="muted">key <span class="key" id="hostkey">&hellip;</span></span>
    <span class="chip" id="mode">&hellip;</span>
    <span class="muted" id="updated"></span>
  </header>

  <section id="locked">
    <h2>This page needs its key</h2>
    <p>On the server, run <span class="key">settings_server.py --state DIR web-url</span>
       and open the address it prints.</p>
  </section>

  <div id="app">
    <nav class="tabs">
      <button id="tab-boards" type="button" aria-pressed="true">Tracker boards</button>
      <button id="tab-rnode" type="button" aria-pressed="false">RNode firmware</button>
      <button id="tab-uplink" type="button" aria-pressed="false">TAK uplink</button>
      <button id="tab-mesh" type="button" aria-pressed="false">Mesh</button>
      <button id="tab-phones" type="button" aria-pressed="false">Phones</button>
    </nav>

    <div id="boards">
      <section>
        <h2>Flash a board</h2>
        <p class="muted">Write firmware over the ESP32 ROM bootloader. This overwrites
          whatever board is plugged in, and an interrupted write leaves it unbootable.</p>
        <div class="grid">
          <label>Serial port<select id="port"></select></label>
          <label>Firmware image<select id="image"></select></label>
        </div>
        <div class="row">
          <button id="go" class="primary">Flash</button>
          <span class="muted" id="portnote"></span>
        </div>
        <div class="warnbox" id="warn">Writing. <b>Do not unplug the board.</b></div>
        <div class="bar"><i id="bar"></i></div>
        <div class="status" id="status">idle</div>
        <div class="wrap" style="margin-top:10px"><table id="methods">
          <thead><tr><th>method</th><th>works</th><th>recovers a brick</th>
          <th>no cable</th><th>transfer</th><th>note</th></tr></thead><tbody></tbody></table></div>
      </section>

      <section>
        <h2>Provision a board</h2>
        <p class="muted">Set the mesh passphrase and node name, then prove it took by
          fingerprint. The board must be running its firmware (a normal USB port), not
          in download mode.</p>
        <div class="row">
          <div class="grow"><label>Mesh passphrase (blank = leave unchanged)
            <input id="phrase" type="password" autocomplete="off"></label></div>
          <button id="gen" type="button">Generate</button>
        </div>
        <div class="grid">
          <label>Node name<input id="nodename" type="text" maxlength="31" placeholder="e.g. maple-trkr"></label>
          <label>Callsign in ATAK<input id="callsign" type="text" maxlength="23" placeholder="follows the name"></label>
        </div>
        <p class="muted" style="margin:6px 0 0">The node name is how phones list the tracker, with its node id after it.
          The callsign is the label on its marker in ATAK. Clear a box to keep what the tracker has now.
          With no passphrase, Provision only renames.</p>
        <div class="row">
          <button id="prov" class="primary">Provision</button>
          <button id="suggest" type="button">New random name</button>
        </div>
        <div class="status" id="pstatus">idle</div>
      </section>

      <section>
        <h2>Node status</h2>
        <p class="muted">Read what the board sees on the mesh &mdash; its neighbours,
          the last received signal, and what it has relayed &mdash; over the same
          provisioning channel. The board must be running its firmware (a normal
          USB port), not in download mode.</p>
        <div class="row">
          <button id="node" class="primary">Read node status</button>
        </div>
        <div class="status" id="nstatus">idle</div>
        <div class="wrap" style="margin-top:10px"><table id="nodetable" hidden>
          <tbody></tbody></table></div>
      </section>

      <section>
        <h2>Log</h2>
        <pre id="log"></pre>
      </section>
    </div>

    <div id="rnode" hidden>
      <section>
        <h2>RNode firmware</h2>
        <p class="muted">Both actions use
          <span class="key">rnodeconf</span> and the latest release from
          markqvist/RNode_Firmware. Select the board's serial port once, then
          update or install.</p>
        <div class="grid">
          <label>Serial port<select id="rport"></select></label>
        </div>

        <fieldset>
          <legend>Update a provisioned board</legend>
          <p class="muted">Writes the latest firmware and keeps the board's
            identity. The board must be in normal (host-controlled) mode.</p>
          <div class="row">
            <button id="rgo" class="primary">Update to latest</button>
            <span class="muted" id="rversion"></span>
          </div>
        </fieldset>

        <fieldset>
          <legend>Install on a new board</legend>
          <p class="muted">Flashes stock RNode firmware and writes a fresh
            EEPROM, which is what a blank board needs. The band is the board's
            radio range (it also picks the 433 MHz or 868/915 MHz firmware);
            the exact channel is set by the app afterwards. This replaces
            whatever firmware the board has now.</p>
          <div class="grid">
            <label>Board model<select id="iboard"></select></label>
            <label>Frequency band<select id="iband"></select></label>
          </div>
          <label style="margin-top:8px"><input id="iwipe" type="checkbox" style="width:auto;margin-right:6px">Wipe the EEPROM first (full reinstall; the board's serial number and keys are replaced)</label>
          <div class="row">
            <button id="igo" class="primary">Install firmware</button>
            <span class="muted" id="ibandnote"></span>
          </div>
        </fieldset>

        <div class="warnbox" id="rwarn">Working. <b>Do not unplug the board.</b></div>
        <div class="status" id="rstatus">idle</div>
        <p class="note" id="rnote"></p>
        <pre id="rlog"></pre>
      </section>
    </div>

    <div id="uplink" hidden>
      <section>
        <h2>TAK uplink</h2>
        <p class="muted">Bridge this machine's RNode mesh to an OpenTAK / TAK server, so the
          whole mesh shows up on the server and server clients can reach the mesh.
          The gateway runs as a background process. The Windows exe uses its bundled
          Reticulum; from a checkout it uses the interpreter named by
          <span class="key">$RTAK_GATEWAY_PYTHON</span> (default <span class="key">python3</span>
          on Linux/macOS, <span class="key">python</span> on Windows).</p>
        <fieldset>
          <legend>Server</legend>
          <div class="grid">
            <label>Host<input id="up-host" type="text" placeholder="opentak.example.com"></label>
            <label>Port<input id="up-port" inputmode="numeric" value="8087"></label>
          </div>
          <label style="margin-top:8px"><input id="up-tls" type="checkbox" style="width:auto;margin-right:6px">TLS to the server</label>
        </fieldset>
        <fieldset>
          <legend>Mesh</legend>
          <div class="grid">
            <label>Passphrase<input id="up-pass" type="password" autocomplete="off"></label>
            <label>Node id (6 hex)<input id="up-node" type="text" placeholder="abc123"></label>
          </div>
          <div class="grid">
            <label>RNode port<input id="up-rnode" type="text" list="rnode-ports"
              value="/dev/ttyUSB0" placeholder="COM5 or /dev/ttyUSB0"></label>
            <label>Frequency (Hz)<input id="up-freq" inputmode="numeric" value="915000000"></label>
            <label>Bandwidth (Hz)<input id="up-bw" inputmode="numeric" value="250000"></label>
            <label>Spreading factor<input id="up-sf" inputmode="numeric" value="8"></label>
            <label>Coding rate<input id="up-cr" inputmode="numeric" value="5"></label>
            <label>TX power (dBm)<input id="up-txp" inputmode="numeric" value="22"></label>
          </div>
          <datalist id="rnode-ports"></datalist>
          <p class="muted" style="margin:6px 0 0">Ports are the same serial scan the
            tracker board uses. Reload the page after plugging the RNode in.</p>
        </fieldset>
        <div class="row">
          <button id="up-start" class="primary">Start</button>
          <button id="up-stop" class="danger">Stop</button>
        </div>
        <div class="status" id="upstatus">not running</div>
        <div class="wrap" style="margin-top:10px"><pre id="uplog" style="max-height:200px"></pre></div>
      </section>
    </div>

    <div id="mesh" hidden>
      <section>
        <h2>Mesh</h2>
        <p class="muted">Who the gateway's radio hears, live &mdash; the same picture
          as the app's Mesh tab. The centre is the gateway; the inner ring is heard
          directly, the outer ring via a relay. Line colour is the link: blue LoRa,
          orange FM, teal Meshtastic, green WiFi; solid direct, dashed via mesh.</p>
        <div id="meshsgv"></div>
        <div class="row" id="meshlegend" style="margin-top:10px;font-family:var(--font-m);font-size:12px;gap:16px">
          <span><b style="color:#2563eb">&#9473;</b> LoRa</span>
          <span><b style="color:#ea580c">&#9473;</b> FM</span>
          <span><b style="color:#0891b2">&#9473;</b> Meshtastic</span>
          <span><b style="color:#16a34a">&#9473;</b> WiFi</span>
          <span style="color:var(--fg-3)">&#8943; via relay</span>
          <span><b style="color:#16a34a">&#9679;</b> good</span>
          <span><b style="color:#f59e0b">&#9679;</b> weak</span>
          <span><b style="color:#ef4444">&#9679;</b> gone</span>
          <span><b style="color:#7c3aed">&#9679;</b> gateway</span>
        </div>
        <div class="wrap" style="margin-top:14px"><table id="meshtable">
          <thead><tr><th>Node</th><th>Radio</th><th>Link</th><th>Signal</th>
            <th>Hops</th><th>Age</th><th>Grade</th></tr></thead>
          <tbody id="meshrows">
            <tr><td colspan="7" class="muted">Start the TAK uplink to see the mesh.</td></tr>
          </tbody>
        </table></div>
        <p class="muted" id="meshnote"></p>
      </section>
    </div>

    <div id="phones" hidden>
      <section>
        <h2>Phones</h2>
        <div class="wrap"><table>
          <thead><tr><th>Phone</th><th>Id</th><th>Connection</th><th>Settings</th><th></th></tr></thead>
          <tbody id="phonelist"><tr><td colspan="5" class="muted">Loading&hellip;</td></tr></tbody>
        </table></div>
        <p class="note">A phone that connects and is not allowed waits here. Check its id
          against the phone's own screen (Share settings &rarr; Servers) before allowing it.</p>
        <div class="row" style="margin-top:8px">
          <input id="aheadId" placeholder="Allow a phone not seen yet: its 16-character id"
                 style="max-width:360px">
          <button id="aheadBtn">Allow</button>
        </div>
      </section>

      <section>
        <h2>Push settings</h2>
        <p class="muted" id="lastpush">No push yet.</p>
        <fieldset>
          <legend>LoRa radio (leave blank to leave unchanged)</legend>
          <div class="grid">
            <label>Preset<select id="preset"><option value="">(unchanged)</option>
              <option>Short Turbo</option><option>Short Fast</option><option>Short Slow</option>
              <option>Medium Fast</option><option>Medium Slow</option><option>Long Fast</option>
              <option>Long Moderate</option><option>Long Slow</option></select></label>
            <label>Frequency (MHz)<input id="freq" inputmode="decimal" placeholder="e.g. 915.000"></label>
            <label>Power (dBm)<input id="dbm" inputmode="numeric" placeholder="e.g. 22"></label>
          </div>
        </fieldset>
        <fieldset>
          <legend>Coverage model</legend>
          <div class="grid">
            <label>FM frequency (MHz)<input id="fmmhz" inputmode="decimal" placeholder="e.g. 146.520"></label>
            <label>FM power (W)<input id="fmw" inputmode="decimal" placeholder="e.g. 5"></label>
            <label>Antenna height (m)<input id="height" inputmode="decimal" placeholder="e.g. 1.5"></label>
          </div>
        </fieldset>
        <fieldset>
          <legend>Network passphrase</legend>
          <div class="grid">
            <label>New passphrase<input id="pass" type="password" autocomplete="off"></label>
            <label>Again<input id="pass2" type="password" autocomplete="off"></label>
          </div>
          <div class="row">
            <button id="genpass" type="button">Generate a passphrase</button>
            <span class="muted" id="passbits"></span>
          </div>
          <p class="note bad">Only phones that chose to accept the passphrase over the network
            take it; it is encrypted to each phone separately and never written to the server's
            disk. A phone that switches alone stops hearing the others.</p>
        </fieldset>
        <div class="row">
          <label style="max-width:220px">Switch in (minutes; 0 = each phone when it accepts)
            <input id="mins" inputmode="decimal" value="2"></label>
          <button class="primary" id="pushBtn">Push to allowed phones</button>
        </div>
        <div id="msg"></div>
      </section>

      <section>
        <h2>Add this server on a phone</h2>
        <div class="row">
          <input id="addr" placeholder="The address phones reach this server at" value="__LAN_ADDR__" style="max-width:360px">
          <button id="cardBtn">Show code</button>
        </div>
        <p class="note">On the phone: Share settings &rarr; Servers &rarr; Scan a server code.</p>
        <div id="card"></div>
      </section>
    </div>
  </div>
</main>
<script>
"use strict";
const token = new URLSearchParams(location.hash.slice(1)).get("token") || "";
const $ = id => document.getElementById(id);
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const groups = id => (id || "").replace(/(.{4})(?=.)/g, "$1 ");
const hhmm = t => t ? new Date(t * 1000).toLocaleTimeString([], {hour:"2-digit", minute:"2-digit", second:"2-digit"}) : "";

async function api(path, body) {
  const opts = {headers: {"X-Token": token}};
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  const out = await r.json().catch(() => ({error: "Bad answer (" + r.status + ")"}));
  if (r.status === 403) { $("locked").style.display = "block"; $("app").style.display = "none"; }
  return out;
}

function fill(sel, items, empty, labels) {
  sel.innerHTML = "";
  if (!items.length) {
    const o = document.createElement("option");
    o.textContent = empty; o.disabled = true; sel.appendChild(o);
    return;
  }
  // The VALUE is the port name or image path itself, never a list position:
  // the server re-reads its lists and refuses anything no longer in them.
  items.forEach((t, i) => {
    const o = document.createElement("option");
    o.value = t; o.textContent = labels ? labels[i] : t; sel.appendChild(o);
  });
}

// -- tabs ------------------------------------------------------------------
const TABS = ["boards", "rnode", "uplink", "mesh", "phones"];
function show(which) {
  TABS.forEach(t => {
    $("tab-" + t).setAttribute("aria-pressed", String(t === which));
    $(t).hidden = t !== which;
  });
}
$("tab-boards").onclick = () => show("boards");
$("tab-rnode").onclick = () => show("rnode");
$("tab-uplink").onclick = () => show("uplink");
$("tab-mesh").onclick = () => show("mesh");
$("tab-phones").onclick = () => show("phones");

// -- TAK uplink ------------------------------------------------------------
async function uplinkStatus() {
  const s = await api("/api/uplink/status");
  $("upstatus").textContent = s.running ? "running" : "not running";
  $("upstatus").className = "status" + (s.running ? " good" : "");
  $("up-start").disabled = s.running;
  $("up-stop").disabled = !s.running;
  $("uplog").textContent = (s.log || []).join("\n");
}

$("up-start").onclick = async () => {
  $("up-start").disabled = true;
  const body = {
    host: $("up-host").value.trim(),
    port: +$("up-port").value,
    tls: $("up-tls").checked,
    passphrase: $("up-pass").value,
    node_id: $("up-node").value.trim(),
    rnode_port: $("up-rnode").value.trim(),
    frequency_hz: +$("up-freq").value,
    bandwidth_hz: +$("up-bw").value,
    spreading_factor: +$("up-sf").value,
    coding_rate: +$("up-cr").value,
    txpower_dbm: +$("up-txp").value,
  };
  if (!body.host || !body.passphrase || !body.node_id) {
    alert("Host, passphrase and node id are required.");
    $("up-start").disabled = false;
    return;
  }
  const r = await api("/api/uplink/start", body);
  if (r.error) alert(r.error);
  uplinkStatus();
};

$("up-stop").onclick = async () => {
  await api("/api/uplink/stop", {});
  uplinkStatus();
};

// -- mesh (the gateway's live peer picture) --------------------------------
function gradeCls(g) { return g === "good" ? "good" : g === "weak" ? "warn" : "bad"; }

const RADIO_COLOR = {rnode: "#2563eb", meshtastic: "#0891b2", fm: "#ea580c", wifi: "#16a34a"};
const RADIO_LABEL = {rnode: "LoRa", meshtastic: "Meshtastic", fm: "FM", wifi: "WiFi"};

function drawMesh(v) {
  const W = 640, H = 400, cx = W / 2, cy = H / 2;
  const RING = {1: 120, 2: 175};
  const nodes = v.nodes || [], lines = v.lines || [], probable = v.probable || [];

  // Place peers by ring: inner = heard directly, outer = via a relay.
  const byRing = {1: [], 2: []};
  nodes.forEach(n => (byRing[n.ring] || byRing[2]).push(n));
  const pos = {};
  Object.keys(byRing).forEach(r => {
    const list = byRing[r], R = RING[r] || 175;
    list.forEach((n, i) => {
      const a = (2 * Math.PI * i / Math.max(1, list.length)) - Math.PI / 2;
      pos[n.node_id] = [cx + R * Math.cos(a), cy + R * Math.sin(a)];
    });
  });

  const parts = ['<svg viewBox="0 0 ' + W + ' ' + H + '" xmlns="http://www.w3.org/2000/svg">'];
  parts.push('<circle cx="' + cx + '" cy="' + cy + '" r="' + RING[1] + '" fill="none" stroke="var(--line)" stroke-dasharray="3 5"/>');
  parts.push('<circle cx="' + cx + '" cy="' + cy + '" r="' + RING[2] + '" fill="none" stroke="var(--line)" stroke-dasharray="3 5"/>');

  // Faint lines between nodes one of them claims to hear (the app's "probable").
  probable.forEach(p => {
    const A = pos[p.a], B = pos[p.b];
    if (A && B) parts.push('<line x1="' + A[0] + '" y1="' + A[1] + '" x2="' + B[0] + '" y2="' + B[1] +
      '" stroke="var(--fg-3)" stroke-width="1" stroke-dasharray="2 4" opacity="0.5"/>');
  });

  // Line from the gateway to each peer, coloured by the radio it was heard on.
  lines.forEach(l => {
    const P = pos[l.node_id]; if (!P) return;
    const col = RADIO_COLOR[l.radio] || "#888";
    const dash = l.direct ? "" : ' stroke-dasharray="6 4"';
    parts.push('<line x1="' + cx + '" y1="' + cy + '" x2="' + P[0] + '" y2="' + P[1] +
      '" stroke="' + col + '" stroke-width="3.5" stroke-linecap="round"' + dash + ' opacity="0.95"/>');
  });

  // Node dots coloured by grade, with their label.
  const fill = {good: "#16a34a", weak: "#f59e0b", gone: "#ef4444"};
  nodes.forEach(n => {
    const P = pos[n.node_id]; if (!P) return;
    parts.push('<circle cx="' + P[0] + '" cy="' + P[1] + '" r="11" fill="' + (fill[n.grade] || "#6b7280") +
      '" stroke="var(--card)" stroke-width="3"/>');
    const lbl = (n.label || n.node_id) + (n.hops > 1 ? " (" + n.hops + " hops)" : "");
    parts.push('<text x="' + P[0] + '" y="' + (P[1] - 17) + '" text-anchor="middle" font-size="12" font-weight="600" fill="var(--fg)">' + esc(lbl) + '</text>');
  });

  // The gateway itself, at the centre.
  parts.push('<circle cx="' + cx + '" cy="' + cy + '" r="14" fill="#7c3aed" stroke="var(--card)" stroke-width="3"/>');
  parts.push('<text x="' + cx + '" y="' + (cy + 32) + '" text-anchor="middle" font-size="12" font-weight="600" fill="var(--fg)">' +
    esc((v.me && v.me.label) || "gateway") + '</text>');
  parts.push('</svg>');
  $("meshsgv").innerHTML = parts.join("");
}

async function meshStatus() {
  const v = await api("/api/mesh");
  drawMesh(v);
  const label = {}, hops = {};
  (v.nodes || []).forEach(n => {
    label[n.node_id] = n.label || n.node_id;
    hops[n.node_id] = n.hops;
  });
  const rows = (v.lines || []).map(l => {
    const node = label[l.node_id] || l.node_id;
    const sig = (l.snr != null) ? (l.snr.toFixed(1) + " dB")
              : (l.rssi != null ? (l.rssi + " dBm") : "—");
    const age = (l.age_s != null) ? (Math.round(l.age_s) + " s") : "—";
    return "<tr><td>" + esc(node) + "</td><td>" + esc(RADIO_LABEL[l.radio] || l.radio || "") +
      "</td><td>" + (l.direct ? "direct" : "<span class='muted'>via mesh</span>") +
      "</td><td class='key'>" + sig +
      "</td><td>" + (hops[l.node_id] != null ? hops[l.node_id] : "—") +
      "</td><td>" + age +
      "</td><td class='" + gradeCls(l.grade) + "'>" + esc(l.grade) + "</td></tr>";
  });
  $("meshrows").innerHTML = rows.length ? rows.join("") :
    "<tr><td colspan='7' class='muted'>No nodes heard yet.</td></tr>";
  // A stale picture is greyed and labelled, never shown as live (review
  // finding 14); the TAK server state rides along from the gateway.
  $("meshrows").style.opacity = v.stale ? "0.45" : "";
  $("meshsgv").style.opacity = v.stale ? "0.45" : "";
  let note = "";
  if (v.stale) note = (v.reason === "gateway not running")
      ? "Gateway not running." : "Stale: " + (v.reason || "not updated lately") + ".";
  else if (!rows.length) note = "The gateway has not heard anything yet.";
  if (!v.stale && v.server_connected === false)
    note = (note ? note + " " : "") + "TAK server disconnected; the gateway is reconnecting.";
  $("meshnote").textContent = note;
}

// -- tracker boards --------------------------------------------------------
async function bootBoards() {
  const r = await api("/api/env");
  fill($("port"), r.ports || [], r.port_hint || "no board found — plug one in and reload");
  fill($("image"), r.images || [], "no built image found",
       (r.images || []).map(p => p.split(/[\\/]/).slice(-3).join("/")));
  $("portnote").textContent = r.port_hint || "";
  // The same pyserial list the board section uses, so a Windows COM port
  // does not have to be typed. The field stays editable and the datalist
  // offers every detected port; the first is only a starting point.
  const ports = r.ports || [];
  const rnode = $("up-rnode");
  const rnodeList = $("rnode-ports");
  if (rnodeList) {
    rnodeList.innerHTML = "";
    ports.forEach(p => {
      const o = document.createElement("option");
      o.value = p;
      rnodeList.appendChild(o);
    });
  }
  if (rnode && ports.length && (!rnode.value || rnode.value === "/dev/ttyUSB0")) {
    rnode.value = ports[0];
  }
  const tb = $("methods").querySelector("tbody");
  tb.innerHTML = "";
  (r.methods || []).forEach(m => {
    const tr = document.createElement("tr");
    if (m[1] !== "yes") tr.style.color = "var(--muted)";
    m.forEach(c => { const td = document.createElement("td"); td.textContent = c; tr.appendChild(td); });
    tb.appendChild(tr);
  });
  $("go").disabled = !((r.ports || []).length && (r.images || []).length);
  $("prov").disabled = !(r.ports || []).length;
  $("node").disabled = !(r.ports || []).length;
  suggestName(false);        // a name for a new tracker, unless one is typed
}

$("go").onclick = async () => {
  if (!confirm("Overwrite the firmware on " + $("port").selectedOptions[0].text
               + "?\n\nDo not unplug the board until it finishes.")) return;
  $("go").disabled = true;
  await api("/api/flash", {port: $("port").value, image: $("image").value});
};

$("gen").onclick = async () => {
  $("gen").disabled = true;
  try {
    const r = await api("/api/generate");
    if (r.phrase) { $("phrase").value = r.phrase; $("phrase").type = "text"; }
    else alert(r.error || "could not generate a passphrase");
  } finally { $("gen").disabled = false; }
};

// A random "word-trkr" in both name boxes. The callsign follows the name until
// one is typed into it, so two trackers do not both show as RTAK-TRACKER.
let autoCallsign = "";
async function suggestName(force) {
  if (!force && $("nodename").value.trim() !== "") return;
  const r = await api("/api/suggest-name");
  if (!r.name) return;
  $("nodename").value = r.name;
  if (force || $("callsign").value.trim() === "" || $("callsign").value === autoCallsign)
    $("callsign").value = r.name.slice(0, 23);
  autoCallsign = r.name.slice(0, 23);
}
$("suggest").onclick = () => suggestName(true);
$("nodename").addEventListener("input", () => {
  const cs = $("callsign");
  if (cs.value.trim() === "" || cs.value === autoCallsign) {
    autoCallsign = $("nodename").value.trim().slice(0, 23);
    cs.value = autoCallsign;
  }
});

$("prov").onclick = async () => {
  const port = $("port").selectedOptions[0].text;
  const haveKey = $("phrase").value.trim() !== "";
  const names = [$("nodename").value.trim() && ("node name '" + $("nodename").value.trim() + "'"),
                 $("callsign").value.trim() && ("callsign '" + $("callsign").value.trim() + "'")]
                .filter(Boolean).join(" and ");
  if (!confirm("Provision " + port + "?\n\n" +
      (haveKey ? "The passphrase will be written and verified by fingerprint."
               : "No passphrase given; only the names will be set.") +
      (names ? "\n\nSets " + names + "." : "")))
    return;
  $("prov").disabled = true;
  await api("/api/provision", {port: $("port").value,
                               passphrase: $("phrase").value,
                               node_name: $("nodename").value.trim(),
                               callsign: $("callsign").value.trim()});
};

function renderNode(metrics) {
  const rows = [];
  for (const [ns, fields] of Object.entries(metrics || {})) {
    rows.push("<tr><th colspan='2'>" + esc(ns) + "</th></tr>");
    for (const [k, v] of Object.entries(fields)) {
      rows.push("<tr><td>" + esc(k) + "</td><td class='key'>" +
        esc(String(v)) + "</td></tr>");
    }
  }
  $("nodetable").hidden = false;
  $("nodetable").querySelector("tbody").innerHTML = rows.join("");
}

$("node").onclick = async () => {
  $("node").disabled = true;
  $("nstatus").textContent = "reading…";
  $("nstatus").className = "status";
  try {
    const r = await api("/api/node", {port: $("port").value});
    if (r.error) {
      $("nstatus").textContent = r.error;
      $("nstatus").className = "status bad";
    } else {
      renderNode(r.metrics);
      $("nstatus").textContent = "read " + r.port;
      $("nstatus").className = "status good";
    }
  } finally {
    $("node").disabled = false;
  }
};

function setStatus(el, s) {
  el.textContent = s.status || "";
  el.className = "status" + (s.done === true ? " good" : s.done === false ? " bad" : "");
}

async function pollBoards() {
  const s = await api("/api/state");
  $("bar").style.width = (s.pct || 0) + "%";
  setStatus($("status"), s);
  setStatus($("pstatus"), s);
  $("warn").style.display = s.busy ? "block" : "none";
  $("go").disabled = s.busy;
  $("prov").disabled = s.busy;
  $("node").disabled = s.busy;
  const log = $("log");
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  log.textContent = (s.log || []).join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
}

// -- RNode firmware --------------------------------------------------------
let RNODE_BOARDS = [];
let RNODE_READY = false;
let RNODE_BUSY = false;

function selectedBoard() {
  return RNODE_BOARDS.find(b => b.id === $("iboard").value) || null;
}

function fillBands() {
  const b = selectedBoard();
  const sel = $("iband");
  sel.innerHTML = "";
  if (!b) return;
  b.bands.forEach(x => {
    const o = document.createElement("option");
    o.value = x.value; o.textContent = x.label; sel.appendChild(o);
  });
}

function setRnodeReady(ready) {
  RNODE_READY = !!ready;
  $("rgo").disabled = !RNODE_READY || RNODE_BUSY;
  $("igo").disabled = !RNODE_READY || RNODE_BUSY;
}

async function bootRnode() {
  const r = await api("/api/rnode/env");
  fill($("rport"), r.ports || [], r.port_hint || "no serial port found");
  $("rnote").textContent = r.note || "";
  RNODE_BOARDS = r.boards || [];
  const bs = $("iboard");
  bs.innerHTML = "";
  RNODE_BOARDS.forEach(b => {
    const o = document.createElement("option");
    o.value = b.id; o.textContent = b.label; bs.appendChild(o);
  });
  fillBands();
  let v = "latest firmware unknown";
  if (r.latest) {
    if (r.latest.version) {
      v = "latest RNode firmware " + r.latest.version +
          " (" + r.latest.boards + " boards)";
    } else if (r.latest.error) {
      v = "latest firmware check failed: " + r.latest.error;
    }
  }
  if (!r.tool) v += " · rnodeconf not installed";
  $("rversion").textContent = v;
  setRnodeReady((r.ports || []).length > 0 && r.tool);
}

$("iboard").onchange = fillBands;

$("rgo").onclick = async () => {
  const sel = $("rport").selectedOptions[0];
  const port = sel ? sel.text : "";
  if (!confirm("Update " + port + " to the latest RNode firmware?\n\n" +
               "Do not unplug the board until it finishes.")) return;
  $("rgo").disabled = true;
  const r = await api("/api/rnode/flash", {port: $("rport").value});
  if (r.error) {
    alert(r.error);
    setRnodeReady(RNODE_READY);
  }
};

$("igo").onclick = async () => {
  const board = selectedBoard();
  const portSel = $("rport").selectedOptions[0];
  const port = portSel ? portSel.text : "";
  const bandSel = $("iband").selectedOptions[0];
  const band = bandSel ? bandSel.textContent : "";
  const wipe = $("iwipe").checked;
  if (!board) { alert("choose a board model first"); return; }
  let msg = "Install " + board.label + " on " + port + "?\n\n" +
            "Band: " + band + "\n\nThis replaces the board's firmware";
  msg += wipe
    ? " and wipes the EEPROM, so its serial number and keys change."
    : ".";
  msg += "\n\nDo not unplug the board until it finishes.";
  if (!confirm(msg)) return;
  $("igo").disabled = true;
  const r = await api("/api/rnode/install", {
    port: $("rport").value,
    board: board.id,
    band: bandSel ? +bandSel.value : 0,
    wipe: wipe
  });
  if (r.error) {
    alert(r.error);
    setRnodeReady(RNODE_READY);
  }
};

async function pollRnode() {
  const s = await api("/api/rnode/state");
  RNODE_BUSY = !!s.busy;
  setStatus($("rstatus"), s);
  $("rwarn").style.display = RNODE_BUSY ? "block" : "none";
  const log = $("rlog");
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
  log.textContent = (s.log || []).join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
  if (RNODE_BUSY) {
    $("go").disabled = true;
    $("prov").disabled = true;
    $("node").disabled = true;
  }
  setRnodeReady(RNODE_READY);
}

// -- phones ----------------------------------------------------------------
const WORDS = {
  "waiting for the admin": ["waiting for you to allow it", "warn"],
  "sent": ["sent, no answer yet", "muted"], "not reached": ["not reached", "warn"],
  "pending": ["waiting for its PIN", "warn"],
  "scheduled": ["accepted, switches at the set time", "good"],
  "applied": ["switched", "good"], "switched": ["switched", "good"],
  "rejected": ["rejected", "bad"], "refused": ["refused", "bad"], "failed": ["failed", "bad"],
  "reverted": ["switched back by itself (heard nobody)", "bad"],
  "undone": ["undone by hand", "warn"],
  "push again": ["push again: the passphrase is not kept across a restart", "bad"],
};

function render(st) {
  $("hostkey").textContent = groups(st.host);
  $("mode").textContent = st.open ? "open to every phone"
    : "allow list: " + Object.keys(st.allow || {}).length;
  $("updated").textContent = "updated " + hhmm(Date.now() / 1000);
  const lp = st.last_push;
  $("lastpush").textContent = lp
    ? "Last push: revision " + lp.rev + " (" + (lp.keys || []).join(", ") + ")" +
      (lp.switch_at ? ", switch at " + hhmm(lp.switch_at) : ", each phone when it accepts") +
      (lp.keys && lp.keys.includes("passphrase") && !lp.passphrase_kept
        ? " — passphrase not kept since a restart" : "")
    : "No push yet.";
  const rows = [];
  const seen = new Set();
  for (const p of st.roster || []) {
    seen.add(p.phone);
    const waiting = p.state === "waiting for the admin";
    const [w, cls] = WORDS[p.state] || [p.state || "nothing pushed yet", "muted"];
    rows.push("<tr><td>" + esc(p.name) + "</td><td class='key'>" + esc(groups(p.phone)) +
      "</td><td>" + (p.connected ? "<span class='good'>connected</span>" : "<span class='muted'>away</span>") +
      "</td><td><span class='" + cls + "'>" + esc(w) + "</span>" +
      (p.rev ? " <span class='muted'>(rev " + p.rev + ")</span>" : "") +
      (p.detail && !p.detail.startsWith(w) && !w.startsWith(p.detail)
        ? "<div class='note'>" + esc(p.detail) + "</div>" : "") + "</td><td>" +
      (waiting ? "<button class='primary' data-allow='" + esc(p.phone) + "'>Allow</button>"
               : "<button class='danger' data-revoke='" + esc(p.phone) + "'>Revoke</button>") + "</td></tr>");
  }
  for (const [id, name] of Object.entries(st.allow || {})) {
    if (seen.has(id)) continue;
    rows.push("<tr><td>" + esc(name || "—") + "</td><td class='key'>" + esc(groups(id)) +
      "</td><td class='muted'>not connected yet</td><td class='muted'>allowed</td><td>" +
      "<button class='danger' data-revoke='" + esc(id) + "'>Revoke</button></td></tr>");
  }
  $("phonelist").innerHTML = rows.length ? rows.join("") :
    "<tr><td colspan='5' class='muted'>No phones yet. Phones add this server from its code (below).</td></tr>";
}

async function refresh() {
  const st = await api("/api/status");
  if (!st.error) render(st);
}

function say(text, cls) { $("msg").className = cls || ""; $("msg").textContent = text; }

$("phonelist").addEventListener("click", async (e) => {
  const allow = e.target.dataset.allow, revoke = e.target.dataset.revoke;
  if (revoke && !confirm("Revoke " + groups(revoke) + "? It is disconnected and sent nothing more.")) return;
  if (allow || revoke) {
    e.target.disabled = true;
    const r = await api(allow ? "/api/allow" : "/api/revoke", {phone: allow || revoke});
    if (r.error) alert(r.error);
    refresh();
  }
});

$("aheadBtn").addEventListener("click", async () => {
  const r = await api("/api/allow", {phone: $("aheadId").value});
  if (r.error) alert(r.error); else $("aheadId").value = "";
  refresh();
});

$("genpass").addEventListener("click", async () => {
  const r = await api("/api/passphrase");
  if (r.error) { $("passbits").textContent = r.error; return; }
  // Shown so it can be read out; it is only a suggestion until Push.
  $("pass").type = $("pass2").type = "text";
  $("pass").value = $("pass2").value = r.phrase;
  $("passbits").textContent = "≈" + Math.round(r.bits) + " bits (" + r.words +
    " words) — not sent until you push";
});

$("pushBtn").addEventListener("click", async () => {
  const s = {};
  if ($("preset").value) s.lora_preset = $("preset").value;
  if ($("freq").value.trim()) {
    const f = parseFloat($("freq").value);
    if (isNaN(f)) return say("The frequency must be a number of MHz", "bad");
    s.lora_freq_mhz = f.toFixed(3);
  }
  if ($("dbm").value.trim()) {
    const d = Number($("dbm").value);
    if (!Number.isInteger(d)) return say("The power must be a whole number of dBm", "bad");
    s.lora_tx_dbm = d;
  }
  const cov = {};
  if ($("fmmhz").value.trim()) cov.fm_mhz = $("fmmhz").value.trim();
  if ($("fmw").value.trim()) cov.fm_w = $("fmw").value.trim();
  if ($("height").value.trim()) cov.tx_height_m = $("height").value.trim();
  if (Object.keys(cov).length) s.coverage = cov;
  const pass = $("pass").value;
  if (pass !== $("pass2").value) return say("The two passphrases do not match; nothing pushed.", "bad");
  const mins = parseFloat($("mins").value || "0");
  if (isNaN(mins) || mins < 0) return say("Minutes must be 0 or more", "bad");
  const what = Object.keys(s).concat(pass ? ["passphrase"] : []);
  if (!what.length) return say("Fill in at least one setting to push.", "bad");
  if (!confirm("Push " + what.join(", ") + " to every allowed phone" +
      (mins > 0 ? ", switching in " + mins + " min?" : ", each switching when it accepts?"))) return;
  $("pushBtn").disabled = true;
  const r = await api("/api/push", {settings: s, passphrase: pass || null,
                                    switch_in_s: mins > 0 ? Math.round(mins * 60) : null});
  $("pushBtn").disabled = false;
  if (r.error) return say(r.error, "bad");
  $("pass").value = $("pass2").value = "";
  $("pass").type = $("pass2").type = "password";
  if ($("passbits")) $("passbits").textContent = "";
  say("Pushed revision " + r.rev + ".", "good");
  refresh();
});

$("cardBtn").addEventListener("click", async () => {
  const r = await api("/api/card", {addr: $("addr").value});
  if (r.error) { $("card").innerHTML = "<p class='bad'>" + esc(r.error) + "</p>"; return; }
  $("card").innerHTML = (r.svg ? "<div class='qr'>" + r.svg + "</div>"
      : "<p class='note'>Install qrencode on the server to show this as a QR code.</p>") +
    "<p class='code'>" + esc(r.card) + "</p>";
});

if (!token) { $("locked").style.display = "block"; $("app").style.display = "none"; }
else {
  bootBoards(); bootRnode(); refresh(); uplinkStatus(); meshStatus();
  setInterval(() => { pollBoards(); pollRnode(); refresh(); uplinkStatus(); meshStatus(); }, 1500);
}
</script>
</body>
</html>
"""
