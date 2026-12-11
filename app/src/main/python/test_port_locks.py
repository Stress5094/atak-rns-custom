"""port_locks: one owner per serial port (review finding 13)."""

import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import port_locks


class PortLocksTest(unittest.TestCase):
    def test_a_second_claim_is_refused_and_names_the_holder(self):
        p = port_locks.PortLocks()
        p.claim("/dev/ttyUSB0", "the TAK gateway")
        with self.assertRaises(port_locks.PortBusy) as cm:
            p.claim("/dev/ttyUSB0", "an RNode update")
        self.assertIn("the TAK gateway", str(cm.exception))
        p.claim("/dev/ttyUSB1", "an RNode update")      # other ports are free

    def test_release_by_another_owner_does_not_free_it(self):
        p = port_locks.PortLocks()
        p.claim("a", "x")
        p.release("a", "y")
        self.assertEqual(p.holder("a"), "x")
        p.release("a", "x")
        self.assertIsNone(p.holder("a"))

    def test_a_dead_owner_frees_the_port(self):
        p = port_locks.PortLocks()
        alive = [True]
        p.claim("a", "gw", alive=lambda: alive[0])
        with self.assertRaises(port_locks.PortBusy):
            p.claim("a", "other")
        alive[0] = False
        p.claim("a", "other")
        self.assertEqual(p.holder("a"), "other")

    def test_a_liveness_check_that_raises_counts_as_dead(self):
        p = port_locks.PortLocks()
        p.claim("a", "gw", alive=lambda: 1 / 0)
        self.assertIsNone(p.holder("a"))

    def test_run_holding_releases_even_on_error(self):
        p = port_locks.PortLocks()
        p.claim("a", "job")
        with self.assertRaises(RuntimeError):
            p.run_holding("a", "job", lambda: (_ for _ in ()).throw(RuntimeError()))
        self.assertIsNone(p.holder("a"))

    def test_exactly_one_of_many_simultaneous_claims_wins(self):
        p = port_locks.PortLocks()
        wins = []
        barrier = threading.Barrier(16)

        def go(i):
            barrier.wait()
            try:
                p.claim("a", "job%d" % i)
                wins.append(i)
            except port_locks.PortBusy:
                pass

        ts = [threading.Thread(target=go, args=(i,)) for i in range(16)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(wins), 1)


if __name__ == "__main__":
    unittest.main()
