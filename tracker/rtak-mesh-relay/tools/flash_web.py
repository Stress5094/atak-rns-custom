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

HOST = "127.0.0.1"
DEFAULT_PORT = 8713

# Where a freshly built image shows up, plus the image bundled in the app so a
# checkout with no PlatformIO build still has something to flash. Listed
# server-side and chosen by INDEX from the browser, so the page can never ask
# for an arbitrary path. A frozen PyInstaller build looks beside the exe and in
# its bundled data directory too.
_HERE = os.path.dirname(os.path.abspath(__file__))


def _image_globs():
    globs = [
        os.path.join(_HERE, "..", "..", "microReticulum_Firmware", ".pio",
                     "build", "*", "*.bin"),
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
 select,button{font:inherit}
 select{width:100%;padding:8px;background:#111317;color:var(--fg);
        border:1px solid var(--line);border-radius:6px;margin-bottom:12px}
 button{padding:10px 18px;border-radius:6px;border:0;background:var(--acc);
        color:#fff;cursor:pointer;font-weight:600}
 button[disabled]{background:#3a3f49;color:#8a8f98;cursor:not-allowed}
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
  <label>Update methods</label>
  <table id="methods"><thead><tr><th>method</th><th>works</th>
    <th>recovers a brick</th><th>no cable</th><th>transfer</th><th>note</th>
  </tr></thead><tbody></tbody></table>
</div>

<div class="card"><label>Log</label><pre id="log"></pre></div>

<script>
const TOKEN = "__TOKEN__";
const $ = id => document.getElementById(id);

function fill(sel, items, empty) {
  sel.innerHTML = "";
  if (!items.length) {
    const o = document.createElement("option");
    o.textContent = empty; o.disabled = true; sel.appendChild(o);
    return;
  }
  items.forEach((t, i) => {
    const o = document.createElement("option");
    o.value = i; o.textContent = t; sel.appendChild(o);
  });
}

async function boot() {
  const r = await fetch("/api/env").then(r => r.json());
  fill($("port"), r.ports,
       r.port_hint || "no board found — plug one in and reload");
  fill($("image"), r.images.map(p => p.split(/[\\/]/).slice(-3).join("/")),
       "no built image found");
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
}

$("go").onclick = async () => {
  if (!confirm("Overwrite the firmware on " + $("port").selectedOptions[0].text
               + "?\n\nDo not unplug the board until it finishes.")) return;
  $("go").disabled = true;
  await fetch("/api/flash", {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Token": TOKEN},
    body: JSON.stringify({port_index: +$("port").value,
                          image_index: +$("image").value})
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
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/api/flash":
            return self._send(404, {"error": "not found"})
        # A page on another origin can POST here but cannot read the token out
        # of our page, so this is what stops a drive-by flashing a board.
        if self.headers.get("X-Token") != TOKEN:
            return self._send(403, {"error": "bad or missing token"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception as e:
            return self._send(400, {"error": "bad request: %s" % e})

        with STATE.lock:
            if STATE.busy:
                return self._send(409, {"error": "already flashing"})

        ports, imgs = esp_flash.candidate_ports(), images()
        try:
            port = ports[int(req["port_index"])]
            image = imgs[int(req["image_index"])]
        except Exception:
            return self._send(400, {"error": "no such port or image"})

        with STATE.lock:
            STATE.busy = True
            STATE.done = None
            STATE.pct = 0
            STATE.status = "starting"
            STATE.log = ["flashing %s to %s" % (os.path.basename(image), port)]
        threading.Thread(target=flash_worker, args=(port, image),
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

    def post(body, token=TOKEN):
        # token=None must OMIT the header, not send a None value: that is what
        # a drive-by request actually looks like.
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Token"] = token
        req = urllib.request.Request(
            base + "/api/flash", data=json.dumps(body).encode(),
            headers=headers, method="POST")
        try:
            return urllib.request.urlopen(req).status
        except urllib.error.HTTPError as e:
            return e.code

    # The guard that matters: a page from another origin can POST here, but
    # cannot read our token, so it must be refused.
    ok(post({"port_index": 0, "image_index": 0}, token="wrong") == 403,
       "a request without the token is refused")
    ok(post({"port_index": 0, "image_index": 0}, token=None) == 403,
       "a request with no token at all is refused")
    # Indices are validated server-side, so no arbitrary path can be asked for.
    ok(post({"port_index": 999, "image_index": 0}) == 400,
       "an out-of-range port is refused")
    ok(post({"port_index": 0, "image_index": 999}) == 400,
       "an out-of-range image is refused")
    ok(post({}) == 400, "a request naming nothing is refused")
    ok(json.loads(urllib.request.urlopen(base + "/api/state").read())["busy"]
       is False, "none of those started a flash")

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

    srv.shutdown()
    print("flash_web self-test: %d failures" % bad)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
