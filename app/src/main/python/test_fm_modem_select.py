"""fm_modem_select: APRS while it works, codec2 when it does not."""

import unittest

import fm_modem_select as ms
from fm_modem_select import APRS, CODEC2


class _Clock(object):
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _sel(mode=ms.MODE_AUTO):
    clock = _Clock()
    return ms.ModemSelect(mode, clock=clock), clock


class Modes(unittest.TestCase):

    def test_auto_starts_on_aprs_and_resends_on_codec2(self):
        s, _ = _sel()
        self.assertEqual(s.choose(), APRS)
        self.assertEqual(s.choose(resend=True), CODEC2)
        self.assertEqual(s.sent, {APRS: 1, CODEC2: 1})

    def test_pinned_modes_ignore_evidence_and_resends(self):
        for mode, modem in ((ms.MODE_CODEC2, CODEC2), (ms.MODE_APRS, APRS)):
            s, _ = _sel(mode)
            for _ in range(5):
                s.note_verdict("fail")
            self.assertEqual(s.choose(), modem)
            self.assertEqual(s.choose(resend=True), modem)

    def test_unknown_setting_is_auto(self):
        self.assertEqual(ms.normalize_mode("Bogus"), ms.MODE_AUTO)
        self.assertEqual(ms.normalize_mode(" APRS "), ms.MODE_APRS)
        self.assertEqual(ms.normalize_mode(None), ms.MODE_AUTO)


class Fallback(unittest.TestCase):

    def test_one_failure_is_not_enough(self):
        s, _ = _sel()
        s.note_verdict("fail")
        self.assertEqual(s.preferred(), APRS)

    def test_two_failures_drop_to_codec2(self):
        s, _ = _sel()
        s.note_verdict("fail")
        s.note_verdict("fail")
        self.assertEqual(s.preferred(), CODEC2)
        self.assertEqual(s.choose(), CODEC2)

    def test_failures_must_be_a_large_enough_share(self):
        s, _ = _sel()
        for _ in range(5):
            s.note_verdict("ok")
        s.note_verdict("fail")
        s.note_verdict("fail")
        self.assertEqual(s.preferred(), APRS)      # 2 of 7
        s.note_verdict("fail")
        s.note_verdict("fail")
        self.assertEqual(s.preferred(), APRS)      # 4 of 9
        s.note_verdict("fail")
        self.assertEqual(s.preferred(), CODEC2)    # 5 of 10

    def test_old_evidence_ages_out(self):
        s, clock = _sel()
        s.note_verdict("fail")
        clock.t += ms.WINDOW_S + 1
        s.note_verdict("fail")
        self.assertEqual(s.preferred(), APRS)

    def test_foreign_aprs_says_nothing(self):
        s, _ = _sel()
        for _ in range(5):
            s.note_verdict("foreign")
        self.assertEqual(s.snapshot()["aprs_ok"] + s.snapshot()["aprs_fail"], 0)
        self.assertEqual(s.preferred(), APRS)


class Recovery(unittest.TestCase):

    def _fallen(self):
        s, clock = _sel()
        s.note_verdict("fail")
        s.note_verdict("fail")
        self.assertEqual(s.preferred(), CODEC2)
        return s, clock

    def test_the_hold_expiring_tries_aprs_again(self):
        s, clock = self._fallen()
        clock.t += ms.HOLD_S - 1
        self.assertEqual(s.preferred(), CODEC2)
        clock.t += 2
        self.assertEqual(s.preferred(), APRS)

    def test_a_new_failure_restarts_the_hold(self):
        s, clock = self._fallen()
        clock.t += ms.HOLD_S / 2
        s.note_verdict("fail")
        clock.t += ms.HOLD_S / 2 + 1
        self.assertEqual(s.preferred(), CODEC2)

    def test_clean_aprs_in_a_row_recovers_early(self):
        s, _ = self._fallen()
        for _ in range(ms.RECOVER_OKS - 1):
            s.note_verdict("ok")
        self.assertEqual(s.preferred(), CODEC2)
        s.note_verdict("ok")
        self.assertEqual(s.preferred(), APRS)

    def test_and_fails_again_if_it_still_fails(self):
        s, clock = self._fallen()
        clock.t += ms.HOLD_S + 1
        self.assertEqual(s.preferred(), APRS)
        s.note_verdict("fail")
        s.note_verdict("fail")
        self.assertEqual(s.preferred(), CODEC2)


class Reporting(unittest.TestCase):

    def test_lines(self):
        s, _ = _sel()
        self.assertIn("on APRS", s.summary_line())
        s.note_verdict("fail")
        s.note_verdict("fail")
        line = s.summary_line()
        self.assertIn("on codec2", line)
        self.assertIn("2 failed", line)
        self.assertIn("10 min", line)
        s.set_mode("codec2")
        self.assertEqual(s.summary_line(), "Modem: codec2 only")


if __name__ == "__main__":
    unittest.main()
