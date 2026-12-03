#!/usr/bin/env python3
"""Double-click entry point for the RTAK console on Windows.

Why this file exists
--------------------
`settings_server.py serve --web-port 47813` is the console, but starting it
needs a Python install, a checkout, and two commands (start, then `web-url` to
learn the keyed address). This launcher is what PyInstaller turns into a single
`RTAKConsole.exe`: it starts the same server, prints the address with its key,
and opens the browser.

It is not a second implementation. The server, the page and the admin socket
are the ones `settings_server.py` already uses; this only chooses defaults and
keeps the process alive.

Where it must NOT live
----------------------
Everything under `app/src/main/python/` is a Chaquopy source set and ships to
the phone. This file is desktop packaging, so it lives under `tools/`.

The tracker tree and the gateway
--------------------------------
- The flasher tools (`flash_web.py` and friends) are bundled as modules, so
  `rtak_console` imports them exactly as it does from the checkout.
- The firmware image is bundled at `firmware/*.bin`; `flash_web.images()`
  already looks there in a frozen build, and also beside the exe, so a newer
  image can be dropped next to `RTAKConsole.exe` without rebuilding.
- The TAK gateway is different: it needs the Reticulum package, which is not a
  dependency of this console. It still runs as a child process under
  `$RTAK_GATEWAY_PYTHON` (default `python3`). The gateway scripts are bundled
  under `gateway/` and `RTAK_GATEWAY_SCRIPT` points at them, so the child only
  needs an interpreter with `rns` and `cryptography` -- not a checkout.
"""

import argparse
import os
import subprocess
import sys
import tempfile
import time
import webbrowser

_HERE = os.path.dirname(os.path.abspath(__file__))
_IS_FROZEN = bool(getattr(sys, "frozen", False))


def _bundle_dir():
    """Where PyInstaller put the data files in a frozen build."""
    return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))


def _source_dirs():
    """The checkout paths, when running from source rather than the exe."""
    root = os.path.normpath(os.path.join(_HERE, "..", ".."))
    app_py = os.path.join(root, "app", "src", "main", "python")
    tools = os.path.join(root, "tracker", "rtak-mesh-relay", "tools")
    return root, app_py, tools


def _prepare_environment():
    """Make imports and the gateway child resolve in both modes.

    PyInstaller's Analysis follows the imports itself, so the bundled modules
    do not need sys.path. The checkout does, because the launcher lives two
    directories away from the app's python.
    """
    if _IS_FROZEN:
        gateway = os.path.join(_bundle_dir(), "gateway", "tak_rns.py")
        if os.path.exists(gateway):
            os.environ.setdefault("RTAK_GATEWAY_SCRIPT", gateway)
        return

    _, app_py, tools = _source_dirs()
    for path in (app_py, tools):
        if os.path.isdir(path) and path not in sys.path:
            sys.path.insert(0, path)


def _default_state_dir():
    return os.path.join(os.path.expanduser("~"), ".rtak-settings-server")


def _pause_if_double_clicked():
    """A window opened by Explorer closes the moment main() returns.

    Only pause when there is no redirected stdin: a shell or CI run must not
    sit waiting for Enter.
    """
    if not _IS_FROZEN:
        return
    try:
        if sys.stdin and sys.stdin.isatty():
            input("Press Enter to close this window...")
    except (EOFError, OSError):
        pass


# -- selftest -----------------------------------------------------------------

def _selftest():
    """Prove the bundle is complete without a board, a phone or a browser.

    This is the check CI runs on the built exe. It starts the real server on
    ephemeral ports, asks the console's own HTTP API for its state, and checks
    that the flasher tools and the firmware image made it into the bundle.
    """
    import json
    import shutil
    import urllib.request

    import settings_server
    import settings_web
    import rtak_console

    failures = []
    if rtak_console.flash_web is None:
        failures.append("tracker tools are not importable in this build")
    else:
        images = rtak_console.flash_web.images()
        if not images:
            failures.append("no firmware image found in the bundle or beside the exe")
        else:
            print("selftest: firmware %s (%d bytes)"
                  % (os.path.basename(images[0]), os.path.getsize(images[0])))

    if _IS_FROZEN:
        gateway = os.environ.get("RTAK_GATEWAY_SCRIPT", "")
        if not gateway or not os.path.exists(gateway):
            failures.append("bundled gateway script missing (RTAK_GATEWAY_SCRIPT)")
        else:
            print("selftest: gateway script %s" % gateway)
        # Re-run this exe in its gateway mode. That is the path the TAK uplink
        # uses on Windows, and it proves the bundled RNS really imports --
        # --help alone would not, because tak_rns imports RNS lazily.
        try:
            proc = subprocess.run(
                [sys.executable, "--gateway", "--bundle-selftest"],
                capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                failures.append("bundled gateway import failed: %s" % detail)
            else:
                print("selftest: %s" % proc.stdout.strip())
        except Exception as e:  # noqa: BLE001
            failures.append("could not run the bundled gateway: %s: %s"
                            % (type(e).__name__, e))

    state = tempfile.mkdtemp(prefix="rtak-console-selftest-")
    server = None
    try:
        # Port 0 for both listeners: the selftest must not fail because the
        # normal ports are in use on the machine running it.
        server = settings_server.Server(
            state, name="selftest", port=0, web_port=0,
            lan=False, open_=False, log=lambda m: None)
        server.start()
        port = server.web.port
        token = settings_web.load_token(state)

        def get(path):
            req = urllib.request.Request(
                "http://127.0.0.1:%d%s" % (port, path),
                headers={"X-Token": token})
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))

        for path in ("/api/env", "/api/state", "/api/mesh"):
            status, body = get(path)
            if status != 200:
                failures.append("%s returned HTTP %d" % (path, status))
            elif not isinstance(body, dict):
                failures.append("%s did not return an object" % path)
        if not failures:
            status, body = get("/api/env")
            print("selftest: console on ephemeral port %d; %d serial port(s), "
                  "%d image(s), %d method(s)"
                  % (port, len(body.get("ports") or []),
                     len(body.get("images") or []),
                     len(body.get("methods") or [])))
    except Exception as e:  # noqa: BLE001 -- the message is the point
        failures.append("%s: %s" % (type(e).__name__, e))
    finally:
        if server is not None:
            try:
                server.stop()
            except Exception:
                pass
        shutil.rmtree(state, ignore_errors=True)

    if failures:
        for f in failures:
            print("selftest: FAIL: %s" % f, file=sys.stderr)
        return 1
    print("selftest: ok")
    return 0


# -- normal run ---------------------------------------------------------------

def _run(args):
    import settings_server

    server = settings_server.Server(
        args.state, name=args.name, port=args.port, bind_addr=args.bind,
        lan=args.lan, open_=args.open_, web_port=args.web_port)
    try:
        server.start()
    except OSError as e:
        print("Could not start the console: %s" % e, file=sys.stderr)
        print("Another program may be using TCP %d (phones) or %d (console)."
              % (args.port, args.web_port), file=sys.stderr)
        _pause_if_double_clicked()
        return 1

    url = server.web.url()
    print()
    print("RTAK console: %s" % url)
    print("Phones connect on TCP %d. Press Ctrl+C to stop." % server.net.port)
    print()
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        server.stop()
    return 0


def main(argv=None):
    _prepare_environment()
    argv = list(sys.argv[1:] if argv is None else argv)

    # The console exe is also the gateway. TakUplink re-runs it with
    # `--gateway` when no external interpreter is configured, so the Windows
    # exe needs no Python install and no RTAK_GATEWAY_PYTHON.
    if argv and argv[0] == "--gateway":
        if len(argv) > 1 and argv[1] == "--bundle-selftest":
            try:
                import RNS
                import cryptography
                import serial
                print("gateway bundle ok: RNS %s, cryptography %s, pyserial %s"
                      % (getattr(RNS, "__version__", "?"),
                         cryptography.__version__, serial.__version__))
                return 0
            except Exception as e:  # noqa: BLE001
                print("gateway bundle FAILED: %s: %s" % (type(e).__name__, e),
                      file=sys.stderr)
                return 1
        import tak_rns
        return tak_rns.main(argv[1:])

    # Imported after the path is ready. In a frozen build these are already
    # bundled; from source they come from app/src/main/python.
    import settings_server
    import settings_net
    import settings_web

    p = argparse.ArgumentParser(
        prog="RTAKConsole",
        description="The RTAK console: tracker boards, TAK uplink, mesh and phones.")
    p.add_argument("--state", default=_default_state_dir(),
                   help="state directory (default ~/.rtak-settings-server)")
    p.add_argument("--web-port", type=int, default=settings_web.DEFAULT_WEB_PORT,
                   help="console port (default %d)" % settings_web.DEFAULT_WEB_PORT)
    p.add_argument("--port", type=int, default=settings_net.HOST_PORT,
                   help="phones' TCP port (default %d)" % settings_net.HOST_PORT)
    p.add_argument("--bind", default="", help="phones' bind address (default: all)")
    p.add_argument("--name", help="the name phones show (default: the hostname)")
    p.add_argument("--lan", action="store_true",
                   help="also send the WiFi beacon so phones find this server")
    p.add_argument("--open", action="store_true", dest="open_",
                   help="push to every phone that connects, with no allow list")
    p.add_argument("--no-browser", action="store_true",
                   help="print the address but do not open a browser")
    p.add_argument("--selftest", action="store_true",
                   help="check the bundle and exit (used by CI)")
    args = p.parse_args(argv)

    if args.selftest:
        return _selftest()

    try:
        return _run(args)
    except Exception as e:  # noqa: BLE001 -- a double-clicked exe needs a message
        print("RTAK console failed to start: %s: %s" % (type(e).__name__, e),
              file=sys.stderr)
        _pause_if_double_clicked()
        return 1


if __name__ == "__main__":
    sys.exit(main())
