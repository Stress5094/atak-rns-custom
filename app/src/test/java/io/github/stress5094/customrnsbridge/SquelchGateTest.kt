package io.github.stress5094.customrnsbridge

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SquelchGateTest {
    private val chunk = 0.2

    /** Feeds [s] seconds of a constant level, returning the next time. */
    private fun SquelchGate.run(level: Double, fromS: Double, s: Double): Double {
        var t = fromS
        repeat((s / chunk).toInt()) { feed(level, t); t += chunk }
        return t
    }

    @Test
    fun undecidedUntilFloorKnown() {
        val g = SquelchGate(chunk)
        g.feed(0.5, 0.0)
        assertFalse(g.active)
        assertFalse(g.busy())
    }

    /** The 2026-12-13 OnePlus -> Pixel envelope, at the 0.2 s chunk:
     *  quiet idle, click, ~1 s near-silent pre-roll, tones, tail click. */
    @Test
    fun peerBurstIsBusyFromTheClickOnward() {
        val g = SquelchGate(chunk)
        var t = g.run(0.0003, 0.0, 20.0)
        assertTrue(g.active)
        assertFalse(g.busy())
        g.feed(0.03, t); t += chunk                    // squelch click
        assertTrue("click opens the gate", g.busy())
        repeat(5) {                                    // pre-roll, 1.0 s
            g.feed(0.001, t); t += chunk
            assertTrue("pre-roll is held busy", g.busy())
        }
        repeat(15) {                                   // tones, 3.0 s
            g.feed(0.26, t); t += chunk
            assertTrue(g.busy())
        }
        // Silence after: busy for the hold, then clear.
        t = g.run(0.0003, t, SquelchGate.HOLD_S + 0.4)
        assertFalse("clears after the hold", g.busy())
    }

    @Test
    fun loudIdleHissDisablesTheGate() {
        // Squelch open: idle hiss around 0.7 RMS (2026-09-20). No loudness
        // check can work here; the gate must stand aside, not read busy.
        val g = SquelchGate(chunk)
        g.run(0.7, 0.0, 20.0)
        assertFalse(g.active)
        assertFalse(g.busy())
    }

    @Test
    fun floorIsALowPercentileSoTrafficDoesNotRaiseIt() {
        // A third of the time busy at tone level still leaves the floor at idle.
        val g = SquelchGate(chunk)
        var t = 0.0
        repeat(10) {
            t = g.run(0.0003, t, 4.0)
            t = g.run(0.26, t, 2.0)
        }
        assertTrue(g.active)
        assertEquals(0.0003, g.floor, 1e-9)
    }

    @Test
    fun preRollAloneIsNotEnough() {
        // The ~0.001 pre-roll is too close to the floor to trust on its own;
        // only the click (or tones) trigger, the hold carries the gap.
        val g = SquelchGate(chunk)
        val t = g.run(0.0003, 0.0, 20.0)
        g.feed(0.001, t)
        assertFalse(g.busy())
    }
}
