"""Desktop tests for hopack.py (M3 stage 1 hop-acknowledged flooding)."""

import unittest

import hopack

FID = (b"\xaa\x11\xbb", 1, 7)


class Clock(object):
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def tracker(**kw):
    clock = Clock()
    h = hopack.HopAck(clock=clock, rng=lambda: 0.0, **kw)
    return h, clock


class TestTracking(unittest.TestCase):

    def test_nothing_to_wait_for_is_not_tracked(self):
        h, _ = tracker()
        self.assertFalse(h.track(FID, b"p", "lora", 0, set(), set(), 2.0))
        self.assertEqual(len(h), 0)

    def test_hearing_an_expected_relayer_completes_the_hop(self):
        h, _ = tracker()
        self.assertTrue(h.track(FID, b"p", "lora", 0, {"b"}, set(), 2.0))
        self.assertTrue(h.heard(FID, "b", 1))
        self.assertEqual(len(h), 0)

    def test_any_copy_that_travelled_further_also_counts(self):
        h, _ = tracker()
        h.track(FID, b"p", "lora", 2, {"b"}, set(), 2.0)
        self.assertTrue(h.heard(FID, "z", 4))

    def test_a_copy_from_behind_does_not_count(self):
        h, _ = tracker()
        h.track(FID, b"p", "lora", 2, {"b"}, set(), 2.0)
        self.assertFalse(h.heard(FID, "z", 1))
        self.assertTrue(h.waiting_on(FID))

    def test_a_dependent_leaf_must_answer_too(self):
        h, _ = tracker()
        h.track(FID, b"p", "lora", 0, {"b"}, {"leaf"}, 2.0)
        self.assertFalse(h.heard(FID, "b", 1))
        self.assertTrue(h.link_ack(FID, "leaf"))

    def test_another_copy_that_could_reach_the_leaf_does_not_clear_it(self):
        # The 2026-12-15 soak: the Pixel and the tracker both relayed to the
        # laptop, each credited the other's coverage, and the laptop had
        # missed both copies. Only the leaf itself can clear the leaf.
        h, _ = tracker()
        h.track(FID, b"p", "lora", 0, {"b"}, {"leaf"}, 2.0)
        self.assertFalse(h.heard(FID, "b", 1, covers={"leaf"}))
        self.assertTrue(h.waiting_on(FID))
        self.assertTrue(h.link_ack(FID, "leaf"))

    def test_a_copy_from_the_leaf_itself_clears_it(self):
        h, _ = tracker()
        h.track(FID, b"p", "lora", 0, set(), {"leaf"}, 2.0)
        self.assertTrue(h.heard(FID, "leaf", 1))

    def test_coverage_heard_before_sending_does_not_clear_a_leaf(self):
        h, _ = tracker()
        self.assertTrue(h.track(FID, b"p", "lora", 1, set(), {"leaf"}, 2.0,
                                heard={"tracker": (1, {"leaf"})}))
        self.assertTrue(h.waiting_on(FID))

    def test_copies_heard_before_sending_are_credited(self):
        h, _ = tracker()
        self.assertFalse(h.track(FID, b"p", "lora", 1, {"b"}, set(), 2.0,
                                 heard={"b": (2, set())}))
        self.assertEqual(h.stats["acked_before_sent"], 1)


class TestRetransmission(unittest.TestCase):

    def test_retransmits_the_same_packet_with_backoff_then_gives_up(self):
        h, clock = tracker(attempts=3, backoff=2.0)
        h.track(FID, b"packet", "lora", 0, {"b"}, set(), 1.0)
        self.assertEqual(h.due(), [])
        clock.t += 1.0
        r = h.due()
        self.assertEqual([(x.packet, x.link, x.attempt) for x in r], [(b"packet", "lora", 2)])
        clock.t += 1.9
        self.assertEqual(h.due(), [])                     # second wait is 2 s
        clock.t += 0.1
        self.assertEqual([x.attempt for x in h.due()], [3])
        clock.t += 10
        self.assertEqual(h.due(), [])
        self.assertEqual(h.stats["gave_up"], 1)
        self.assertEqual(len(h), 0)

    def test_an_ack_stops_retransmission(self):
        h, clock = tracker()
        h.track(FID, b"p", "lora", 0, {"b"}, set(), 1.0)
        clock.t += 1.0
        self.assertEqual(len(h.due()), 1)
        h.heard(FID, "b", 1)
        clock.t += 100
        self.assertEqual(h.due(), [])

    def test_a_busy_channel_pushes_the_deadline_out(self):
        h, clock = tracker()
        h.track(FID, b"p", "lora", 0, {"b"}, set(), 1.0)
        h.busy(0.5)
        clock.t += 1.2
        self.assertEqual(h.due(), [])
        clock.t += 0.3
        self.assertEqual(len(h.due()), 1)

    def test_the_table_is_bounded(self):
        h, _ = tracker(max_tracked=2)
        for i in range(3):
            h.track((b"o", 1, i), b"p", "lora", 0, {"b"}, set(), 1.0)
        self.assertEqual(len(h), 2)
        self.assertFalse(h.waiting_on((b"o", 1, 0)))

    def test_the_timeout_covers_both_airtimes_and_the_relay_window(self):
        self.assertAlmostEqual(hopack.ack_timeout_s(0.1, 2.25, 0.2, 0.5), 3.35)

class TestHoldWhileTheRadioLinkIsDown(unittest.TestCase):

    def test_a_hold_moves_every_deadline_out(self):
        h, clock = tracker(attempts=4, jitter_s=0.0)
        h.track(FID, b"p", "lora", 0, {"b"}, set(), 2.0)
        clock.t += 1.5
        h.hold(10.0)
        clock.t += 1.0
        self.assertEqual(h.due(), [], "2.5 s in, but 10 s of it the link was down")
        clock.t += 10.0
        self.assertEqual([r.attempt for r in h.due()], [2])
        self.assertEqual(h.stats["held_s"], 10.0)

    def test_no_attempt_is_spent_while_held(self):
        h, clock = tracker(attempts=4, jitter_s=0.0)
        h.track(FID, b"p", "lora", 0, {"b"}, set(), 2.0)
        for _ in range(20):          # 20 s down, held a second at a time
            clock.t += 1.0
            h.hold(1.0)
            self.assertEqual(h.due(), [])
        self.assertEqual(h.stats["retransmitted"], 0)
        self.assertTrue(h.waiting_on(FID))


if __name__ == "__main__":
    unittest.main()
