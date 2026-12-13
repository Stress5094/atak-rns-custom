package io.github.stress5094.customrnsbridge

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.os.SystemClock
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView

/**
 * A live receive-level bar for setting the radio's volume knob.
 *
 * Reads FmAudioBridgeService.liveRms/livePeak, which the receive loop
 * publishes for every captured chunk (~5 a second), and redraws on every
 * display frame while it is on screen. The 2 s status refresh plays no part,
 * so turning the knob moves the bar right away.
 *
 * WHAT IT SHOWS:
 *  - the bar: the current RMS. Rises at once and falls back over ~0.3 s, so
 *    a burst's level can be read rather than just flickering;
 *  - a hold tick: the highest RMS of the last HOLD_MS. A peer's burst lasts
 *    about 3 s, and the tick keeps it readable for a few seconds after it
 *    ends. It is not a max-hold: it lets go, so a level that comes DOWN shows
 *    up (fm_health's DEFAULT_PEAK_WINDOW_S explains why that matters);
 *  - the shaded band: the aim, fm_health's TARGET_RMS_LOW..HIGH;
 *  - "CLIPPING" when any sample of the last CLIP_MS hit SATURATED_PEAK.
 *
 * WHAT IT CANNOT SHOW: whether the level is a peer's burst or the radio's own
 * hiss. This chain's idle audio is loud (see FmAudioBridgeService's
 * listen-before-transmit notes), so set the knob against the reading DURING a
 * peer's transmission. Comparing the bar with and without a peer
 * transmitting is the way to tell.
 */
class RxLevelMeter(context: Context) : LinearLayout(context) {

    companion object {
        // fm_config.TARGET_PEAK_LOW/HIGH (0.25/0.45) and SATURATED_PEAK,
        // converted to RMS the way fm_health does (constant-envelope FSK:
        // rms = peak / sqrt(2)). THESE MUST TRACK fm_config.py; if the band
        // there moves, move it here too.
        const val TARGET_RMS_LOW = 0.25f / 1.41421356f
        const val TARGET_RMS_HIGH = 0.45f / 1.41421356f
        const val SATURATED_PEAK = 0.95f

        /** Full scale of the bar, in RMS. A full-scale sine is 0.707. */
        private const val SCALE_MAX = 0.75f
        private const val HOLD_MS = 4000L
        private const val CLIP_MS = 2000L
        /** No chunk for this long means the receive loop is not running. */
        private const val STALE_MS = 1500L
        /** Falls back to the current level at this fraction of the scale
         *  per second: from full scale to zero in about 0.3 s. */
        private const val RELEASE_PER_S = 2.5f
    }

    private val colorGood = Ui.res(context, R.color.status_good)
    private val colorWarn = Ui.res(context, R.color.status_warn)
    private val colorBad = Ui.res(context, R.color.status_bad)
    private val colorIdle = Ui.res(context, R.color.status_idle)
    private val colorBand = Ui.res(context, R.color.status_good_container)
    private val colorTrack = Ui.res(context, R.color.status_tile)
    private val colorHeading = Ui.res(context, R.color.status_heading)

    private val bar = Bar(context)
    private val readout = TextView(context).apply {
        Ui.style(this, Ui.Type.BODY_SMALL, Ui.res(context, R.color.status_idle))
    }

    private var shown = 0f
    private var holdLevel = 0f
    private var holdAtMs = 0L
    private var clipAtMs = 0L
    private var lastSeenChunkMs = 0L
    private var lastFrameMs = 0L
    private var running = false

    init {
        orientation = VERTICAL
        val d = resources.displayMetrics.density
        setPadding(0, (8 * d).toInt(), 0, (8 * d).toInt())
        addView(TextView(context).apply {
            text = "Receive level (live)"
            Ui.style(this, Ui.Type.LABEL_LARGE, Ui.res(context, R.color.status_heading))
        })
        addView(bar, LayoutParams(LayoutParams.MATCH_PARENT, (26 * d).toInt()).apply {
            topMargin = (4 * d).toInt()
            bottomMargin = (4 * d).toInt()
        })
        addView(readout)
    }

    private val frame = object : Runnable {
        override fun run() {
            if (!running) return
            tick()
            postOnAnimation(this)
        }
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        updateRunning()
    }

    override fun onDetachedFromWindow() {
        super.onDetachedFromWindow()
        running = false
        removeCallbacks(frame)
    }

    override fun onVisibilityAggregated(isVisible: Boolean) {
        super.onVisibilityAggregated(isVisible)
        updateRunning()
    }

    private fun updateRunning() {
        val want = isAttachedToWindow && isShown
        if (want && !running) {
            running = true
            lastFrameMs = SystemClock.elapsedRealtime()
            postOnAnimation(frame)
        } else if (!want && running) {
            running = false
            removeCallbacks(frame)
        }
    }

    private fun tick() {
        val now = SystemClock.elapsedRealtime()
        val dt = (now - lastFrameMs).coerceIn(0L, 200L) / 1000f
        lastFrameMs = now

        val at = FmAudioBridgeService.liveAtMs
        val stale = at == 0L || now - at > STALE_MS
        val transmitting = !stale && FmAudioBridgeService.liveTransmitting
        val rms = if (stale || transmitting) 0f else FmAudioBridgeService.liveRms

        // Hold and clip are taken once per chunk, not per frame, so a chunk
        // is not counted again on every frame it stays the latest.
        if (!stale && !transmitting && at != lastSeenChunkMs) {
            lastSeenChunkMs = at
            if (rms >= holdLevel || now - holdAtMs > HOLD_MS) {
                holdLevel = rms
                holdAtMs = now
            }
            if (FmAudioBridgeService.livePeak >= SATURATED_PEAK) clipAtMs = now
        }
        if (now - holdAtMs > HOLD_MS) holdLevel = rms

        shown = if (rms >= shown) rms
                else maxOf(rms, shown - RELEASE_PER_S * SCALE_MAX * dt)

        val clipping = clipAtMs != 0L && now - clipAtMs <= CLIP_MS
        bar.level = shown
        bar.hold = holdLevel
        bar.fill = when {
            clipping -> colorBad
            shown > TARGET_RMS_HIGH -> colorWarn
            shown >= TARGET_RMS_LOW -> colorGood
            else -> colorIdle
        }
        bar.invalidate()

        val text = when {
            stale -> "no audio from the radio -- FM receive is not running"
            transmitting -> "transmitting -- this phone cannot hear while keyed"
            else -> {
                val held = holdLevel
                val advice = when {
                    clipping -> "CLIPPING -- turn the receiving radio down"
                    held > TARGET_RMS_HIGH -> "loud -- ease the radio down"
                    held >= TARGET_RMS_LOW -> "in the aim band"
                    else -> "below the aim band"
                }
                "now %.2f   held %.2f   aim %.2f-%.2f   %s".format(
                    rms, held, TARGET_RMS_LOW, TARGET_RMS_HIGH, advice)
            }
        }
        if (readout.text != text) readout.text = text
        readout.setTextColor(when {
            clipping -> colorBad
            stale || transmitting -> colorIdle
            holdLevel > TARGET_RMS_HIGH -> colorWarn
            else -> colorIdle
        })
    }

    private inner class Bar(context: Context) : View(context) {
        var level = 0f
        var hold = 0f
        var fill = colorIdle

        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val rect = RectF()
        private val radius = 4 * resources.displayMetrics.density

        private fun x(v: Float) = width * (v / SCALE_MAX).coerceIn(0f, 1f)

        override fun onDraw(canvas: Canvas) {
            val h = height.toFloat()
            paint.color = colorTrack
            rect.set(0f, 0f, width.toFloat(), h)
            canvas.drawRoundRect(rect, radius, radius, paint)

            paint.color = colorBand
            rect.set(x(TARGET_RMS_LOW), 0f, x(TARGET_RMS_HIGH), h)
            canvas.drawRect(rect, paint)

            paint.color = fill
            rect.set(0f, h * 0.2f, x(level), h * 0.8f)
            canvas.drawRoundRect(rect, radius, radius, paint)

            if (hold > 0f) {
                paint.color = colorHeading
                val hx = x(hold)
                val w = 2 * resources.displayMetrics.density
                rect.set(hx - w / 2, 0f, hx + w / 2, h)
                canvas.drawRect(rect, paint)
            }
        }
    }

}
