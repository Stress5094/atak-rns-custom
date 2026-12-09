"""fm_aprs: the APRS / Bell 202 modem, transmit to streaming receive.

Every receive test goes through the real modulator and the real streaming
receiver; nothing is mocked. The channel is additive Gaussian noise and, where
it matters, mark/space twist -- the wired phone/radio path measured ~6 dB of
it, which is why the receiver has seven gains.
"""

import unittest

import numpy as np

import fm_aprs

FS = 48000


def _upsample_8k(x):
    """Linear interpolation 8 kHz -> 48 kHz: stands in for the phone's own
    resampler, between an 8 kHz AudioTrack and a 48 kHz USB card."""
    n = len(x) * 6
    return np.interp(np.arange(n) / 6.0, np.arange(len(x)), x).astype(np.float32)


def _twist(x, db):
    """Tilt the spectrum: a first difference mixed in raises 2200 Hz against
    1200 Hz by roughly `db`."""
    d = np.diff(x, prepend=0.0) * FS / (2 * np.pi * 1700.0)
    a = 10 ** (db / 20.0)
    return ((x + (a - 1) * d * 0.5) / max(1.0, a)).astype(np.float32)


def _channel(sig, snr_db, rng, lead_s=0.5, tail_s=2.0):
    """`sig` between stretches of noise, at `snr_db` in a ~6 kHz band (the
    48 kHz noise power scaled to the audio band the radio passes)."""
    p = float(np.mean(sig ** 2))
    audio = np.concatenate((np.zeros(int(lead_s * FS), np.float32), sig,
                            np.zeros(int(tail_s * FS), np.float32)))
    sigma = np.sqrt(p / 10 ** (snr_db / 10.0) * FS / 6000.0)
    return audio + rng.normal(0, sigma, len(audio)).astype(np.float32)


def _receive(audio, chunk=9600, rx=None):
    rx = rx or fm_aprs.AprsRx(FS)
    got = []
    for i in range(0, len(audio), chunk):
        got += rx.feed(audio[i:i + chunk])
    return got, rx


def _burst(content, fs=FS, src="N0CALL"):
    x = fm_aprs.modulate(fm_aprs.wrap(content, src), fs)
    return _upsample_8k(x) if fs == 8000 else x


class Framing(unittest.TestCase):

    def test_fcs_is_crc16_x25(self):
        # The standard check value for CRC-16/X-25.
        self.assertEqual(fm_aprs.fcs(b"123456789"), 0x906E)

    def test_wrap_then_unwrap(self):
        frame = fm_aprs.wrap(b"\x00\xffrtak", "W1AW-7")
        body = frame[:-2]
        self.assertEqual(fm_aprs.fcs(body),
                         frame[-2] | (frame[-1] << 8))
        self.assertEqual(fm_aprs.unwrap(body), b"\x00\xffrtak")
        self.assertEqual(fm_aprs.parse(body)[:2], ("RTAK", "W1AW-7"))

    def test_a_bad_callsign_goes_out_as_nocall(self):
        for bad in (None, "", "N0CALL/P", "TOOLONGCALL"):
            body = fm_aprs.wrap(b"x", bad)[:-2]
            self.assertEqual(fm_aprs.parse(body)[1], "NOCALL", bad)

    def test_other_aprs_traffic_is_not_rtak_content(self):
        call = fm_aprs._addr("APRS", 0, False) + fm_aprs._addr("N0CALL", 0, True)
        body = call + b"\x03\xf0!4903.50N/07201.75W-"
        self.assertIsNotNone(fm_aprs.parse(body))
        self.assertIsNone(fm_aprs.unwrap(body))

    def test_the_info_field_limit_is_enforced(self):
        fm_aprs.wrap(b"x" * fm_aprs.AX25_MAX_INFO)
        with self.assertRaises(ValueError):
            fm_aprs.wrap(b"x" * (fm_aprs.AX25_MAX_INFO + 1))

    def test_duration_estimate_is_never_short(self):
        rng = np.random.default_rng(3)
        for n in (1, 30, 125, 256):
            content = bytes(rng.integers(0, 256, n, dtype=np.uint8))
            actual = len(fm_aprs.modulate(fm_aprs.wrap(content), 8000)) / 8000.0
            est = fm_aprs.burst_duration_s(n)
            self.assertGreaterEqual(est + 1e-3, actual, n)
            # Over by at most the worst-case stuffing allowance (1 bit in 5).
            stuffing_s = (16 + n + 2) * 8 / 5.0 / fm_aprs.BAUD
            self.assertLessEqual(est - actual, stuffing_s + 0.01, n)

    def test_full_scale_like_codec2(self):
        pcm = fm_aprs.build_burst(b"x" * 20, 8000)
        x = np.frombuffer(pcm, "<i2").astype(float) / 32768
        self.assertAlmostEqual(float(np.sqrt(np.mean(x ** 2))), 0.70, delta=0.02)


class Decimation(unittest.TestCase):

    def test_chunked_equals_whole(self):
        x = np.sin(2 * np.pi * 1000 * np.arange(48000) / FS).astype(np.float32)
        whole = fm_aprs.Decimator(FS, 6, 3400.0, 193)(x)
        d = fm_aprs.Decimator(FS, 6, 3400.0, 193)
        parts = [d(x[i:i + n]) for i, n in
                 zip(range(0, 48000, 4801), [4801] * 10)]
        np.testing.assert_allclose(np.concatenate(parts), whole, atol=1e-5)

    def test_out_of_band_tone_is_removed(self):
        t = np.arange(48000) / FS
        d = fm_aprs.Decimator(FS, 6, 3400.0, 193)
        y = d(np.sin(2 * np.pi * 6000 * t).astype(np.float32))[100:]
        self.assertLess(float(np.max(np.abs(y))), 0.02)


class Receive(unittest.TestCase):

    def setUp(self):
        self.rng = np.random.default_rng(7)
        self.content = bytes(self.rng.integers(0, 256, 125, dtype=np.uint8))

    def test_clean_burst_decodes_exactly_once(self):
        got, rx = _receive(_channel(_burst(self.content), 40, self.rng))
        self.assertEqual(got, [self.content])
        self.assertEqual(rx.pop_verdicts()[0][0], "ok")

    def test_burst_generated_at_the_8k_transmit_rate(self):
        got, _ = _receive(_channel(_burst(self.content, fs=8000), 30, self.rng))
        self.assertEqual(got, [self.content])

    def test_any_chunk_size(self):
        audio = _channel(_burst(self.content), 30, self.rng)
        for chunk in (333, 4801, 9600, 48000):
            got, _ = _receive(audio, chunk=chunk)
            self.assertEqual(got, [self.content], chunk)

    def test_twist_either_way(self):
        for db in (6, -6):
            sig = _twist(_burst(self.content), db)
            got, _ = _receive(_channel(sig, 20, self.rng))
            self.assertEqual(got, [self.content], db)

    def test_two_bursts_in_one_stream(self):
        other = b"second burst"
        audio = np.concatenate((_burst(self.content),
                                np.zeros(FS // 2, np.float32), _burst(other)))
        got, rx = _receive(_channel(audio, 30, self.rng))
        self.assertEqual(got, [self.content, other])

    def test_the_same_frame_again_later_is_delivered_again(self):
        # De-duplication is only across the seven gains of ONE burst.
        gap = np.zeros(int((fm_aprs.DEDUP_S + 1) * FS), np.float32)
        audio = np.concatenate((_burst(b"again"), gap, _burst(b"again")))
        got, _ = _receive(_channel(audio, 30, self.rng))
        self.assertEqual(got, [b"again", b"again"])

    def test_weak_burst_is_a_fail_verdict_not_silence(self):
        # The preamble survives a signal the frame does not: that is what
        # fm_modem_select drops to codec2 on.
        got, rx = _receive(_channel(_burst(self.content), 3, self.rng))
        self.assertEqual(got, [])
        self.assertEqual([v for v, _ in rx.pop_verdicts()], ["fail"])

    def test_foreign_aprs_is_its_own_verdict(self):
        call = fm_aprs._addr("APRS", 0, False) + fm_aprs._addr("N0CALL", 0, True)
        body = call + b"\x03\xf0>status text here, ordinary APRS"
        crc = fm_aprs.fcs(body)
        frame = body + bytes((crc & 0xFF, crc >> 8))
        sig = fm_aprs.modulate(frame, FS)
        got, rx = _receive(_channel(sig, 30, self.rng))
        self.assertEqual(got, [])
        self.assertEqual([v for v, _ in rx.pop_verdicts()], ["foreign"])

    def test_noise_alone_is_quiet(self):
        # Two minutes of the receiver's open-squelch hiss: no frames, no
        # preambles, so no false "fail" to push a node onto codec2.
        noise = self.rng.normal(0, 0.5, 120 * FS).astype(np.float32)
        got, rx = _receive(noise)
        self.assertEqual(got, [])
        self.assertEqual(rx.pop_verdicts(), [])
        self.assertFalse(rx.busy())

    def test_busy_during_a_burst_then_clear(self):
        audio = _channel(_burst(self.content), 30, self.rng, lead_s=1.0,
                         tail_s=3.0)
        rx = fm_aprs.AprsRx(FS)
        busy_at = []
        for i in range(0, len(audio), 9600):
            rx.feed(audio[i:i + 9600])
            busy_at.append((rx.now(), rx.busy()))
        self.assertFalse(busy_at[2][1])          # 0.6 s: before the burst
        self.assertTrue(any(b for t, b in busy_at if 1.2 < t < 2.3))
        self.assertFalse(busy_at[-1][1])         # well after it

    def test_a_rate_that_cannot_be_decimated_is_refused(self):
        with self.assertRaises(ValueError):
            fm_aprs.AprsRx(44100)


if __name__ == "__main__":
    unittest.main()
