"""fm_link with two modems: what Kotlin's audio service sees end to end.

The transmit side is build_tx_burst() at the link's 8 kHz; the receive side is
feed_audio() at the 48 kHz capture rate, so these run the real split -- APRS
receiver on the 48 kHz stream, codec2 on the decimated copy. The codec2 half
needs the real libcodec2, like test_fm_link.
"""

import struct
import unittest

import numpy as np

import rns_stub

rns_stub.install()

import fm_aprs
import fm_link
import fm_modem
import fm_modem_select

requires_codec2 = unittest.skipUnless(
    fm_modem.available(), "libcodec2 is not installed -- these tests need the "
                          "real library, because a mock would only test the wrapper")

CAPTURE = fm_link.RX_CAPTURE_HZ


def _to_capture(pcm8):
    """8 kHz PCM from build_tx_burst -> 48 kHz capture PCM, with half a
    second of quiet each side and a little hiss so it is not a perfect
    digital loopback."""
    x = np.frombuffer(pcm8, "<i2").astype(np.float32) / 32768.0
    n = len(x) * 6
    up = np.interp(np.arange(n) / 6.0, np.arange(len(x)), x)
    pad = np.zeros(CAPTURE // 2)
    y = np.concatenate((pad, up, pad, pad, pad, pad))
    y = y * 0.5 + np.random.default_rng(5).normal(0, 0.01, len(y))
    return np.clip(np.round(y * 32768), -32768, 32767).astype("<i2").tobytes()


def _unpack(stream):
    out = []
    while stream:
        (n,) = struct.unpack(">H", stream[:2])
        out.append(stream[2:2 + n])
        stream = stream[2 + n:]
    return out


class _Fresh(unittest.TestCase):

    def setUp(self):
        fm_link.reset_rx()
        fm_link._SPLIT.update(aprs=None, down=None, down_key=None)
        fm_link._SELECT = fm_modem_select.ModemSelect()
        fm_link._RESEND_MARKS.clear()

    def _feed(self, pcm48, chunk_s=0.2):
        step = int(CAPTURE * chunk_s) * 2
        out = b""
        for i in range(0, len(pcm48), step):
            out += fm_link.feed_audio("", pcm48[i:i + step], CAPTURE)
        return _unpack(out)


class Plan(_Fresh):

    def test_capture_is_48k_and_transmit_stays_at_the_profile_rate(self):
        import json
        plan = json.loads(fm_link.audio_plan())
        self.assertEqual(plan["rx_sample_rate_hz"], 48000)
        self.assertEqual(plan["sample_rate_hz"],
                         fm_link.config().profile.sample_rate_hz)
        self.assertEqual(plan["modem"], "auto")

    def test_setting_the_mode(self):
        self.assertEqual(fm_link.set_modem_mode("codec2"), "codec2")
        self.assertEqual(fm_link.set_modem_mode("nonsense"), "auto")


@requires_codec2
class RoundTrip(_Fresh):

    def test_auto_sends_aprs_and_it_comes_back(self):
        payload = b"\x01rtak mesh frame \xff\x80"
        pcm = fm_link.build_tx_burst("", payload, "W1AW")
        self.assertEqual(fm_link._SELECT.sent["aprs"], 1)
        self.assertEqual(self._feed(_to_capture(pcm)), [payload])

    def test_codec2_still_decodes_through_the_48k_capture(self):
        # The proven link, now behind a decimator it never had before.
        fm_link.set_modem_mode("codec2")
        payload = b"codec2 via the split"
        pcm = fm_link.build_tx_burst("", payload)
        self.assertEqual(self._feed(_to_capture(pcm)), [payload])

    def test_a_marked_resend_goes_out_on_codec2(self):
        payload = b"resend me"
        fm_link.mark_resend(payload)
        pcm = fm_link.build_tx_burst("", payload)
        self.assertEqual(fm_link._SELECT.sent, {"aprs": 0, "codec2": 1})
        self.assertEqual(self._feed(_to_capture(pcm)), [payload])
        # The mark is used once.
        fm_link.build_tx_burst("", payload)
        self.assertEqual(fm_link._SELECT.sent["aprs"], 1)

    def test_aprs_is_much_shorter_on_air(self):
        payload = b"x" * fm_link.hw_mtu()
        aprs = fm_link.build_tx_burst("", payload)
        fm_link.set_modem_mode("codec2")
        codec2 = fm_link.build_tx_burst("", payload)
        self.assertLess(len(aprs) * 2, len(codec2))

    def test_both_modems_count_as_decodes_in_link_health(self):
        payload = b"health"
        self._feed(_to_capture(fm_link.build_tx_burst("", payload)))
        self.assertEqual(fm_link.health_snapshot()["decodes_total"], 1)

    def test_an_aprs_burst_reads_busy_for_listen_before_transmit(self):
        pcm48 = _to_capture(fm_link.build_tx_burst("", b"x" * 60))
        step = int(CAPTURE * 0.2) * 2
        busy = []
        for i in range(0, len(pcm48), step):
            fm_link.feed_audio("", pcm48[i:i + step], CAPTURE)
            busy.append(fm_link.channel_busy(""))
        self.assertFalse(busy[0])
        self.assertTrue(any(busy))

    def test_a_broken_aprs_receiver_does_not_cost_codec2(self):
        fm_link.set_modem_mode("codec2")
        payload = b"codec2 survives"
        pcm48 = _to_capture(fm_link.build_tx_burst("", payload))

        class Broken(object):
            def feed(self, x):
                raise RuntimeError("boom")
        fm_link._SPLIT["aprs"] = Broken()
        step = int(CAPTURE * 0.2) * 2
        out = b""
        for i in range(0, len(pcm48), step):
            if fm_link._SPLIT["aprs"] is not None:
                fm_link._SPLIT["aprs"] = Broken()
            out += fm_link.feed_audio("", pcm48[i:i + step], CAPTURE)
        self.assertEqual(_unpack(out), [payload])

    def test_weak_aprs_moves_the_node_to_codec2(self):
        # Two bursts too weak to decode, at the receive side: the preference
        # moves, and the next first attempt goes out on codec2.
        rng = np.random.default_rng(11)
        for _ in range(2):
            x = fm_aprs.modulate(fm_aprs.wrap(b"y" * 40), CAPTURE)
            sigma = np.sqrt(np.mean(x ** 2) / 10 ** 0.3 * CAPTURE / 6000.0)
            y = np.concatenate((np.zeros(CAPTURE // 2), x, np.zeros(CAPTURE * 2)))
            y = (y + rng.normal(0, sigma, len(y))) * 0.3
            pcm48 = np.clip(np.round(y * 32768), -32768, 32767).astype("<i2").tobytes()
            self.assertEqual(self._feed(pcm48), [])
        self.assertEqual(fm_link._SELECT.preferred(), "codec2")
        self.assertIn("on codec2", fm_link.modem_line())


if __name__ == "__main__":
    unittest.main()
