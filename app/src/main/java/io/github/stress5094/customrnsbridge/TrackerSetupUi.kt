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
import android.widget.CheckBox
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
 * Tracker tab: set a tracker board's name and mesh key over USB.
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
class TrackerSetupUi(private val act: MainActivity) {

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
         * One flash at a time across ALL TrackerSetupUi instances, not just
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
            var ui: java.lang.ref.WeakReference<TrackerSetupUi>? = null

            fun redraw() { ui?.get()?.renderRun() }
        }

        /** Espressif USB Serial/JTAG: the S3 in firmware AND in the ROM. */
        const val ESP_VENDOR_ID = 0x303A
        const val ESP_PRODUCT_ID = 0x1001

        private const val PERMISSION_ACTION =
            "io.github.stress5094.customrnsbridge.USB_FLASH_PERMISSION"
        private const val PERMISSION_WAIT_S = 60L

        /** Enabled in Advanced settings; the tab does not exist until it is. */
        fun enabled(c: Context): Boolean =
            RadioLink.advancedEnabled(c)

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
    private lateinit var statusLine: TextView
    private lateinit var logView: TextView
    private lateinit var bar: LinearProgressIndicator
    private lateinit var provisionButton: com.google.android.material.button.MaterialButton
    private lateinit var generateButton: com.google.android.material.button.MaterialButton
    private lateinit var provisionNewButton: com.google.android.material.button.MaterialButton
    private lateinit var meshKeyLine: TextView
    private lateinit var newKeyInput: EditText
    private lateinit var nodeNameInput: EditText
    private lateinit var callsignInput: EditText
    private lateinit var suggestButton: com.google.android.material.button.MaterialButton
    private lateinit var renameButton: com.google.android.material.button.MaterialButton
    private lateinit var roleTrackerButton: com.google.android.material.button.MaterialButton
    private lateinit var roleRadioButton: com.google.android.material.button.MaterialButton
    // A first suggestion is filled in once, so a tracker that is provisioned
    // without anyone touching the name still gets a distinct one; and the
    // callsign follows the name until the operator types a callsign of their
    // own.
    private var suggestedOnce = false
    private var autoCallsign = ""

    private val busy: Boolean get() = flashBusy
    private var usbWatcher: BroadcastReceiver? = null

    /** Stop watching USB; called when the activity goes away. */
    fun destroy() {
        usbWatcher?.let { try { act.unregisterReceiver(it) } catch (_: Exception) {} }
        usbWatcher = null
    }
    private var hasMeshKey = false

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
            text = "Tracker setup"
            Ui.heading(this)
        })
        box.addView(TextView(act).apply {
            text = "Set a tracker's name and mesh key over a USB cable. " +
                "To flash firmware, use the desktop tool: a phone is not a " +
                "good place to rewrite a board."
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
            setPadding(0, dp(4), 0, dp(12))
        })

        deviceLine = TextView(act).apply {
            Ui.style(this, Ui.Type.BODY_MEDIUM)
        }
        box.addView(deviceLine)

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

        // -- Role -----------------------------------------------------------
        // One firmware image, two jobs. The board's boot mode picks the job:
        // a tracker boots standalone (relay, beacons and GPS run), a phone's
        // radio boots host-controlled (they stay off). See tracker_provision.
        box.addView(TextView(act).apply {
            text = "Use this board as"
            Ui.heading(this)
            setPadding(0, dp(12), 0, dp(4))
        })
        box.addView(TextView(act).apply {
            text = "A tracker runs on its own and sends its position. A phone " +
                "radio is driven by a phone and does nothing by itself. The " +
                "board restarts to switch."
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
            setPadding(0, dp(0), 0, dp(6))
        })
        roleTrackerButton = Ui.tonal(act, "Make it a tracker").apply {
            setOnClickListener { confirmAndSetRole(ROLE_TRACKER) }
            isEnabled = false
        }
        box.addView(roleTrackerButton)
        roleRadioButton = Ui.tonal(act, "Make it a phone radio").apply {
            setOnClickListener { confirmAndSetRole(ROLE_RADIO) }
            isEnabled = false
        }
        box.addView(roleRadioButton)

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
        // The board line used to update only when the tab was opened, so a
        // board that went to sleep (or was unplugged) kept showing as attached.
        if (usbWatcher == null) {
            usbWatcher = object : BroadcastReceiver() {
                override fun onReceive(c: Context?, i: Intent?) {
                    if (::deviceLine.isInitialized) main.post { refresh() }
                }
            }
            val f = IntentFilter().apply {
                addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
                addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
            }
            ContextCompat.registerReceiver(act, usbWatcher, f, ContextCompat.RECEIVER_NOT_EXPORTED)
        }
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

    private fun refresh() {
        val devs = boards()
        deviceLine.text = when {
            devs.isEmpty() -> "No board attached."
            else -> "Board: ${Ui.usbName(devs[0].productName, devs[0].deviceName)}" +
                "  (%04x:%04x)".format(devs[0].vendorId, devs[0].productId)
        }
        provisionButton.isEnabled = !busy && devs.isNotEmpty() && hasMeshKey
        provisionNewButton.isEnabled =
            !busy && devs.isNotEmpty() && newKeyInput.text.isNotBlank()
        suggestButton.isEnabled = !busy
        renameButton.isEnabled = !busy && devs.isNotEmpty() &&
            (nodeNameInput.text.isNotBlank() || callsignInput.text.isNotBlank())
        roleTrackerButton.isEnabled = !busy && devs.isNotEmpty()
        roleRadioButton.isEnabled = !busy && devs.isNotEmpty()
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

    private fun confirmAndSetRole(role: String) {
        val dev = boards().firstOrNull() ?: return
        val name = Ui.usbName(dev.productName, dev.deviceName)
        if (role != ROLE_TRACKER) {
            MaterialAlertDialogBuilder(act)
                .setTitle("Make this board a phone radio?")
                .setMessage(
                    "$name will boot as a plain radio for a phone: no relay, " +
                        "no beacons, no GPS.\n\n" +
                        "Bluetooth is turned back on, so you can pair it." +
                        "\n\nThe board restarts (about 30 s).")
                .setNegativeButton("Cancel", null)
                .setPositiveButton("Make radio") { _, _ -> runRole(role, true, false, false) }
                .show()
            return
        }
        // Everything a new tracker needs is ticked by default: it boots as a
        // tracker, then gets this phone's key and a name so it can join the
        // mesh without a second trip through this tab. Each part can be left
        // out, e.g. to keep the key a board already has.
        val names = namesSummary()
        val box = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(8), dp(24), 0)
        }
        box.addView(TextView(act).apply {
            text = "$name will boot on its own, send its position, relay for " +
                "the team and turn Bluetooth off. If it is the radio this " +
                "phone is using, the phone loses its radio until you switch " +
                "it back.\n\nApply:"
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
        })
        val cbRadio = CheckBox(act).apply {
            text = "This phone's radio settings"
            isChecked = true
        }
        val cbKey = CheckBox(act).apply {
            text = if (hasMeshKey) "This phone's network key"
                else "This phone's network key (this phone has none yet)"
            isChecked = hasMeshKey
            isEnabled = hasMeshKey
        }
        val cbNames = CheckBox(act).apply {
            text = if (names.isEmpty()) "Node name and callsign (both boxes are empty)"
                else "Node name and callsign: $names"
            isChecked = names.isNotEmpty()
            isEnabled = names.isNotEmpty()
        }
        box.addView(cbRadio); box.addView(cbKey); box.addView(cbNames)
        box.addView(TextView(act).apply {
            text = "The board restarts (about 30 s). With the key or a name " +
                "ticked it restarts a second time to apply them."
            Ui.style(this, Ui.Type.BODY_SMALL, Ui.onSurfaceVariant(act))
            setPadding(0, dp(8), 0, 0)
        })
        MaterialAlertDialogBuilder(act)
            .setTitle("Make this board a tracker?")
            .setView(box)
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Make tracker") { _, _ ->
                runRole(role, cbRadio.isChecked, cbKey.isChecked, cbNames.isChecked)
            }
            .show()
    }

    /** The More tab's "Put the radio to sleep": same flow, with its own result box. */
    fun sleepFromMore() {
        if (boards().isEmpty()) {
            MaterialAlertDialogBuilder(act)
                .setTitle("No radio on the USB cable")
                .setMessage("Plug the radio into this phone's USB port first. A radio " +
                    "connected by Bluetooth cannot be put to sleep from here.")
                .setPositiveButton("OK", null)
                .show()
            return
        }
        confirmAndSleep(showResult = true)
    }

    private fun confirmAndSleep(showResult: Boolean = false) {
        val dev = boards().firstOrNull() ?: return
        MaterialAlertDialogBuilder(act)
            .setTitle("Put this radio to sleep?")
            .setMessage(
                "${Ui.usbName(dev.productName, dev.deviceName)} will switch its " +
                    "radio, amplifier and GPS off and drop to its lowest power " +
                    "state, and disappear from USB. If it is this phone's radio, " +
                    "the phone loses it.\n\n" +
                    "To wake it: unplug its USB cable and plug it in again (it " +
                    "notices within a minute and starts up normally), or press " +
                    "the radio's own button (PRG). If the cable is already in " +
                    "when you tap Sleep, it stays asleep until the cable has " +
                    "been out and back.\n\n" +
                    "A plain wall charger or power bank also wakes it, within " +
                    "a minute or two, once it has been asleep for a minute or " +
                    "more with nothing plugged in.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Sleep") { _, _ -> runSleep(2, showResult) }
            .show()
    }

    private fun runSleep(mode: Int, showResult: Boolean = false) {
        if (flashBusy) return
        flashBusy = true
        beginRun("putting the radio to sleep")
        UsbSerialBridgeService.suspendFor("putting a board to sleep")
        worker.execute {
            var rc = 1
            try {
                Thread.sleep(400)
                if (!Python.isStarted()) {
                    append("error: Python is not running; start the bridge first")
                } else {
                    rc = Python.getInstance().getModule("tracker_provision")
                        .callAttr("sleep_board", PortFactory(), mode, LogSink()).toInt()
                }
            } catch (e: Exception) {
                append("error: ${e.javaClass.simpleName}: ${e.message}")
            } finally {
                UsbSerialBridgeService.resumeAfterSuspend()
                flashBusy = false
                val ok = rc == 0
                main.post {
                    val verdict = if (ok) "done — the radio is asleep"
                        else "FAILED — see the log; the radio was not put to sleep"
                    Log.i(TAG, "sleep mode=$mode rc=$rc: $verdict")
                    endRun(verdict, null, keepBar = false)
                    if (showResult) {
                        MaterialAlertDialogBuilder(act)
                            .setTitle(if (ok) "Radio asleep" else "Could not put the radio to sleep")
                            .setMessage(Run.lines.lastOrNull() ?: verdict)
                            .setPositiveButton("OK", null)
                            .show()
                    }
                }
            }
        }
    }

    private fun runRole(role: String, sendRadio: Boolean, withKey: Boolean, withNames: Boolean) {
        if (flashBusy) return
        // Read the boxes now: the worker thread must not touch views.
        val nodeName = nodeNameInput.text.toString().trim().ifEmpty { null }
        val callsign = callsignInput.text.toString().trim().ifEmpty { null }
        flashBusy = true
        beginRun("switching role")
        UsbSerialBridgeService.suspendFor("changing a board's role")
        worker.execute {
            var rc = 1
            var rc2 = 0
            val second = role == ROLE_TRACKER && (withKey || withNames)
            try {
                Thread.sleep(400)
                if (!Python.isStarted()) {
                    append("error: Python is not running; start the bridge first")
                } else {
                    val py = Python.getInstance().getModule("tracker_provision")
                    rc = if (role == ROLE_TRACKER)
                        py.callAttr("make_tracker", PortFactory(), sendRadio, LogSink()).toInt()
                    else py.callAttr("set_role", PortFactory(), role, LogSink()).toInt()
                    if (rc == 0 && second) {
                        waitForBoardRestart()
                        append(if (withKey) "applying this phone's key" +
                            (if (withNames) " and the names" else "")
                            else "applying the names")
                        val nameArg = if (withNames) nodeName else null
                        val callsignArg = if (withNames) callsign else null
                        rc2 = if (withKey)
                            py.callAttr("provision_current", PortFactory(), nameArg,
                                LogSink(), callsignArg).toInt()
                        else
                            py.callAttr("rename", PortFactory(), nameArg,
                                callsignArg, LogSink()).toInt()
                    }
                }
            } catch (e: Exception) {
                append("error: ${e.javaClass.simpleName}: ${e.message}")
                if (rc == 0) rc2 = 1
            } finally {
                UsbSerialBridgeService.resumeAfterSuspend()
                flashBusy = false
                main.post {
                    val verdict = when {
                        rc != 0 -> "FAILED — see the log; the board was not changed"
                        rc2 != 0 -> "the board is a tracker, but the key or name " +
                            "step FAILED — see the log, then use Provision below"
                        second -> "done — a tracker with this phone's settings, restarting"
                        else -> "done — the board is restarting"
                    }
                    Log.i(TAG, "role $role rc=$rc rc2=$rc2: $verdict")
                    endRun(verdict, null, keepBar = false)
                }
            }
        }
    }

    /**
     * Waits for a board to restart: first for it to leave USB, then for it to
     * come back, then a few seconds for its firmware to start answering. Worker
     * thread only. If it never seems to leave (a fast reboot between two polls)
     * the wait for it to return is satisfied at once, and the delay still holds.
     */
    private fun waitForBoardRestart() {
        append("waiting for the board to restart")
        val t0 = System.currentTimeMillis()
        while (boards().isNotEmpty() && System.currentTimeMillis() - t0 < 12_000) Thread.sleep(200)
        while (boards().isEmpty() && System.currentTimeMillis() - t0 < 90_000) Thread.sleep(300)
        Thread.sleep(8_000)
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

private const val ROLE_TRACKER = "tracker"
private const val ROLE_RADIO = "radio"
private const val READ_TIMEOUT_MS = 120
private const val WRITE_TIMEOUT_MS = 3000
