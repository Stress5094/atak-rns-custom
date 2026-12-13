package io.github.stress5094.customrnsbridge

/**
 * "Is the receiving radio's squelch open?", for listen-before-transmit.
 *
 * WHY THIS EXISTS ALONGSIDE fm_carrier's tone detector: that detector only
 * sees a peer once its DATA TONES are on the air, and a peer's transmission
 * does not start with them. Measured 2026-12-13, OnePlus -> Pixel, the Pixel's
 * raw capture (fm_rx_dump), identical on two bursts, times from the OnePlus's
 * PTT:
 *
 *     0.0-0.4 s   nothing (the radio keying up)        rms 0.0000
 *     0.4-0.5 s   squelch-open click                   rms 0.015-0.06
 *     0.5-1.5 s   carrier, near-silent pre-roll        rms ~0.001
 *     1.5-4.4 s   data tones                           rms ~0.26
 *     idle, squelch closed                             rms 0.0003
 *
 * So for ~1.5 s, plus the tone detector's own reaction time, a peer is on the
 * air and the channel reads clear. In the Dec 12-13 logs, 140 transmissions
 * keyed into a peer's, every one with the tone detector reading idle, at
 * 0-2.3 s into the peer's transmission. This gate catches the squelch click
 * at ~0.4 s and holds through the pre-roll until the tones take over.
 *
 * ONLY WHEN SQUELCH IS IN USE. With squelch open (or no squelch) the idle
 * audio is loud hiss -- 2026-09-20 measured RMS 0.65-0.75 with no traffic --
 * and no loudness check can tell traffic from that; that is why fm_carrier
 * looks at the shape of the spectrum instead. So the gate tracks the idle
 * level and switches itself off (reads "not busy", leaving the tone
 * detector to decide alone) whenever that level is above SQUELCHED_IDLE_MAX.
 *
 * Pure logic, fed one RMS per receive chunk with a clock, so it is testable
 * on the JVM (SquelchGateTest).
 */
class SquelchGate(
    private val chunkS: Double,
    private val floorSpanS: Double = FLOOR_SPAN_S,
) {
    companion object {
        /** The idle floor is the FLOOR_PERCENTILE of the last FLOOR_SPAN_S of
         *  chunk levels. A percentile of everything, as fm_carrier does, so a
         *  floor set wrong cannot lock itself in. Bursts are a minority of
         *  air time, so a low percentile is the idle level. */
        const val FLOOR_SPAN_S = 60.0
        const val FLOOR_PERCENTILE = 0.20
        /** Trust the floor only after this much audio. */
        const val FLOOR_MIN_S = 3.0

        /** An idle floor above this means squelch is not closing: the gate
         *  stands aside. Measured idle with squelch closed is 0.0003; the
         *  quietest a peer's carrier ever reads (the pre-roll) is ~0.001, so
         *  a floor at 0.003 would already hide it. */
        const val SQUELCHED_IDLE_MAX = 0.003

        /** Busy when a chunk is this many times the floor AND at least
         *  BUSY_MIN_RMS. The click is 50-200x the measured floor; the 0.001
         *  pre-roll is deliberately NOT relied on (3x, too close to call),
         *  the hold below covers it instead. */
        const val BUSY_RATIO = 6.0
        const val BUSY_MIN_RMS = 0.002

        /** Stays busy this long after the last loud chunk, to bridge the
         *  ~1 s near-silent pre-roll between the squelch click and the tones. */
        const val HOLD_S = 1.6
    }

    private val history = DoubleArray(maxOf(1, (floorSpanS / chunkS).toInt()))
    private var count = 0
    private var next = 0
    private var sinceFloorUpdate = 0
    private val floorEvery = maxOf(1, (1.0 / chunkS).toInt())

    /** The tracked idle level, or NaN until FLOOR_MIN_S of audio. */
    var floor = Double.NaN
        private set
    private var lastLoudAtS = Double.NEGATIVE_INFINITY
    private var nowS = 0.0

    /** Squelch appears to be closing on an idle channel, so the gate is
     *  making decisions at all. */
    val active: Boolean get() = !floor.isNaN() && floor <= SQUELCHED_IDLE_MAX

    val threshold: Double get() =
        if (floor.isNaN()) Double.NaN else maxOf(BUSY_MIN_RMS, floor * BUSY_RATIO)

    /** Feed one receive chunk's RMS (0..1 of full scale) at time [atS]
     *  (seconds, any monotonic origin). */
    fun feed(rms: Double, atS: Double) {
        nowS = atS
        history[next] = rms
        next = (next + 1) % history.size
        if (count < history.size) count++
        if (++sinceFloorUpdate >= floorEvery && count * chunkS >= FLOOR_MIN_S) {
            sinceFloorUpdate = 0
            val sorted = history.copyOf(count).also { it.sort() }
            floor = sorted[((count - 1) * FLOOR_PERCENTILE).toInt()]
        }
        if (active && rms >= threshold) lastLoudAtS = atS
    }

    /** Is a peer's carrier (squelch open) on the channel right now? Always
     *  false while the gate is inactive. */
    fun busy(): Boolean = active && nowS - lastLoudAtS <= HOLD_S
}
