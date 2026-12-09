"""Which modem the next FM burst uses: APRS while it is working, codec2 when not.

THE SETTING (RadioLink.fmModem, applied through fm_link.set_modem_mode):

  * "auto"   -- APRS first, codec2 as the fallback. The default.
  * "codec2" -- codec2 only, the pre-APRS behaviour.
  * "aprs"   -- APRS only, for the bench.

NOT A NET-WIDE SETTING, unlike the tone plan. Every node decodes both modems
all the time, so nodes on different settings still hear each other; the
setting only decides what THIS node transmits.

THE AUTO RULE, and the evidence it runs on.

  1. A first attempt goes out on the PREFERRED modem. A resend (fm_resend's
     attempt 2 onwards) always goes out on codec2: a resend exists because the
     first copy may not have arrived, and codec2 is the modem with the
     ~8 dB margin. So a chat message that APRS lost is covered by codec2
     minutes later even before the preference has moved.
  2. The preference starts at APRS and drops to codec2 when this node's own
     receiver says APRS is failing: in the last WINDOW_S, at least
     MIN_FAILS APRS bursts were heard (their preamble flags decoded) whose
     frame did not decode, and they are at least FAIL_FRACTION of the APRS
     bursts heard. Flags survive a weaker signal than a whole CRC-checked
     frame, so this sees APRS failing on bursts that never delivered anything
     -- exactly the cliff the simulation measured (20/20 at 10 dB, 0-1/20 at
     8 dB).
  3. It returns to APRS after HOLD_S with no new failure, or sooner on
     RECOVER_OKS clean APRS frames in a row. Once every node is on codec2 no
     APRS is on the air to judge, so the hold expiring IS the probe: nodes
     try APRS again, and if it still fails they are back on codec2 after
     MIN_FAILS bursts.

WHAT IT ASSUMES, stated so it can be checked on the bench: that the path is
roughly symmetric, because a node judges its OWN transmissions by how well it
hears OTHER nodes' APRS. The bench has measured direction asymmetry that
follows desk position, so a node can keep sending APRS that a peer cannot
decode. Rule 1 bounds that cost for one-shot traffic (the codec2 resend still
goes); periodic beacons are not resent and do pay it.

Clock injected and no Android or RNS imports, so the whole rule is testable
on the desktop.
"""

import time

MODE_AUTO = "auto"
MODE_CODEC2 = "codec2"
MODE_APRS = "aprs"
MODES = (MODE_AUTO, MODE_CODEC2, MODE_APRS)
DEFAULT_MODE = MODE_AUTO

APRS = "aprs"
CODEC2 = "codec2"

WINDOW_S = 600.0
MIN_FAILS = 2
FAIL_FRACTION = 0.5
HOLD_S = 600.0
RECOVER_OKS = 3


def normalize_mode(mode):
    mode = (mode or "").strip().lower()
    return mode if mode in MODES else DEFAULT_MODE


class ModemSelect(object):

    def __init__(self, mode=DEFAULT_MODE, clock=time.monotonic):
        self.mode = normalize_mode(mode)
        self._clock = clock
        self._verdicts = []         # (t, "ok" | "fail"), oldest first
        self._fallback_since = None
        self._last_fail = None
        self._oks_since_fail = 0
        self.sent = {APRS: 0, CODEC2: 0}

    def set_mode(self, mode):
        self.mode = normalize_mode(mode)

    # -- evidence -----------------------------------------------------------

    def note_verdict(self, result):
        """One APRS burst this node heard: "ok", "fail" or "foreign".
        Foreign (another APRS station's frame) says nothing about RTAK peers
        and is not counted."""
        if result not in ("ok", "fail"):
            return
        now = self._clock()
        self._verdicts.append((now, result))
        self._prune(now)
        if result == "fail":
            self._last_fail = now
            self._oks_since_fail = 0
            fails = sum(1 for _, r in self._verdicts if r == "fail")
            if (self._fallback_since is None and fails >= MIN_FAILS
                    and fails >= FAIL_FRACTION * len(self._verdicts)):
                self._fallback_since = now
        else:
            self._oks_since_fail += 1
            if (self._fallback_since is not None
                    and self._oks_since_fail >= RECOVER_OKS):
                self._fallback_since = None

    def _prune(self, now):
        while self._verdicts and now - self._verdicts[0][0] > WINDOW_S:
            self._verdicts.pop(0)

    def _expire(self, now):
        if (self._fallback_since is not None and self._last_fail is not None
                and now - self._last_fail >= HOLD_S):
            self._fallback_since = None

    # -- decision -----------------------------------------------------------

    def preferred(self):
        """The modem a first attempt would use right now."""
        if self.mode == MODE_CODEC2:
            return CODEC2
        if self.mode == MODE_APRS:
            return APRS
        self._expire(self._clock())
        return CODEC2 if self._fallback_since is not None else APRS

    def choose(self, resend=False):
        """The modem for the next burst, counted as sent."""
        if resend and self.mode == MODE_AUTO:
            modem = CODEC2
        else:
            modem = self.preferred()
        self.sent[modem] += 1
        return modem

    # -- reporting ----------------------------------------------------------

    def snapshot(self):
        now = self._clock()
        self._prune(now)
        preferred = self.preferred()
        out = {
            "mode": self.mode,
            "preferred": preferred,
            "aprs_ok": sum(1 for _, r in self._verdicts if r == "ok"),
            "aprs_fail": sum(1 for _, r in self._verdicts if r == "fail"),
            "sent_aprs": self.sent[APRS],
            "sent_codec2": self.sent[CODEC2],
            "fallback_s": None,
            "retry_aprs_in_s": None,
        }
        if self._fallback_since is not None:
            out["fallback_s"] = now - self._fallback_since
            out["retry_aprs_in_s"] = max(0.0, HOLD_S - (now - self._last_fail))
        return out

    def summary_line(self):
        s = self.snapshot()
        heard = "APRS heard in the last %d min: %d ok, %d failed" % (
            WINDOW_S // 60, s["aprs_ok"], s["aprs_fail"])
        if s["mode"] == MODE_CODEC2:
            return "Modem: codec2 only"
        if s["mode"] == MODE_APRS:
            return "Modem: APRS only (%s)" % heard
        if s["preferred"] == CODEC2:
            return ("Modem: auto, on codec2 because APRS is failing; trying "
                    "APRS again in %d min (%s)"
                    % (int(round(s["retry_aprs_in_s"] / 60.0)), heard))
        return "Modem: auto, on APRS; resends use codec2 (%s)" % heard
