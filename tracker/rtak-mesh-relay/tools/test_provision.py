#!/usr/bin/env python3
"""The Device port abstraction: same KISS protocol, injected transport.

provision.py was refactored so the provisioning protocol no longer opens
pyserial itself -- it speaks to whatever object a port_factory returns, which
is what lets the phone inject its Kotlin USB port while the laptop injects a
pyserial one. This test drives a Device with a scripted fake port and checks
the framing, response parsing, seq matching, and that close() reaches the
injected port.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import provision  # noqa: E402


class FakePort(object):
    def __init__(self, script=()):
        self.script = list(script)
        self.written = b""
        self.closed = False

    def read(self, n):
        return self.script.pop(0) if self.script else b""

    def write(self, data):
        self.written += bytes(data)
        return len(data)

    def close(self):
        self.closed = True


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def test_get_info():
    resp = provision.mp_pack([provision.GET_INFO, 1, {1: "microReticulum"}])
    port = FakePort([provision.kiss_wrap(provision.CMD_PROVISION_RSP, resp)])
    dev = provision.Device(lambda: port)
    try:
        got = dev.call(provision.GET_INFO)
        check(got == {1: "microReticulum"}, "GET_INFO payload mismatch: %r" % (got,))
        want_req = provision.kiss_wrap(
            provision.CMD_PROVISION_REQ,
            provision.mp_pack([provision.GET_INFO, 1, None]))
        check(port.written == want_req, "framing mismatch: %r" % (port.written,))
    finally:
        dev.close()
    check(port.closed, "close() did not reach the injected port")


def test_interleaved_noise():
    noise = provision.kiss_wrap(0x00, b"\x01\x02\x03")
    resp = provision.mp_pack([provision.GET_INFO, 1, {1: "x"}])
    port = FakePort([noise + provision.kiss_wrap(provision.CMD_PROVISION_RSP, resp)])
    dev = provision.Device(lambda: port)
    try:
        got = dev.call(provision.GET_INFO)
        check(got == {1: "x"}, "noise confused the reader: %r" % (got,))
    finally:
        dev.close()


def test_seq_match():
    # A stale reply (wrong seq) is skipped and the correct one is returned.
    stale = provision.mp_pack([provision.GET_INFO, 999, {1: "stale"}])
    good = provision.mp_pack([provision.GET_INFO, 1, {1: "fresh"}])
    both = (provision.kiss_wrap(provision.CMD_PROVISION_RSP, stale) +
            provision.kiss_wrap(provision.CMD_PROVISION_RSP, good))
    port = FakePort([both])
    dev = provision.Device(lambda: port)
    try:
        got = dev.call(provision.GET_INFO)
        check(got == {1: "fresh"}, "stale seq was not skipped: %r" % (got,))
    finally:
        dev.close()


def test_suggested_tracker_names():
    for _ in range(50):
        name = provision.suggest_tracker_name()
        word, suffix = name.rsplit("-", 1)
        check(suffix == "trkr" and word.isalpha(), "odd name %r" % name)
        check(len(name.encode()) <= provision.MAX_NODE_NAME_BYTES,
              "too long for the firmware: %r" % name)


def test_labels_longer_than_the_firmware_holds_are_refused():
    class Dev(object):
        def find_field(self, *a):
            raise AssertionError("nothing should be staged for a refused label")
    for kwargs in ({"node_name": "n" * 32}, {"callsign": "c" * 24},
                   {"node_name": "\u20ac" * 11}):
        try:
            provision.provision_mesh(Dev(), "", emit=lambda m: None, **kwargs)
        except provision.ProvisionError:
            continue
        raise AssertionError("accepted %r" % (kwargs,))
    # The limits themselves are fine; only nothing-to-stage ends it early.
    check(provision._check_label("node name", "n" * 31, 31) is None, "31 refused")
    check(provision._check_label("callsign", "c" * 23, 23) is None, "23 refused")


class _SchemaDev(object):
    """A device that knows a fixed set of fields and records what is set."""
    def __init__(self, has_raw):
        self.fields = {("mesh relay", "callsign"): (110, 4, 0, 0)}
        if has_raw:
            self.fields[("mesh relay", "lora raw tx")] = (110, 11, 0, 0x01)
        self.staged = None
        self.committed = None

    def find_field(self, ns, field):
        key = (ns.lower(), field.lower())
        if key not in self.fields:
            raise provision.ProvisionError("namespace %r has no field %r" % (ns, field))
        return self.fields[key]

    def set_state(self, state):
        self.staged = state
        return sum(len(v) for v in state.values()), False

    def commit(self, ids):
        self.committed = ids


def test_lora_raw_tx_is_staged_by_name():
    dev = _SchemaDev(has_raw=True)
    rc = provision.provision_mesh(dev, "", emit=lambda m: None, lora_raw_tx=True)
    check(rc == 0, "rc %r" % rc)
    check(dev.staged == {110: {11: True}}, "staged %r" % dev.staged)


def test_old_firmware_refuses_raw_on_but_skips_raw_off():
    dev = _SchemaDev(has_raw=False)
    try:
        provision.provision_mesh(dev, "", emit=lambda m: None, lora_raw_tx=True)
    except provision.ProvisionError as e:
        check("too old" in str(e), str(e))
    else:
        raise AssertionError("old firmware was told to send raw and accepted")
    check(dev.staged is None, "something was written to an old node")
    rc = provision.provision_mesh(dev, "", emit=lambda m: None, lora_raw_tx=False)
    check(rc == 0 and dev.staged is None, "raw off on old firmware should be a no-op")
    rc = provision.provision_mesh(dev, "", emit=lambda m: None, callsign="ABC",
                                  lora_raw_tx=False)
    check(dev.staged == {110: {4: "ABC"}}, "callsign lost: %r" % dev.staged)


if __name__ == "__main__":
    test_get_info()
    test_interleaved_noise()
    test_seq_match()
    test_suggested_tracker_names()
    test_labels_longer_than_the_firmware_holds_are_refused()
    test_lora_raw_tx_is_staged_by_name()
    test_old_firmware_refuses_raw_on_but_skips_raw_off()
    print("test_provision: 7 passed")
