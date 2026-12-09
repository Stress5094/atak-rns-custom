package io.github.stress5094.customrnsbridge

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbManager
import android.net.Uri
import android.util.Log
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.core.content.ContextCompat
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.google.android.material.progressindicator.LinearProgressIndicator
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * Flash tab: write firmware to a tracker board over USB.
 *
 * OFF BY DEFAULT, behind Advanced settings, because this overwrites the
 * firmware of whatever is plugged in. Nobody should meet it by accident while
 * looking for the map.
 *
 * THE PROTOCOL IS NOT REIMPLEMENTED HERE. `tracker_flash.py` drives
 * `esp_flash.py`, the same file the laptop runs. Kotlin's whole job is to own
 * the things only Android can: the USB device, the permission grant, the
 * endpoints, and a file to read the image from. A second implementation of a
 * ROM bootloader protocol would be a second thing to keep correct, and the
 * Python one is the one proven on hardware.
 *
 * WHY A FACTORY AND NOT A PORT: a flash drops the board into its ROM
 * bootloader and back out again, so the USB device re-enumerates TWICE during
 * one run and the connection in hand dies each time. Every stage therefore
 * asks for the device as it is now. On this board the vendor/product id is the
 * same in both modes (0x303A/0x1001 -- measured), so with the entry in
 * device_filter.xml and "always open with this app" ticked, Android re-grants
 * permission by itself and the run is not interrupted by a prompt.
 */
class TrackerFlashUi(private val act: MainActivity) {

    companion object {
        /**
         * Everything the flasher says also goes to the system log under this
         * tag, not only to the pane on screen.
         *
         * A write takes two minutes and can leave a board unbootable, and
         * until 2026-11-28 its only record was a TextView: reading a run meant
         * scraping the display, which is exactly what broke when the board's
         * USB name turned out to end in a zero byte and took the dump tool
         * down with it. `adb logcat -s TrackerFlash -v epoch` now gives a
         * timestamped trace that can be joined against a desktop record
         * afterwards, the way every run.sh under results/ already does.
         */
        private const val TAG = "TrackerFlash"

        /**
         * One flash at a time across ALL TrackerFlashUi instances, not just
         * this view. The per-instance `busy` flag did not stop a second press
         * after the tab was rebuilt: on 2026-11-29 two workers wrote to the
         * same board, the second starting while the first waited at a block
         * boundary, and both died with Bulk write failed.
         */
        @Volatile private var flashBusy = false

        /**
         * The run in progress, owned by the PROCESS rather than the view.
         * MainActivity is rebuilt on rotation, and with it this class; a
         * per-instance busy flag, log and progress bar made a two-minute
         * flash look idle (buttons enabled, log empty) the moment the phone
         * turned (review finding 23). The worker writes here, on the main
         * thread, and whichever instance is current draws it.
         */
        private object Run {
            val lines = ArrayList<String>()
            var status = ""
            var barVisible = false
            var indeterminate = true
            var progress = 0
            var ui: java.lang.ref.WeakReference<TrackerFlashUi>? = null

            fun redraw() { ui?.get()?.renderRun() }
        }

        /** Espressif USB Serial/JTAG: the S3 in firmware AND in the ROM. */
        const val ESP_VENDOR_ID = 0x303A
        const val ESP_PRODUCT_ID = 0x1001

        private const val PERMISSION_ACTION =
            "io.github.stress5094.customrnsbridge.USB_FLASH_PERMISSION"
        private const val PERMISSION_WAIT_S = 60L

        /** Where a .bin can be dropped without any storage permission. */
        fun imageDir(c: Context): File? = c.getExternalFilesDir("firmware")

        /**
         * The firmware shipped inside the app, so a board can be commissioned
         * in a field with no signal -- which is the whole reason for flashing
         * from a handset rather than a laptop. It costs ~2 MB of APK per board
         * variant and makes a firmware release an app release; both were
         * accepted knowingly.
         *
         * Written by the laptop's firmware bundler, which validates the image
         * before it is copied and records it in MANIFEST.txt.
         */
        private const val BUNDLE_DIR = "firmware"
        private const val BUNDLE_MANIFEST = "firmware/MANIFEST.txt"

        /** What the manifest says is bundled, or null when nothing is. */
        fun bundledInfo(c: Context): Map<String, String>? = try {
            val out = HashMap<String, String>()
            c.assets.open(BUNDLE_MANIFEST).bufferedReader().useLines { lines ->
                for (raw in lines) {
                    val line = raw.trim()
                    if (line.isEmpty() || line.startsWith("#")) continue
                    val i = line.indexOf('=')
                    if (i > 0) out[line.substring(0, i)] = line.substring(i + 1)
                }
            }
            if (out["file"] == null) null else out
        } catch (e: Exception) {
            null        // no bundle in this build; the tab still works
        }

        /**
         * The bundled image as a FILE, because the flasher reads a path and an
         * asset is not one. Extracted once into the cache and reused; a cached
         * copy of the wrong size is replaced rather than trusted, so a write
         * interrupted by a kill cannot leave a truncated image behind. The
         * content is validated again by the Python side before anything is
         * written to a board, so this size check is the cheap guard and not
         * the only one.
         */
        fun bundledImage(c: Context): File? {
            val man = bundledInfo(c) ?: return null
            val name = man["file"] ?: return null
            val want = man["bytes"]?.toLongOrNull() ?: -1L
            val dest = File(c.cacheDir, "bundled-$name")
            if (dest.isFile && want >= 0 && dest.length() == want) return dest
            return try {
                c.assets.open("$BUNDLE_DIR/$name").use { ins ->
                    dest.outputStream().use { ins.copyTo(it) }
                }
                if (want >= 0 && dest.length() != want) {
                    dest.delete()
                    null
                } else {
                    dest
                }
            } catch (e: Exception) {
                dest.delete()
                null
            }
        }

        /** Enabled in Advanced settings; the tab does not exist until it is. */
        fun enabled(c: Context): Boolean =
            c.getSharedPreferences("advanced", Context.MODE_PRIVATE)
                .getBoolean("tracker_flashing", false)

        fun setEnabled(c: Context, on: Boolean) {
            c.getSharedPreferences("advanced", Context.MODE_PRIVATE)
                .edit().putBoolean("tracker_flashing", on).apply()
        }
    }

    private val usb by lazy {
        act.getSystemService(Context.USB_SERVICE) as UsbManager
    }
    private val worker = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    private lateinit var deviceLine: TextView
    private lateinit var imageLine: TextView
    private lateinit var statusLine: TextView
    private lateinit var logView: TextView
    private lateinit var bar: LinearProgressIndicator
    private lateinit var flashButton: com.google.android.material.button.MaterialButton
    private lateinit var pickButton: com.google.android.material.button.MaterialButton
    private lateinit var provisionButton: com.google.android.material.button.MaterialButton
    private lateinit var generateButton: com.google.android.material.button.MaterialButton
    private lateinit var provisionNewButton: com.google.android.material.button.MaterialButton
    private lateinit var meshKeyLine: TextView
    private lateinit var newKeyInput: EditText
    private lateinit var nodeNameInput: EditText
    private lateinit var callsignInput: EditText
    private lateinit var suggestButton: com.google.android.material.button.MaterialButton
    private lateinit var renameButton: com.google.android.material.button.MaterialButton
    // A first suggestion is filled in once, so a tracker that is provisioned
    // without anyone touching the name still gets a distinct one; and the
    // callsign follows the name until the operator types a callsign of their
    // own.
    private var suggestedOnce = false
    private var autoCallsign = ""

    private var chosen: File? = null
    private val busy: Boolean get() = flashBusy
    private var hasMeshKey = false
    // The bundled image is unpacked (about 2 MB) off the main thread.
    private var imagesLoading = false

    // -- discovery ---------------------------------------------------------

    private fun boards(): List<UsbDevice> = usb.deviceList.values.filter {
        (it.vendorId == ESP_VENDOR_ID && it.productId == ESP_PRODUCT_ID) ||
            hasCdc(it)
    }

    private fun hasCdc(d: UsbDevice): Boolean {
        for (i in 0 until d.interfaceCount) {
            val c = d.getInterface(i).interfaceClass
            if (c == UsbConstants.USB_CLASS_CDC_DATA ||
                c == UsbConstants.USB_CLASS_COMM) return true
        }
        return false
    }

    /**
     * Blocks until the user answers. Must NOT be called on the main thread --
     * it is called from the flashing worker, which is also the only place it
     * can usefully wait.
     */
    private fun ensurePermission(dev: UsbDevice): Boolean {
        if (usb.hasPermission(dev)) return true
        val latch = CountDownLatch(1)
        var granted = false
        val rx = object : BroadcastReceiver() {
            override fun onReceive(c: Context?, i: Intent?) {
                if (i?.action != PERMISSION_ACTION) return
                granted = i.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false)
                latch.countDown()
            }
        }
        ContextCompat.registerReceiver(act, rx, IntentFilter(PERMISSION_ACTION),
            ContextCompat.RECEIVER_NOT_EXPORTED)
        try {
            // FLAG_MUTABLE: the USB service fills in the result extras, so an
            // immutable PendingIntent silently never reports a grant.
            val flags = if (Build.VERSION.SDK_INT >= 31)
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE
            else PendingIntent.FLAG_UPDATE_CURRENT
            val pi = PendingIntent.getBroadcast(
                act, 0, Intent(PERMISSION_ACTION).setPackage(act.packageName),
                flags)
            usb.requestPermission(dev, pi)
            latch.await(PERMISSION_WAIT_S, TimeUnit.SECONDS)
        } finally {
            try { act.unregisterReceiver(rx) } catch (_: Exception) {}
        }
        return granted && usb.hasPermission(dev)
    }

    // -- the port handed to Python ----------------------------------------

    /**
     * One USB connection, with the five operations the flasher needs.
     *
     * setDtr/setRts are the whole reason this exists: they are how the chip is
     * put into download mode and taken out again, and they used to be no-ops
     * in BulkOnlyCdcDriver (see its comment).
     */
    inner class FlashPort(
        private val conn: UsbDeviceConnection,
        private val port: com.hoho.android.usbserial.driver.UsbSerialPort
    ) {
        private val buf = ByteArray(4096)

        /** Returns what arrived, possibly nothing: the caller polls. */
        fun read(n: Int): ByteArray {
            val want = if (n in 1..buf.size) n else buf.size
            val got = try {
                port.read(buf, READ_TIMEOUT_MS)
            } catch (_: Exception) {
                return ByteArray(0)
            }
            if (got <= 0) return ByteArray(0)
            return buf.copyOf(minOf(got, want))
        }

        fun write(data: ByteArray) {
            port.write(data, WRITE_TIMEOUT_MS)
        }

        fun setDtr(v: Boolean) { port.dtr = v }
        fun setRts(v: Boolean) { port.rts = v }

        fun close() {
            try { port.close() } catch (_: Exception) {}
            try { conn.close() } catch (_: Exception) {}
        }
    }

    /** `open()` is called once per stage, because the device keeps changing. */
    inner class PortFactory {
        fun open(): FlashPort {
            var last: Exception? = null
            for (attempt in 0 until 10) {
                val dev = boards().firstOrNull()
                if (dev == null) {
                    last = RuntimeException(
                        "no board attached. A flash re-enumerates the board " +
                            "twice; if it has been unplugged, start again.")
                    Thread.sleep(200)
                    continue
                }
                if (!ensurePermission(dev)) {
                    throw RuntimeException(
                        "USB permission refused for ${dev.deviceName}. Tick " +
                            "\"always open with this app\" or the prompt will " +
                            "return mid-flash.")
                }
                val conn = usb.openDevice(dev)
                if (conn == null) {
                    last = RuntimeException("could not open ${dev.deviceName}")
                    Thread.sleep(200)
                    continue
                }
                val driver = BulkOnlyCdcDriver(dev)
                val port = driver.ports[0]
                try {
                    port.open(conn)
                    return FlashPort(conn, port)
                } catch (e: Exception) {
                    // The radio bridge releases the interface asynchronously.
                    // Losing that race used to abort a flash before the ROM
                    // was even reached ("Failed to claim interface").
                    try { port.close() } catch (_: Exception) {}
                    try { conn.close() } catch (_: Exception) {}
                    last = e
                    Thread.sleep(200)
                }
            }
            throw RuntimeException(
                "could not claim the board after 10 attempts: ${last?.message}")
        }
    }

    inner class LogSink {
        fun log(m: String) = append(m)
    }

    inner class ProgressSink {
        fun progress(seq: Int, blocks: Int) {
            val pct = if (blocks > 0) (100L * seq / blocks).toInt() else 0
            // Already throttled by the flasher, which reports every 64th block
            // and the last, so this is a handful of lines over two minutes.
            Log.i(TAG, "writing $seq/$blocks blocks ($pct%)")
            main.post {
                Run.indeterminate = false
                Run.progress = pct
                Run.status = "writing $seq/$blocks blocks ($pct%)"
                Run.redraw()
            }
        }
    }

    // -- UI ----------------------------------------------------------------

    fun buildPage(): View {
        val box = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(16), dp(20), dp(20))
        }

        box.addView(TextView(act).apply {
            text = "Tracker flashing"
            Ui.heading(this)
        })
        box.addView(TextView(act).apply {
            text = "Writes firmware to a tracker board over USB, through the " +
                "board's ROM bootloader and a small in-RAM stub. This is the " +
                "only method that can recover a board that will not start."
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
            setPadding(0, dp(4), 0, dp(12))
        })

        deviceLine = TextView(act).apply {
            Ui.style(this, Ui.Type.BODY_MEDIUM)
        }
        box.addView(deviceLine)

        imageLine = TextView(act).apply {
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
            setPadding(0, dp(2), 0, dp(10))
        }
        box.addView(imageLine)

        pickButton = Ui.outlined(act, "Choose image").apply {
            setOnClickListener { act.pickFirmwareImage() }
            isEnabled = false        // refresh() enables it when the tab opens
        }
        box.addView(pickButton)

        flashButton = Ui.danger(act, "Flash board").apply {
            setOnClickListener { confirmAndFlash() }
            isEnabled = false
        }
        box.addView(flashButton)

        bar = LinearProgressIndicator(act).apply {
            isIndeterminate = false
            progress = 0
            visibility = View.GONE
        }
        box.addView(bar)

        statusLine = TextView(act).apply {
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
            setPadding(0, dp(6), 0, dp(6))
            text = "idle"
        }
        box.addView(statusLine)

        // -- Names ----------------------------------------------------------
        // Two names, in two places: the NODE NAME is how phones list the
        // tracker (with its node id after it); the CALLSIGN is the label on its
        // marker in ATAK. Both are filled in with a random "word-trkr" so no
        // two trackers look alike on the map. Clear a field to leave that name
        // as the tracker already has it.
        box.addView(TextView(act).apply {
            text = "Name"
            Ui.heading(this)
            setPadding(0, dp(12), 0, dp(4))
        })
        box.addView(TextView(act).apply {
            text = "The name is how phones list this tracker, followed by its " +
                "node id. The callsign is its label in ATAK. Clear a box to " +
                "keep what the tracker has now."
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
            setPadding(0, 0, 0, dp(6))
        })
        nodeNameInput = EditText(act).apply {
            hint = "Name, e.g. maple-trkr"
            setSingleLine(true)
            filters = arrayOf(android.text.InputFilter.LengthFilter(31))
            Ui.style(this, Ui.Type.BODY_MEDIUM)
            addTextChangedListener(object : android.text.TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun afterTextChanged(s: android.text.Editable?) {
                    val name = s?.toString().orEmpty().trim()
                    val cs = callsignInput.text.toString().trim()
                    if (cs.isEmpty() || cs == autoCallsign) {
                        autoCallsign = name.take(23)
                        callsignInput.setText(autoCallsign)
                    }
                    refresh()
                }
            })
        }
        box.addView(nodeNameInput)
        callsignInput = EditText(act).apply {
            hint = "Callsign in ATAK (follows the name)"
            setSingleLine(true)
            filters = arrayOf(android.text.InputFilter.LengthFilter(23))
            Ui.style(this, Ui.Type.BODY_MEDIUM)
            addTextChangedListener(object : android.text.TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun afterTextChanged(s: android.text.Editable?) { refresh() }
            })
        }
        box.addView(callsignInput)
        suggestButton = Ui.outlined(act, "New random name").apply {
            setOnClickListener { suggestName(force = true) }
        }
        box.addView(suggestButton)
        renameButton = Ui.tonal(act, "Rename only (keeps the key)").apply {
            setOnClickListener { confirmAndRename() }
            isEnabled = false
        }
        box.addView(renameButton)

        box.addView(TextView(act).apply {
            text = "Provision key"
            Ui.heading(this)
            setPadding(0, dp(12), 0, dp(4))
        })

        // -- Join this phone's mesh (the safe, common action) ---------------
        box.addView(TextView(act).apply {
            text = "Join this phone's mesh"
            Ui.style(this, Ui.Type.TITLE_SMALL, Ui.onSurface(act))
            setPadding(0, dp(6), 0, dp(2))
        })
        meshKeyLine = TextView(act).apply {
            Ui.style(this, Ui.Type.BODY_MEDIUM, Ui.onSurfaceVariant(act))
            setPadding(0, dp(0), 0, dp(6))
            text = "Mesh key  \u2014"
        }
        box.addView(meshKeyLine)
        provisionButton = Ui.filled(act, "Provision with this key").apply {
            setOnClickListener { confirmAndProvision() }
            isEnabled = false
        }
        box.addView(provisionButton)

        // -- Start a new mesh (the rare, risky action) ----------------------
        box.addView(TextView(act).apply {
            text = "or start a brand-new mesh"
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
            setPadding(0, dp(14), 0, dp(4))
            gravity = android.view.Gravity.CENTER
        })
        box.addView(TextView(act).apply {
            text = "Generates a NEW passphrase. Every phone must be re-keyed " +
                "to match, or the tracker will be alone on its own mesh."
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.error(act))
            setPadding(0, dp(0), 0, dp(6))
        })
        generateButton = Ui.outlined(act, "Generate new key").apply {
            setOnClickListener { generatePassphrase() }
        }
        box.addView(generateButton)
        newKeyInput = EditText(act).apply {
            hint = "New key (copy it to the other phones)"
            setSingleLine(true)
            Ui.style(this, Ui.Type.BODY_MEDIUM)
        }
        box.addView(newKeyInput)
        provisionNewButton = Ui.danger(act, "Provision with this new key").apply {
            setOnClickListener { confirmAndProvisionNew() }
            isEnabled = false
        }
        box.addView(provisionNewButton)

        box.addView(TextView(act).apply {
            text = "Log"
            Ui.heading(this)
            setPadding(0, dp(10), 0, dp(4))
        })
        logView = TextView(act).apply {
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
            typeface = android.graphics.Typeface.MONOSPACE
            textSize = 11f
            setTextIsSelectable(true)
        }
        box.addView(ScrollView(act).apply {
            addView(logView)
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(220))
        })
        // Not refresh() here: pageVisible(true) does it on the first tap.
        // Only a run that is already going (this page rebuilt mid-flash) is
        // drawn now.
        Run.ui = java.lang.ref.WeakReference(this)
        if (flashBusy || Run.lines.isNotEmpty()) renderRun()
        return box
    }

    /** Draw the run state (Run) into this instance's views. */
    private fun renderRun() {
        if (!::logView.isInitialized) return
        logView.text = Run.lines.joinToString("\n")
        if (Run.status.isNotEmpty()) statusLine.text = Run.status
        bar.visibility = if (Run.barVisible) View.VISIBLE else View.GONE
        bar.isIndeterminate = Run.indeterminate
        if (!Run.indeterminate) bar.progress = Run.progress
        val keepOn = android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
        if (flashBusy) act.window.addFlags(keepOn) else act.window.clearFlags(keepOn)
        refresh()
    }

    /** A run starts: clear the record and show it as under way. */
    private fun beginRun(status: String) {
        Run.lines.clear()
        Run.status = status
        Run.barVisible = true
        Run.indeterminate = true
        Run.progress = 0
        renderRun()
    }

    /** A run ended; called on the main thread. */
    private fun endRun(verdict: String, progress: Int?, keepBar: Boolean) {
        Run.status = verdict
        Run.indeterminate = false
        if (progress != null) Run.progress = progress
        Run.barVisible = keepBar
        Run.redraw()
    }

    fun pageVisible(visible: Boolean) {
        if (visible) {
            refresh()
            refreshMeshKey()
            suggestName(force = false)
        }
    }

    /**
     * Fill the name and callsign with a fresh "word-trkr". Without `force` it
     * only fills an empty page, and only once, so it never overwrites what the
     * operator typed or cleared on purpose.
     */
    private fun suggestName(force: Boolean) {
        if (!force && (suggestedOnce || nodeNameInput.text.isNotBlank())) return
        suggestedOnce = true
        worker.execute {
            try {
                if (!Python.isStarted()) return@execute
                val name = Python.getInstance()
                    .getModule("tracker_provision")
                    .callAttr("suggest_name").toString()
                main.post {
                    // Setting the name moves the callsign with it, unless the
                    // operator has typed a callsign of their own.
                    nodeNameInput.setText(name)
                    if (force) callsignInput.setText(name.take(23))
                    autoCallsign = name.take(23)
                }
            } catch (e: Exception) {
                append("error: ${e.javaClass.simpleName}: ${e.message}")
            }
        }
    }

    private fun namesSummary(): String {
        val name = nodeNameInput.text.toString().trim()
        val callsign = callsignInput.text.toString().trim()
        return buildString {
            if (name.isNotEmpty()) append("node name '$name'")
            if (name.isNotEmpty() && callsign.isNotEmpty()) append(" and ")
            if (callsign.isNotEmpty()) append("callsign '$callsign'")
        }
    }

    private fun confirmAndRename() {
        val dev = boards().firstOrNull() ?: return
        val what = namesSummary()
        if (what.isEmpty()) return
        MaterialAlertDialogBuilder(act)
            .setTitle("Rename this tracker?")
            .setMessage(
                "Sets $what on ${Ui.usbName(dev.productName, dev.deviceName)}.\n\n" +
                    "The mesh key is not touched. The board reboots to apply " +
                    "the name (~30 s). Phones list it under the new name, and " +
                    "ATAK shows the new callsign on its marker.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Rename") { _, _ -> runProvision(Mode.RENAME) }
            .show()
    }

    private fun dp(v: Int) = (v * act.resources.displayMetrics.density).toInt()

    private fun append(m: String) {
        // Logged here rather than at each call site so nothing can be added
        // later that shows on screen and leaves no trace.
        Log.i(TAG, m)
        main.post {
            Run.lines.add(m)
            // The log is the record of what happened to the board; keep it
            // bounded but generous.
            while (Run.lines.size > 400) Run.lines.removeAt(0)
            Run.ui?.get()?.let { ui ->
                if (ui::logView.isInitialized) ui.logView.text = Run.lines.joinToString("\n")
            }
        }
    }

    /**
     * Images the phone can see without asking for storage permission.
     *
     * A file somebody dropped in deliberately comes FIRST, because choosing to
     * put it there is a clearer statement of intent than the default, and the
     * bundled one is always available as the fallback.
     */
    private fun candidates(): List<File> {
        val dropped = imageDir(act)?.let { dir ->
            dir.mkdirs()
            dir.listFiles()?.filter { it.isFile && it.name.endsWith(".bin") }
                ?.sortedByDescending { it.lastModified() }
        } ?: emptyList()
        val bundled = bundledImage(act)
        return if (bundled == null) dropped else dropped + bundled
    }

    /** True when this File is the copy extracted from the app's own assets. */
    private fun isBundled(f: File): Boolean =
        f.parentFile == act.cacheDir && f.name.startsWith("bundled-")

    private fun refresh() {
        val devs = boards()
        deviceLine.text = when {
            devs.isEmpty() -> "No board attached."
            else -> "Board: ${Ui.usbName(devs[0].productName, devs[0].deviceName)}" +
                "  (%04x:%04x)".format(devs[0].vendorId, devs[0].productId)
        }
        if (chosen == null && !imagesLoading) {
            // candidates() can unpack the 2 MB bundled image: never on the
            // main thread (review finding 23).
            imagesLoading = true
            worker.execute {
                val first = candidates().firstOrNull()
                main.post {
                    imagesLoading = false
                    if (chosen == null) chosen = first
                    if (::imageLine.isInitialized) refresh()
                }
            }
        }
        val c = chosen
        imageLine.text = when {
            c == null && imagesLoading -> "Preparing the built-in image…"
            c == null -> "No image chosen, and this build bundles none. Put a " +
                ".bin in ${imageDir(act)?.absolutePath ?: "the app's files directory"} " +
                "or press Choose image."
            isBundled(c) -> {
                val man = bundledInfo(act)
                "Image: the one built into this app" +
                    (man?.get("chip")?.let { ", for $it" } ?: "") +
                    " (${c.length()} bytes)"
            }
            else -> "Image: ${c.name} (${c.length()} bytes)"
        }
        flashButton.isEnabled = !busy && devs.isNotEmpty() && c != null
        pickButton.isEnabled = !busy
        provisionButton.isEnabled = !busy && devs.isNotEmpty() && hasMeshKey
        provisionNewButton.isEnabled =
            !busy && devs.isNotEmpty() && newKeyInput.text.isNotBlank()
        suggestButton.isEnabled = !busy
        renameButton.isEnabled = !busy && devs.isNotEmpty() &&
            (nodeNameInput.text.isNotBlank() || callsignInput.text.isNotBlank())
    }

    /** Called by MainActivity once the document picker returns. */
    fun onImagePicked(uri: Uri?) {
        if (uri == null) return
        worker.execute {
            try {
                // Copied into the app's own storage because the flasher reads a
                // PATH, and a content:// URI is not one. Named from the source
                // so the log says which file was written.
                val name = (uri.lastPathSegment ?: "firmware.bin")
                    .substringAfterLast('/').ifEmpty { "firmware.bin" }
                val dest = File(act.cacheDir, "flash-$name")
                act.contentResolver.openInputStream(uri)!!.use { ins ->
                    dest.outputStream().use { ins.copyTo(it) }
                }
                chosen = dest
                append("chose ${dest.name} (${dest.length()} bytes)")
                main.post { refresh() }
            } catch (e: Exception) {
                append("error: could not read that file: ${e.message}")
            }
        }
    }

    private fun confirmAndFlash() {
        val img = chosen ?: return
        val dev = boards().firstOrNull() ?: return
        MaterialAlertDialogBuilder(act)
            .setTitle("Overwrite the firmware?")
            .setMessage(
                "This writes ${img.name} to " +
                    "${Ui.usbName(dev.productName, dev.deviceName)}.\n\n" +
                    "It takes about two minutes. DO NOT UNPLUG the board " +
                    "while it runs: an interrupted write leaves it " +
                    "unbootable, recoverable only by flashing again over USB.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Flash") { _, _ -> startFlash(img) }
            .show()
    }

    private fun startFlash(img: File) {
        if (flashBusy) return
        flashBusy = true
        beginRun("starting")

        // The radio bridge may be holding this very board open as a radio --
        // it is a real RNode, so it legitimately claims it. Stand it off for
        // the duration, or the flasher reaches for a port that is already
        // claimed and the ROM never answers. Restored in the finally below
        // whatever happens, including a failed or refused flash.
        UsbSerialBridgeService.suspendFor("flashing a tracker board")
        worker.execute {
            var rc = 1
            try {
                // Give the bridge's releaseInterface/close a moment. It is
                // asynchronous: the flasher's first open otherwise loses the
                // race and reports "Failed to claim interface".
                Thread.sleep(400)
                if (!Python.isStarted()) {
                    append("error: Python is not running; start the bridge first")
                } else {
                    val py: PyObject = Python.getInstance()
                        .getModule("tracker_flash")
                    rc = py.callAttr("flash", PortFactory(), img.absolutePath,
                        "0x10000", LogSink(), ProgressSink()).toInt()
                }
            } catch (e: Exception) {
                append("error: ${e.javaClass.simpleName}: ${e.message}")
            } finally {
                UsbSerialBridgeService.resumeAfterSuspend()
                flashBusy = false
                val ok = rc == 0
                main.post {
                    val verdict = if (ok)
                        "done — verify with the board's own settings before trusting it"
                    else "FAILED — see the log"
                    // The outcome, so a trace says how a run ended and not
                    // merely what it was doing when the log was last read.
                    Log.i(TAG, "result rc=$rc: $verdict")
                    endRun(verdict, if (ok) 100 else null, keepBar = true)
                }
            }
        }
    }

    // -- provisioning (mesh key + node name) ------------------------------

    private fun generatePassphrase() {
        if (busy) return
        worker.execute {
            try {
                if (!Python.isStarted()) {
                    append("error: Python is not running; start the bridge first")
                } else {
                    val phrase = Python.getInstance()
                        .getModule("tracker_provision")
                        .callAttr("generate_passphrase").toString()
                    main.post {
                        newKeyInput.setText(phrase)
                        provisionNewButton.isEnabled = !busy && boards().isNotEmpty()
                    }
                    append("generated a new six-word passphrase — copy it to the other phones")
                }
            } catch (e: Exception) {
                append("error: ${e.javaClass.simpleName}: ${e.message}")
            }
        }
    }

    private fun refreshMeshKey() {
        // Show what key the tracker will join. Only the one-way fingerprint is
        // fetched; the passphrase stays inside Python (provision_current).
        worker.execute {
            try {
                if (!Python.isStarted()) return@execute
                val fp = Python.getInstance()
                    .getModule("tracker_provision")
                    .callAttr("current_key_fingerprint").toString()
                main.post {
                    hasMeshKey = fp.isNotEmpty()
                    meshKeyLine.text = if (fp.isEmpty())
                        "No mesh key yet \u2014 set one in Network settings first"
                    else "Mesh key  $fp  \u2014 every phone shows this; the tracker will join it"
                    provisionButton.isEnabled = !busy && boards().isNotEmpty() && hasMeshKey
                }
            } catch (e: Exception) {
                append("error: ${e.javaClass.simpleName}: ${e.message}")
            }
        }
    }

    private fun confirmAndProvision() {
        val dev = boards().firstOrNull() ?: return
        val names = namesSummary()
        MaterialAlertDialogBuilder(act)
            .setTitle("Join this phone's mesh?")
            .setMessage(
                "Writes this phone's mesh key" +
                    (if (names.isEmpty()) "" else " and $names") +
                    " to ${Ui.usbName(dev.productName, dev.deviceName)}.\n\n" +
                    "The board reboots and re-derives its key (~30 s), then " +
                    "joins the same mesh the phones are already on.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Provision") { _, _ -> runProvision(Mode.CURRENT) }
            .show()
    }

    private fun confirmAndProvisionNew() {
        val dev = boards().firstOrNull() ?: return
        val key = newKeyInput.text.toString().trim()
        if (key.isEmpty()) {
            append("error: press Generate new key first")
            return
        }
        val names = namesSummary()
        MaterialAlertDialogBuilder(act)
            .setTitle("Start a new mesh?")
            .setMessage(
                "Writes a NEW passphrase" +
                    (if (names.isEmpty()) "" else " and $names") +
                    " to ${Ui.usbName(dev.productName, dev.deviceName)}.\n\n" +
                    "Every phone must be re-keyed to match, or the tracker " +
                    "will be alone on its own mesh. The board reboots and " +
                    "re-derives its key (~30 s).")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Provision new key") { _, _ -> runProvision(Mode.NEW_KEY) }
            .show()
    }

    private enum class Mode { CURRENT, NEW_KEY, RENAME }

    private fun runProvision(mode: Mode) {
        if (flashBusy) return
        val nodeName = nodeNameInput.text.toString().trim()
        val callsign = callsignInput.text.toString().trim()
        val newKey = newKeyInput.text.toString().trim()
        flashBusy = true
        beginRun(if (mode == Mode.RENAME) "renaming" else "provisioning")

        // Same claim-release dance as flashing: the radio bridge may hold this
        // board open as a radio, and the provisioner needs the USB port.
        UsbSerialBridgeService.suspendFor("provisioning a tracker board")
        worker.execute {
            var rc = 1
            try {
                Thread.sleep(400)
                if (!Python.isStarted()) {
                    append("error: Python is not running; start the bridge first")
                } else {
                    val py: PyObject = Python.getInstance()
                        .getModule("tracker_provision")
                    // None, not "", for a name left blank: blank means "leave
                    // the tracker's own".
                    val nameArg = nodeName.ifEmpty { null }
                    val callsignArg = callsign.ifEmpty { null }
                    rc = when (mode) {
                        Mode.CURRENT -> py.callAttr("provision_current",
                            PortFactory(), nameArg, LogSink(), callsignArg).toInt()
                        Mode.NEW_KEY -> py.callAttr("provision", PortFactory(),
                            newKey, nameArg, LogSink(), callsignArg).toInt()
                        Mode.RENAME -> py.callAttr("rename", PortFactory(),
                            nameArg, callsignArg, LogSink()).toInt()
                    }
                }
            } catch (e: Exception) {
                append("error: ${e.javaClass.simpleName}: ${e.message}")
            } finally {
                UsbSerialBridgeService.resumeAfterSuspend()
                flashBusy = false
                val ok = rc == 0
                main.post {
                    val verdict = if (ok && mode == Mode.RENAME)
                        "renamed — the tracker is rebooting under its new name"
                    else if (ok)
                        "provisioned — the log shows the key fingerprint matched"
                    else "FAILED — see the log"
                    Log.i(TAG, "result rc=$rc: $verdict")
                    endRun(verdict, null, keepBar = false)
                }
            }
        }
    }
}

private const val READ_TIMEOUT_MS = 120
private const val WRITE_TIMEOUT_MS = 3000
