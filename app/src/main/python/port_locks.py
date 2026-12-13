"""One owner per serial port, across everything the console can run.

The console can start four things that open a serial port: an RNode firmware
update or install (rnodeconf), a tracker flash or provision (flash_web's
workers), a node status read, and the TAK gateway (a child process holding
the RNode). Each had its own busy flag, and none knew about the others, so an
RNode update could start on the port the running gateway held, and two of
anything could race for a board. This is the one place that answers "is this
port free".

A claim may carry an `alive` callable. A claim whose owner has died (the
gateway process exited on its own, say) reads as free, so a crash cannot leave
a port locked until the console restarts.

Deliberately tiny and free of serial, web and RNS imports, so it is tested on
its own.
"""

import threading


class PortBusy(Exception):
    """The port is held by another job; the message names it."""


class PortLocks(object):
    def __init__(self):
        self._lock = threading.Lock()
        self._held = {}          # port -> (owner, alive or None)

    @staticmethod
    def _key(port):
        return str(port)

    def _live(self, entry):
        owner, alive = entry
        if alive is None:
            return True
        try:
            return bool(alive())
        except Exception:
            return False

    def claim(self, port, owner, alive=None):
        """Take `port` for `owner`, or raise PortBusy naming who has it."""
        k = self._key(port)
        with self._lock:
            entry = self._held.get(k)
            if entry is not None and self._live(entry):
                raise PortBusy("%s is in use by %s" % (port, entry[0]))
            self._held[k] = (owner, alive)

    def release(self, port, owner=None):
        """Give `port` back. With `owner`, only that owner's claim is dropped,
        so a late release from a finished job cannot free a newer claim."""
        k = self._key(port)
        with self._lock:
            entry = self._held.get(k)
            if entry is None:
                return
            if owner is None or entry[0] == owner:
                del self._held[k]

    def set_alive(self, port, owner, alive):
        """Attach a liveness check to `owner`'s existing claim, once the job
        it guards has actually started."""
        k = self._key(port)
        with self._lock:
            entry = self._held.get(k)
            if entry is not None and entry[0] == owner:
                self._held[k] = (owner, alive)

    def holder(self, port):
        """Who holds `port` now, or None."""
        k = self._key(port)
        with self._lock:
            entry = self._held.get(k)
            if entry is None or not self._live(entry):
                return None
            return entry[0]

    def run_holding(self, port, owner, fn, *args):
        """Call fn(*args) while holding `port`, releasing it however fn ends.
        For a worker thread: claim first (so the HTTP request can refuse),
        then hand the work to this so the release cannot be forgotten."""
        try:
            return fn(*args)
        finally:
            self.release(port, owner)
