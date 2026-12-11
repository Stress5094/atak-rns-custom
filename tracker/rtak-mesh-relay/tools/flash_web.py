#!/usr/bin/env python3
"""A browser front end for flashing a tracker from a laptop.

WHY A BROWSER AND NOT A NATIVE WINDOW. On this machine the system interpreter
has GTK bindings but no pyserial, and a venv had pyserial but no GTK; tkinter
could not load at all (libtk8.6.so absent). A browser UI needs no toolkit.

LINUX AND WINDOWS. The server, the page and the protocol are the same on both.
On Linux the serial transport can be the stdlib `PosixSerialPort`, so a bare
`python3` works. On Windows there is no termios, so the transport is pyserial:

    pip install pyserial
    python tools\flash_web.py

The page then lists COM ports, with the Espressif native-USB board first. DTR
and RTS go through pyserial's `dtr`/`rts`, which are the same control lines.

IT BINDS TO 127.0.0.1 AND THAT IS NOT NEGOTIABLE. This page overwrites the
firmware of whatever board is plugged in. It must not be reachable from the
network, so there is no --host option to point it at 0.0.0.0.

A page on any other origin can still POST to localhost without being able to
read the response, so a one-shot token is generated at startup and embedded in
the page. A drive-by request cannot read it, so it cannot start a flash.

WHAT IT DOES NOT DO: it offers USB only. The method policy lives in
fw_update.py and the wireless methods cannot work yet (no OTA receiver in the
firmware), so presenting them as buttons would be a lie. They are shown,
greyed, with the reason.
"""

import hmac
import http.server
import json
import os
import secrets
import socketserver
import sys
import threading
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import esp_flash                                            # noqa: E402
import fw_update                                            # noqa: E402
import provision                                            # noqa: E402

HOST = "127.0.0.1"
DEFAULT_PORT = 8713

# Where a freshly built image shows up, plus the image bundled in the app so a
# checkout with no PlatformIO build still has something to flash. Listed
# server-side; the browser names one and the server refuses anything not in
# the CURRENT list, so the page can never ask for an arbitrary path. (It used
# to send a list INDEX, looked up in a freshly re-sorted list: plugging in a
# second board between loading the page and pressing Flash shifted the order,
# and the flash went to a different device.) A frozen PyInstaller build looks beside the exe and in
# its bundled data directory too.
_HERE = os.path.dirname(os.path.abspath(__file__))


def _image_globs():
    globs = [
        os.path.join(_HERE, "..", "..", "microReticulum_Firmware", ".pio",
                     "build", "*", "*.bin"),
        # Merged layout: the app's bundled firmware under <repo>/app/...
        os.path.join(_HERE, "..", "..", "..", "app",
                     "src", "main", "assets", "firmware", "*.bin"),
        # Pre-merge layout: the app as a sibling clone under rtak-bridge/.
        os.path.join(_HERE, "..", "..", "..", "rtak-bridge", "rtak-public", "app",
                     "src", "main", "assets", "firmware", "*.bin"),
    ]
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
        meipass = getattr(sys, "_MEIPASS", base)
        globs = [os.path.join(base, "firmware", "*.bin"),
                 os.path.join(meipass, "firmware", "*.bin")] + globs
    return tuple(globs)


IMAGE_GLOBS = _image_globs()

TOKEN = secrets.token_urlsafe(24)


class State(object):
    """Shared between the HTTP threads and the one flashing thread."""

    def __init__(self):
        self.lock = threading.Lock()
        self.busy = False
        self.status = "idle"
        self.pct = 0
        self.log = []
        self.done = None          # None while running, else True/False

    def snapshot(self):
        with self.lock:
            return {
                "busy": self.busy,
                "status": self.status,
                "pct": self.pct,
                "log": list(self.log),
                "done": self.done,
            }

    def emit(self, msg):
        # The same words the CLI prints. A GUI with its own vocabulary makes
        # a bug report impossible to match against a terminal transcript.
        with self.lock:
            self.log.append(msg)
            lowered = msg.lower()
            for needle, phase in (
                    ("entering download mode", "entering download mode"),
                    ("synced; chip", "synced"),
                    ("erasing", "erasing flash (this pauses)"),
                    ("writing", "writing"),
                    ("md5 match", "verified"),
                    ("md5 mismatch", "VERIFY FAILED"),
                    ("resetting", "resetting"),
                    ("sending firmware hash", "sending firmware hash"),
                    ("commissioned", "done"),
                    ("staging ", "staging settings"),
                    ("committed", "committed"),
                    ("rebooting", "rebooting"),
                    ("mismatch --", "PROVISION MISMATCH"),
                    ("match --", "provisioned (key matched)"),
                    ("did not report a fingerprint", "provisioned (fingerprint pending)"),
                    ("error:", "failed")):
                if needle in lowered:
                    self.status = phase
                    break
        sys.stderr.write(msg + "\n")

    def progress(self, seq, blocks):
        with self.lock:
            self.pct = int(100.0 * seq / max(1, blocks))
            self.status = "writing (%d/%d blocks)" % (seq, blocks)


STATE = State()


def claim(first_line):
    """Mark STATE busy for a new job, atomically. False if a job is running.

    One locked check-and-set: checking under the lock and setting under a
    second acquisition let two quick clicks both pass the check."""
    with STATE.lock:
        if STATE.busy:
            return False
        STATE.busy = True
        STATE.done = None
        STATE.pct = 0
        STATE.status = "starting"
        STATE.log = [first_line]
        return True


def pick(listed, wanted):
    """`wanted` if it is in `listed` right now, else None. Nothing else is
    ever opened: not a path the page made up, and not whatever happens to sit
    at a position in a list that has changed since the page loaded."""
    if isinstance(wanted, str) and wanted in listed:
        return wanted
    return None


def host_ok(host_header):
    """Only a loopback Host. A page that DNS-rebinds its own name to 127.0.0.1
    reaches this server with its own name in Host, and must not be served the
    page (which carries the token)."""
    host = (host_header or "").rsplit(":", 1)[0].strip("[]")
    return host in ("127.0.0.1", "localhost", "::1")


def token_ok(given):
    """Constant-time, so the token cannot be recovered a byte at a time."""
    return hmac.compare_digest((given or "").encode("utf-8"),
                               TOKEN.encode("utf-8"))


def port_hint():
    """Why the port list may be empty, in words the page can show."""
    try:
        import serial       # noqa: F401
        return ""
    except ImportError:
        if os.name == "nt":
            return ("Windows has no built-in serial transport: run "
                    "pip install pyserial, then reload this page.")
        return ""


def images():
    import glob
    out = []
    seen = set()
    for pat in IMAGE_GLOBS:
        for p in glob.glob(pat):
            p = os.path.normpath(p)
            if p in seen:
                continue
            seen.add(p)
            if fw_update.is_app_image(p):
                out.append(p)
    out.sort(key=lambda p: -os.path.getmtime(p))
    return out


class Args(object):
    """What esp_flash.commission expects, without argparse."""

    def __init__(self, port, image, app_offset="0x10000"):
        self.port = port
        self.spec = ["%s=%s" % (app_offset, image)]
        self.app_offset = app_offset


def flash_worker(port, image):
    try:
        rc = esp_flash.commission(Args(port, image),
                                  log=STATE.emit, progress=STATE.progress)
    except Exception as e:                      # a crash is still an outcome
        STATE.emit("error: %s: %s" % (type(e).__name__, e))
        rc = 1
    with STATE.lock:
        STATE.busy = False
        STATE.done = (rc == 0)
        STATE.pct = 100 if rc == 0 else STATE.pct
        STATE.status = "done" if rc == 0 else "failed"


def provision_worker(port, passphrase, node_name, callsign, port_factory=None):
    """Provision a RUNNING board: mesh key + name, then prove it by fingerprint.

    Unlike flashing this does not touch the ROM bootloader -- it speaks the
    node's KISS provisioning protocol over a normal USB CDC port, the same way
    the CLI's `provision.py mesh` does. `provision.provision_mesh` is the one
    code path for both, so the fingerprint check is the same here as on the
    command line and on the phone.

    `port_factory` exists only for the self-test: in production the default
    reopens `port` through the same transport the flasher uses.
    """
    factory = port_factory or (lambda: esp_flash.open_port(port))
    dev = None
    try:
        dev = provision.Device(factory)
        rc = provision.provision_mesh(dev, passphrase,
                                      node_name=node_name or None,
                                      callsign=callsign or None,
                                      emit=STATE.emit)
    except Exception as e:                      # a crash is still an outcome
        STATE.emit("error: %s: %s" % (type(e).__name__, e))
        rc = 1
    finally:
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass
    with STATE.lock:
        STATE.busy = False
        STATE.done = (rc == 0)
        STATE.status = "provisioned" if rc == 0 else "provision failed"


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>Tracker Flasher</title>
<style>
 :root{--bg:#14161a;--fg:#e8eaed;--mut:#9aa0a6;--line:#2a2e35;--ok:#1f9d55;
       --bad:#d93025;--acc:#4f7cff}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--fg);
      font:14px/1.5 ui-sans-serif,system-ui,sans-serif;padding:24px}
 h1{font-size:18px;margin:0 0 4px}
 .sub{color:var(--mut);margin-bottom:20px}
 .card{border:1px solid var(--line);border-radius:10px;padding:16px;
       margin-bottom:16px;background:#191c21}
 label{display:block;color:var(--mut);font-size:12px;margin-bottom:4px}
 select,button,input{font:inherit}
 select,input{width:100%;padding:8px;background:#111317;color:var(--fg);
        border:1px solid var(--line);border-radius:6px;margin-bottom:12px}
 button{padding:10px 18px;border-radius:6px;border:0;background:var(--acc);
        color:#fff;cursor:pointer;font-weight:600}
 button[disabled]{background:#3a3f49;color:#8a8f98;cursor:not-allowed}
 .row{display:flex;gap:8px;align-items:flex-start}
 .row input{flex:1}
 .row button{margin-bottom:12px;padding:8px 14px}
 button.sec{background:#3a3f49;color:#e8eaed}
 .bar{height:8px;background:#111317;border-radius:99px;overflow:hidden;
      margin:12px 0 6px}
 .bar>i{display:block;height:100%;width:0;background:var(--acc);
        transition:width .3s}
 .status{font-variant-numeric:tabular-nums}
 pre{background:#0e1014;border:1px solid var(--line);border-radius:8px;
     padding:12px;max-height:280px;overflow:auto;white-space:pre-wrap;
     font:12px/1.5 ui-monospace,monospace;margin:0}
 table{border-collapse:collapse;width:100%;font-size:13px}
 td,th{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line)}
 th{color:var(--mut);font-weight:500}
 tr.off{color:#6b7078}
 .warn{background:#2a1d10;border:1px solid #5a3a12;color:#f5c77e;
       padding:10px 12px;border-radius:8px;margin-top:12px;display:none}
 .ok{color:var(--ok)} .bad{color:var(--bad)}
</style></head><body>
<h1>Tracker Flasher</h1>
<div class="sub">USB over the ESP32 ROM bootloader &mdash; the only method that
can recover a board that will not boot.</div>

<div class="card">
  <label for="port">Serial port</label>
  <select id="port"></select>
  <label for="image">Firmware image</label>
  <select id="image"></select>
  <button id="go">Flash</button>
  <div class="warn" id="warn">Writing. <b>Do not unplug the board.</b>
    An interrupted write leaves it unbootable &mdash; recoverable only over USB.</div>
  <div class="bar"><i id="bar"></i></div>
  <div class="status" id="status">idle</div>
</div>

<div class="card">
  <label>Provision the board's mesh key &mdash; after flashing, or on any running
  board. The node must be running its firmware (a normal USB port), not in
  download mode. The passphrase is written and then proven by fingerprint, so
  a wrong key cannot look healthy.</label>
  <div class="row">
    <input id="phrase" type="password" autocomplete="off"
           placeholder="mesh passphrase (blank = leave the key unchanged)">
    <button id="gen" class="sec" type="button">Generate</button>
  </div>
  <label for="nodename">Node name</label>
  <input id="nodename" type="text" placeholder="e.g. RTAK-RELAY-V4">
  <label for="callsign">Callsign (optional)</label>
  <input id="callsign" type="text" placeholder="optional">
  <button id="prov">Provision</button>
  <div class="status" id="pstatus">idle</div>
</div>

<div class="card">
  <label>Update methods</label>
  <table id="methods"><thead><tr><th>method</th><th>works</th>
    <th>recovers a brick</th><th>no cable</th><th>transfer</th><th>note</th>
  </tr></thead><tbody></tbody></table>
</div>

<div class="card"><label>Log</label><pre id="log"></pre></div>

<script>
const TOKEN = "__TOKEN__";
const $ = id => document.getElementById(id);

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

async function boot() {
  const r = await fetch("/api/env").then(r => r.json());
  fill($("port"), r.ports,
       r.port_hint || "no board found — plug one in and reload");
  fill($("image"), r.images, "no built image found",
       r.images.map(p => p.split(/[\\/]/).slice(-3).join("/")));
  const tb = $("methods").querySelector("tbody");
  tb.innerHTML = "";
  r.methods.forEach(m => {
    const tr = document.createElement("tr");
    if (m[1] !== "yes") tr.className = "off";
    m.forEach(c => { const td = document.createElement("td");
                     td.textContent = c; tr.appendChild(td); });
    tb.appendChild(tr);
  });
  $("go").disabled = !(r.ports.length && r.images.length);
  $("prov").disabled = !r.ports.length;
}

$("gen").onclick = async () => {
  $("gen").disabled = true;
  try {
    const r = await fetch("/api/generate").then(r => r.json());
    if (r.phrase) { $("phrase").value = r.phrase; $("phrase").type = "text"; }
    else { alert(r.error || "could not generate a passphrase"); }
  } finally { $("gen").disabled = false; }
};

$("prov").onclick = async () => {
  const port = $("port").selectedOptions[0].text;
  const haveKey = $("phrase").value.trim() !== "";
  if (!confirm("Provision " + port + "?\n\n" +
      (haveKey ? "The passphrase will be written and verified by fingerprint."
               : "No passphrase given; only the node name / callsign will be set.")))
    return;
  $("prov").disabled = true;
  await fetch("/api/provision", {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Token": TOKEN},
    body: JSON.stringify({port: $("port").value,
                          passphrase: $("phrase").value,
                          node_name: $("nodename").value.trim(),
                          callsign: $("callsign").value.trim()})
  });
};

$("go").onclick = async () => {
  if (!confirm("Overwrite the firmware on " + $("port").selectedOptions[0].text
               + "?\n\nDo not unplug the board until it finishes.")) return;
  $("go").disabled = true;
  await fetch("/api/flash", {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Token": TOKEN},
    body: JSON.stringify({port: $("port").value,
                          image: $("image").value})
  });
};

async function poll() {
  try {
    const s = await fetch("/api/state").then(r => r.json());
    $("bar").style.width = s.pct + "%";
    $("status").textContent = s.status;
    $("status").className = "status" +
      (s.done === true ? " ok" : s.done === false ? " bad" : "");
    $("warn").style.display = s.busy ? "block" : "none";
    $("go").disabled = s.busy;
    $("pstatus").textContent = s.status;
    $("pstatus").className = "status" +
      (s.done === true ? " ok" : s.done === false ? " bad" : "");
    $("prov").disabled = s.busy;
    const log = $("log");
    const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
    log.textContent = s.log.join("\n");
    if (atEnd) log.scrollTop = log.scrollHeight;
  } catch (e) { $("status").textContent = "server gone"; }
  setTimeout(poll, 500);
}
boot(); poll();
</script></body></html>
"""


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "rtak-flash/1.0"

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # This page drives hardware; it has no business being framed or
        # sniffed into another type.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass                      # the flashing log is the interesting one

    def do_GET(self):
        if not host_ok(self.headers.get("Host")):
            return self._send(403, {"error": "open this page as http://127.0.0.1:PORT/"})
        if self.path == "/":
            return self._send(200, PAGE.replace("__TOKEN__", TOKEN),
                              "text/html; charset=utf-8")
        if self.path == "/api/env":
            imgs = images()
            n = os.path.getsize(imgs[0]) if imgs else None
            return self._send(200, {
                "ports": esp_flash.candidate_ports(),
                "port_hint": port_hint(),
                "images": imgs,
                "methods": [list(r) for r in fw_update.describe_methods(n)],
            })
        if self.path == "/api/state":
            return self._send(200, STATE.snapshot())
        if self.path == "/api/generate":
            try:
                phrase, bits = provision.new_passphrase()
                return self._send(200, {"phrase": phrase, "bits": int(bits)})
            except Exception as e:
                # The generator borrows the phone app's wordlist; without the
                # app checkout next to this one it is a useful error, not a crash.
                return self._send(500, {"error": "generate failed: %s" % e})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not host_ok(self.headers.get("Host")):
            return self._send(403, {"error": "open this page as http://127.0.0.1:PORT/"})
        if self.path == "/api/provision":
            return self._post_provision()
        if self.path != "/api/flash":
            return self._send(404, {"error": "not found"})
        # A page on another origin can POST here but cannot read the token out
        # of our page, so this is what stops a drive-by flashing a board.
        if not token_ok(self.headers.get("X-Token")):
            return self._send(403, {"error": "bad or missing token"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception as e:
            return self._send(400, {"error": "bad request: %s" % e})

        port = pick(esp_flash.candidate_ports(), req.get("port"))
        image = pick(images(), req.get("image"))
        if port is None or image is None:
            return self._send(400, {"error": "no such port or image (reload the page)"})
        if not claim("flashing %s to %s" % (os.path.basename(image), port)):
            return self._send(409, {"error": "already flashing"})
        threading.Thread(target=flash_worker, args=(port, image),
                         daemon=True).start()
        return self._send(202, {"started": True})

    def _post_provision(self):
        # Same origin-token guard as flashing: provisioning writes a network
        # key to whatever board is plugged in, so a drive-by must be refused.
        if not token_ok(self.headers.get("X-Token")):
            return self._send(403, {"error": "bad or missing token"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception as e:
            return self._send(400, {"error": "bad request: %s" % e})

        port = pick(esp_flash.candidate_ports(), req.get("port"))
        if port is None:
            return self._send(400, {"error": "no such port (reload the page)"})

        passphrase = str(req.get("passphrase") or "")
        node_name = str(req.get("node_name") or "").strip()
        callsign = str(req.get("callsign") or "").strip()
        if not passphrase and not node_name and not callsign:
            return self._send(400, {
                "error": "nothing to do: enter a passphrase and/or a node name"})

        if not claim("provisioning %s" % port):
            return self._send(409, {"error": "already flashing or provisioning"})
        threading.Thread(target=provision_worker,
                         args=(port, passphrase, node_name, callsign),
                         daemon=True).start()
        return self._send(202, {"started": True})


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", type=int, default=DEFAULT_PORT,
                   help="TCP port for the UI (default %d)" % DEFAULT_PORT)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args(argv)

    if a.selftest:
        return selftest()

    url = "http://%s:%d/" % (HOST, a.port)
    try:
        srv = Server((HOST, a.port), Handler)
    except OSError as e:
        # A double-clicked exe has no terminal to read an error from, and a
        # second copy is a normal mistake. Fall back to a free port and open
        # the URL that actually works.
        sys.stderr.write("port %d unavailable (%s); using a free port\n"
                         % (a.port, e))
        srv = Server((HOST, 0), Handler)
    port = srv.server_address[1]
    url = "http://%s:%d/" % (HOST, port)
    sys.stderr.write("tracker flasher on %s  (localhost only)\n" % url)
    sys.stderr.write("ports: %s\n" % (esp_flash.candidate_ports() or "none"))
    hint = port_hint()
    if hint:
        sys.stderr.write(hint + "\n")
    if not a.no_browser:
        threading.Thread(target=lambda: webbrowser.open(url),
                         daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("\nstopped\n")
    return 0


def selftest():
    """Exercises the server over a real socket. No board required."""
    import urllib.error
    import urllib.request
    bad = 0

    def ok(cond, what):
        nonlocal bad
        if not cond:
            bad += 1
            print("  FAIL %s" % what)

    srv = Server((HOST, 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://%s:%d" % (HOST, srv.server_address[1])

    page = urllib.request.urlopen(base + "/").read().decode()
    ok("Tracker Flasher" in page, "page is served")
    ok(TOKEN in page, "token is embedded for same-origin JS")
    ok("Do not unplug" in page, "the interrupted-write warning is present")

    env = json.loads(urllib.request.urlopen(base + "/api/env").read())
    ok("ports" in env and "images" in env, "env lists ports and images")
    def serial_name(p):
        return (p.upper().startswith("COM") if os.name == "nt"
                else p.startswith("/dev/tty"))
    ok(all(serial_name(p) for p in env["ports"]),
       "only serial devices are offered")
    if os.name != "nt":
        ok(not any("ttyS" in p for p in env["ports"]),
           "legacy ttyS ports are filtered out, not offered as choices")
    ok(env["images"], "at least one app image is offered")
    ok(not any(os.path.basename(p) in fw_update.NOT_APP_IMAGES
               for p in env["images"]),
       "the bootloader and partition table are NOT offered as app images")
    ok(all(fw_update.is_app_image(p) for p in env["images"]),
       "every offer is an app")
    # The reason the name/size guards exist: the hash validator accepts the
    # bootloader, so it cannot be the only check.
    boots = [p for p in __import__("glob").glob(IMAGE_GLOBS[0])
             if os.path.basename(p) == "bootloader.bin"]
    if boots:
        with open(boots[0], "rb") as f:
            raw = f.read()
        accepted = True
        try:
            esp_flash.esp_image_sha256(raw)
        except Exception:
            accepted = False
        ok(accepted, "bootloader.bin really does pass the hash validator")
        ok(not fw_update.is_app_image(boots[0]),
           "and is still rejected as an app image")

    usb = [m for m in env["methods"] if m[0].startswith("usb")]
    ok(usb and usb[0][1] == "yes", "usb is reported as working")
    ok(all(m[1] == "NO" for m in env["methods"]
           if not m[0].startswith("usb")),
       "wireless methods are reported as not working")

    st = json.loads(urllib.request.urlopen(base + "/api/state").read())
    ok(st["busy"] is False and st["status"] == "idle", "starts idle")

    # The generate endpoint needs the phone app's wordlist, which is a sibling
    # checkout in the normal layout; it must return a real dash-joined phrase.
    gen = json.loads(urllib.request.urlopen(base + "/api/generate").read())
    ok(isinstance(gen.get("phrase"), str) and "-" in gen.get("phrase", ""),
       "generate returns a dash-joined passphrase")

    def post(body, token=TOKEN, path="/api/flash"):
        # token=None must OMIT the header, not send a None value: that is what
        # a drive-by request actually looks like.
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Token"] = token
        req = urllib.request.Request(
            base + path, data=json.dumps(body).encode(),
            headers=headers, method="POST")
        try:
            return urllib.request.urlopen(req).status
        except urllib.error.HTTPError as e:
            return e.code

    # The guard that matters: a page from another origin can POST here, but
    # cannot read our token, so it must be refused.
    img0 = env["images"][0] if env["images"] else ""
    ok(post({"port": "/dev/ttyNOPE", "image": img0}, token="wrong") == 403,
       "a request without the token is refused")
    ok(post({"port": "/dev/ttyNOPE", "image": img0}, token=None) == 403,
       "a request with no token at all is refused")
    ok(post({"port": "/dev/ttyNOPE", "image": img0}, token=TOKEN[:-1]) == 403,
       "a token one character short is refused")
    # Names are validated against the CURRENT lists, so no arbitrary path or
    # device can be asked for, and nothing is chosen by a stale list position.
    ok(post({"port": "/dev/ttyNOPE", "image": img0}) == 400,
       "a port not in the current list is refused")
    ok(post({"port": "/dev/ttyNOPE", "image": "/etc/passwd"}) == 400,
       "an image not in the current list is refused")
    ok(post({"port_index": 0, "image_index": 0}) == 400,
       "the old index form is refused, not guessed at")
    ok(post({}) == 400, "a request naming nothing is refused")

    # DNS rebinding: a hostile page whose name now resolves to 127.0.0.1 sends
    # its own name in Host. It must not get the page (which holds the token).
    def get_status(path, host):
        req = urllib.request.Request(base + path, headers={"Host": host})
        try:
            return urllib.request.urlopen(req).status
        except urllib.error.HTTPError as e:
            return e.code
    ok(get_status("/", "evil.example:%d" % srv.server_address[1]) == 403,
       "a rebound Host does not get the page")
    ok(get_status("/api/env", "evil.example") == 403,
       "nor the API")
    ok(get_status("/", "localhost:%d" % srv.server_address[1]) == 200,
       "localhost still works")
    ok(json.loads(urllib.request.urlopen(base + "/api/state").read())["busy"]
       is False, "none of those started a flash")

    # Provision carries the same origin-token guard and index validation: it
    # writes a network key, so a drive-by must be refused exactly as a flash.
    ok(post({"port": "/dev/ttyNOPE", "passphrase": "x"},
            token="wrong", path="/api/provision") == 403,
       "provision without the token is refused")
    ok(post({"port": "/dev/ttyNOPE", "passphrase": "x"},
            token=None, path="/api/provision") == 403,
       "provision with no token at all is refused")
    ok(post({"port": "/dev/ttyNOPE", "passphrase": "x"},
            path="/api/provision") == 400,
       "a port not in the current list is refused for provision")
    ok(post({}, path="/api/provision") == 400,
       "a provision request naming nothing is refused")
    ok(json.loads(urllib.request.urlopen(base + "/api/state").read())["busy"]
       is False, "none of those started a provision")

    # A provision worker that cannot open a port still surfaces a failure and
    # never leaves the server stuck busy.
    class _Boom(object):
        def __init__(self):
            raise OSError("no such board")
    provision_worker("nowhere", "k", "n", "", port_factory=_Boom)
    st = STATE.snapshot()
    ok(st["busy"] is False and st["done"] is False and
       "provision" in st["status"], "a failed provision is surfaced, not stuck")
    STATE.status = "idle"
    STATE.log = []

    # Two claims at once: exactly one wins (the check-then-set race).
    import threading as _t
    wins = []
    barrier = _t.Barrier(8)
    def racer():
        barrier.wait()
        wins.append(claim("race"))
    ts = [_t.Thread(target=racer) for _ in range(8)]
    for t in ts: t.start()
    for t in ts: t.join()
    ok(wins.count(True) == 1, "exactly one of eight simultaneous claims wins")
    with STATE.lock:
        STATE.busy = False
        STATE.status = "idle"
        STATE.log = []
    ok(pick(["a", "b"], "b") == "b" and pick(["a"], "b") is None
       and pick(["a"], 0) is None, "pick only returns a listed name")

    ok(urllib.request.urlopen(base + "/api/state").headers
       .get("X-Frame-Options") == "DENY", "the UI refuses to be framed")

    # Status phrasing comes from the CLI's own words.
    s = State()
    s.emit("erasing 0x1e3800 bytes at 0x10000 (this pauses)")
    ok(s.snapshot()["status"].startswith("erasing"), "erase is surfaced")
    s.emit("  md5 MATCH")
    ok(s.snapshot()["status"] == "verified", "verification is surfaced")
    s.emit("error: unrecognised chip (magic 0x00000000); refusing to write")
    ok(s.snapshot()["status"] == "failed", "a refusal is surfaced as failure")
    s.progress(32, 64)
    ok(s.snapshot()["pct"] == 50, "progress is a percentage")

    # Provision phases come from provision.py's own words, like the flash ones.
    s.emit("staging Mesh Relay/Network Passphrase [secret]")
    ok(s.snapshot()["status"] == "staging settings", "provision staging is surfaced")
    s.emit("MATCH -- node provisioned and holding the right key")
    ok(s.snapshot()["status"] == "provisioned (key matched)",
       "a key match is surfaced as provisioned")
    s.emit("MISMATCH -- the node is on a different key")
    ok(s.snapshot()["status"] == "PROVISION MISMATCH",
       "a key mismatch is surfaced as a failure")

    srv.shutdown()
    print("flash_web self-test: %d failures" % bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
