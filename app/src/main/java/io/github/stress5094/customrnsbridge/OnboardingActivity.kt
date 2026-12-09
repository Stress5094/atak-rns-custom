package io.github.stress5094.customrnsbridge

import android.Manifest
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.text.method.PasswordTransformationMethod
import android.view.Gravity
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.google.android.material.button.MaterialButton
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.google.android.material.progressindicator.LinearProgressIndicator
import com.hoho.android.usbserial.driver.UsbSerialDriver
import com.hoho.android.usbserial.driver.UsbSerialProber
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import org.json.JSONObject
import java.util.concurrent.Executors

/**
 * The first-run guide: permissions, the radio, getting settings from the team,
 * a PIN, ATAK, and where the settings live afterwards.
 *
 * It is deliberately separate from MainActivity. MainActivity starts Python
 * and the bridge services in onCreate; the guide must be able to run before
 * any of that, and a small activity can be opened again from Advanced without
 * rebuilding the main screen.
 *
 * The permission rows distinguish "not asked", "denied" and "blocked", which
 * Android does not expose directly. `shouldShowRequestPermissionRationale`
 * is false both before the first ask and after a permanent refusal; the
 * remembered `asked` flag is what tells them apart. Without it a "Blocked" row
 * offers a button that silently does nothing.
 *
 * RADIO PAIRING IS DELIBERATELY TWO BUTTONS. The old page mixed USB, the
 * radio picker and Bluetooth setup in one column of text, which is a lot to
 * read while holding a radio. USB and Bluetooth now lead to their own short
 * steps. The Bluetooth path also names the code box: Android asks for the
 * six digits on the radio's screen, not the phone's own PIN.
 */
class OnboardingActivity : AppCompatActivity() {
    companion object {
        const val EXTRA_MANUAL = "manual"

        /** True while the guide is on screen. UsbAttachActivity checks this
         *  before it launches MainActivity: plugging the radio in during
         *  setup used to put the main screen on top of the guide. */
        @Volatile
        var active = false

        private const val STEP_WELCOME = 0
        private const val STEP_PERMISSIONS = 1
        private const val STEP_RADIO = 2
        private const val STEP_SERVER = 3
        private const val STEP_PIN = 4
        private const val STEP_ATAK = 5
        private const val STEP_SETTINGS = 6
        private const val STEPS = 7

        private const val ACTION_USB_PERMISSION =
            "io.github.stress5094.customrnsbridge.ONBOARDING_USB_PERMISSION"
        private const val ATAK_CIV = "com.atakmap.app.civ"
        private const val ATAK = "com.atakmap.app"
        private const val ATAK_PORT = 7103

        private const val WRAP = LinearLayout.LayoutParams.WRAP_CONTENT
    }

    private enum class RadioMode { NONE, USB, BLUETOOTH, FM }

    private var step = STEP_WELCOME
    private var manual = false
    private var pendingGroup: String? = null
    private var pairAfterGrant: String? = null
    private var awaitingUsbName: String? = null
    // The radio step may have to start the bridge for the one-tap
    // "pair over the cable" path: it asks Python to put the radio into pairing
    // mode and read its PIN over the USB cable. If we start it, or if the
    // chosen transport changes, finish hands off through RestartActivity so
    // the new link is born in a fresh process.
    private var startedBridge = false
    private var radioChanged = false
    private var radioMode = RadioMode.NONE
    private var openOnMain: String? = null

    // The radio choice is a DRAFT until Finish (review finding 9): tapping a
    // button used to save straight away, so "USB" then "Bluetooth" left the
    // phone on USB, tapping Bluetooth turned Meshtastic into RNode, and Back
    // or Skip undid none of it. What was stored when the guide opened, so
    // leaving it can put that back exactly (absent included), and the mode it
    // implied, so Finish can tell whether the operator changed anything.
    private var origTransport: String? = null
    private var origFirmware: String? = null
    private var initialMode = RadioMode.NONE
    // Cable pairing must write USB for real (the bridge reads it), so leaving
    // after it has to undo that write.
    private var linkTouched = false
    private var finished = false

    // Shared by the PIN step, the server step, and the node-ID line: one
    // settings_link call answers has_pin and phone_id without starting the
    // mesh. Loaded once, in the background.
    private var localInfo: JSONObject? = null
    private var localInfoLoading = false
    private var localInfoTried = false
    private var pinSetLocally = false
    private var pinMessage: String? = null
    private var pinBusy = false
    private var pinField: EditText? = null
    private var pinConfirmField: EditText? = null
    private var pinStatusView: TextView? = null
    private var pinButton: MaterialButton? = null

    private var serverMessage: String? = null
    private var serverBusy = false
    private var serverStatusView: TextView? = null

    private var nodeId: String? = null
    private var nodeIdLoading = false
    private var nodeIdTried = false
    // Read from the bridge, not assumed: the guide used to switch the
    // radio-screen node ID back ON for anyone who had turned it off (review
    // finding 19). Only sent if the operator flips the switch here.
    private var screenWanted = true
    private var screenTouched = false
    // The "name this phone" box on the radio step. Saved as it is typed, so
    // rotating the phone or leaving the guide keeps it; handed to the running
    // bridge when the person moves on.
    private var nameField: EditText? = null
    private var namePreview: TextView? = null

    private val io = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    private lateinit var titleView: TextView
    private lateinit var progressText: TextView
    private lateinit var progress: LinearProgressIndicator
    private lateinit var scroller: ScrollView
    private lateinit var body: LinearLayout
    private lateinit var backButton: MaterialButton
    private lateinit var nextButton: MaterialButton
    private lateinit var skipButton: MaterialButton

    private val usbManager by lazy {
        getSystemService(Context.USB_SERVICE) as UsbManager
    }

    // A launcher registered after onCreate throws, so it is a property. A
    // server's code is the only thing this guide scans; settings from another
    // phone are handled on the Status tab's own Scan QR, after setup.
    private val qrScan = registerForActivityResult(ScanContract()) { r ->
        val text = r.contents ?: return@registerForActivityResult
        if (text.startsWith(SettingsShareUi.SERVER_CODE_PREFIX)) {
            addServer(text)
        } else {
            serverMessage = "That code is not a settings server. To take settings " +
                "from another phone, use Status → Scan QR after this guide."
            if (step == STEP_SERVER) render(preserveScroll = true)
        }
    }

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        val group = pendingGroup
        pendingGroup = null
        if (group != null) {
            val item = Onboarding.plan(Build.VERSION.SDK_INT).firstOrNull { it.id == group }
            if (item != null) {
                Onboarding.noteRequestResult(
                    this, group,
                    anyGranted = item.permissions.any { isGranted(it) } ||
                        results.values.any { it },
                    rationale = item.permissions.any {
                        ActivityCompat.shouldShowRequestPermissionRationale(this, it)
                    })
            }
        }
        if (group == Onboarding.GROUP_BLUETOOTH && pairAfterGrant != null) {
            val action = pairAfterGrant
            pairAfterGrant = null
            if (RadioLinkDialog.hasPermissions(this)) {
                if (action == "cable") startCablePairing() else startManualPairing()
            } else {
                toast("Bluetooth permission is still needed to pair a radio. " +
                    "USB still works.")
            }
        }
        if (::body.isInitialized) render(preserveScroll = true)
    }

    private val usbReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            when (intent.action) {
                ACTION_USB_PERMISSION -> {
                    val name = awaitingUsbName ?: "the radio"
                    awaitingUsbName = null
                    toast(
                        if (intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false))
                            "USB access granted for $name"
                        else
                            "USB access was not granted for $name"
                    )
                    if (::body.isInitialized && step == STEP_RADIO) render(preserveScroll = true)
                }
                UsbManager.ACTION_USB_DEVICE_ATTACHED,
                UsbManager.ACTION_USB_DEVICE_DETACHED -> {
                    if (::body.isInitialized && step == STEP_RADIO) render(preserveScroll = true)
                }
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        active = true
        manual = intent.getBooleanExtra(EXTRA_MANUAL, false)
        if (savedInstanceState == null) {
            origTransport = RadioLink.rawTransport(this)
            origFirmware = RadioLink.rawRadioFirmware(this)
            initialMode = storedMode()
            radioMode = initialMode
            Onboarding.markStarted(this)
        } else {
            restoreState(savedInstanceState)
        }
        setContentView(buildRoot())
        registerUsbReceiver()
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (step > STEP_WELCOME) {
                    step--
                    render()
                } else {
                    // Nothing before the welcome page: let the system close
                    // the guide, as Back on the launcher would. onDestroy
                    // undoes anything the guide had to write on the way.
                    isEnabled = false
                    onBackPressedDispatcher.onBackPressed()
                }
            }
        })
        render()
    }

    override fun onResume() {
        super.onResume()
        // Returning from Android's App info screen is the only way a blocked
        // permission becomes a granted one, so the rows must be re-read.
        if (::body.isInitialized) render(preserveScroll = true)
    }

    /** Rotation, dark mode and the like rebuild this activity; everything
     * render() reads comes back from here (review finding 10). Before, the
     * guide forgot it had started the bridge or changed the link, so Finish
     * either skipped the restart or started a second set of services. */
    override fun onSaveInstanceState(out: Bundle) {
        super.onSaveInstanceState(out)
        out.putInt("step", step)
        out.putString("radioMode", radioMode.name)
        out.putString("initialMode", initialMode.name)
        out.putBoolean("startedBridge", startedBridge)
        out.putBoolean("radioChanged", radioChanged)
        out.putBoolean("linkTouched", linkTouched)
        out.putString("origTransport", origTransport)
        out.putString("origFirmware", origFirmware)
        out.putString("openOnMain", openOnMain)
        out.putBoolean("screenWanted", screenWanted)
        out.putBoolean("screenTouched", screenTouched)
        out.putBoolean("pinSetLocally", pinSetLocally)
        out.putString("pendingGroup", pendingGroup)
        out.putString("pairAfterGrant", pairAfterGrant)
        out.putString("awaitingUsbName", awaitingUsbName)
    }

    private fun restoreState(b: Bundle) {
        step = b.getInt("step", STEP_WELCOME)
        radioMode = RadioMode.valueOf(b.getString("radioMode") ?: RadioMode.NONE.name)
        initialMode = RadioMode.valueOf(b.getString("initialMode") ?: RadioMode.NONE.name)
        startedBridge = b.getBoolean("startedBridge")
        radioChanged = b.getBoolean("radioChanged")
        linkTouched = b.getBoolean("linkTouched")
        origTransport = b.getString("origTransport")
        origFirmware = b.getString("origFirmware")
        openOnMain = b.getString("openOnMain")
        screenWanted = b.getBoolean("screenWanted", true)
        screenTouched = b.getBoolean("screenTouched")
        pinSetLocally = b.getBoolean("pinSetLocally")
        pendingGroup = b.getString("pendingGroup")
        pairAfterGrant = b.getString("pairAfterGrant")
        awaitingUsbName = b.getString("awaitingUsbName")
    }

    /** The guide's radio mode for what is stored now. */
    private fun storedMode(): RadioMode = when {
        !RadioLink.hasStoredChoice(this) -> RadioMode.NONE
        RadioLink.isFm(this) -> RadioMode.FM
        RadioLink.isBluetooth(this) -> RadioMode.BLUETOOTH
        else -> RadioMode.USB
    }

    /** Leaving without Finish: put the link back as it was, and stop a bridge
     *  the guide started only for cable pairing, so nothing is left running
     *  with no screen (review finding 20). */
    private fun undoLinkChanges() {
        if (linkTouched) {
            RadioLink.restoreStoredLink(this, origTransport, origFirmware)
            linkTouched = false
        }
        if (startedBridge) {
            RadioLink.stopBridgeServices(this)
            stopService(Intent(this, CotTakServerBridgeService::class.java))
            startedBridge = false
        }
    }

    override fun onDestroy() {
        if (isFinishing && !finished) undoLinkChanges()
        active = false
        io.shutdownNow()
        main.removeCallbacksAndMessages(null)
        try {
            unregisterReceiver(usbReceiver)
        } catch (e: Exception) {
            // Not registered, or already gone with the activity.
        }
        super.onDestroy()
    }

    // -- the frame -------------------------------------------------------------

    private fun buildRoot(): View {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(16), dp(20), dp(12))
        }

        titleView = TextView(this).apply { Ui.style(this, Ui.Type.TITLE_LARGE) }
        root.addView(titleView)

        progressText = TextView(this).apply {
            textSize = 12f
            setTextColor(Ui.onSurfaceVariant(this@OnboardingActivity))
            setPadding(0, dp(4), 0, dp(4))
        }
        root.addView(progressText)

        progress = LinearProgressIndicator(this).apply {
            max = STEPS
            progress = 1
            isIndeterminate = false
        }
        root.addView(progress)

        scroller = ScrollView(this).apply {
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f)
        }
        body = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(10), 0, dp(10))
        }
        scroller.addView(body)
        root.addView(scroller)

        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        backButton = Ui.outlined(this, "Back").apply {
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
                .apply { marginEnd = dp(8) }
            setOnClickListener {
                if (step > STEP_WELCOME) {
                    step--
                    render()
                }
            }
        }
        nextButton = Ui.filled(this, "Start").apply {
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
            setOnClickListener { advance() }
        }
        row.addView(backButton)
        row.addView(nextButton)
        root.addView(row)

        skipButton = Ui.textButton(this, "Skip for now").apply {
            setOnClickListener { skipSetup() }
        }
        root.addView(skipButton)
        return root
    }

    /**
     * Rebuild the current step. A checkbox or a permission result rebuilds
     * the same page, so it keeps the scroll position; changing step starts at
     * the top. Without this a tick on the permissions page jumped back to the
     * first row every time.
     */
    private fun render(preserveScroll: Boolean = false) {
        val scrollY = if (preserveScroll && ::scroller.isInitialized) scroller.scrollY else 0
        progress.progress = step + 1
        progressText.text = "Step ${step + 1} of $STEPS"
        titleView.text = when (step) {
            STEP_WELCOME -> "Set up ATAK Radio Bridge"
            STEP_PERMISSIONS -> "Allow the phone to use the radio"
            STEP_RADIO -> "Connect your radio"
            STEP_SERVER -> "Get settings from your team"
            STEP_PIN -> "Set a PIN for settings changes"
            STEP_ATAK -> "Point ATAK at this app"
            else -> "Radio settings and sharing"
        }
        backButton.visibility = if (step > STEP_WELCOME) View.VISIBLE else View.GONE
        skipButton.visibility = if (step == STEP_SETTINGS) View.GONE else View.VISIBLE
        nextButton.text = when (step) {
            STEP_WELCOME -> "Start"
            STEP_SETTINGS -> "Finish"
            else -> "Continue"
        }
        body.removeAllViews()
        pinStatusView = null
        serverStatusView = null
        pinButton = null
        when (step) {
            STEP_WELCOME -> renderWelcome()
            STEP_PERMISSIONS -> renderPermissions()
            STEP_RADIO -> renderRadio()
            STEP_SERVER -> renderServer()
            STEP_PIN -> renderPin()
            STEP_ATAK -> renderAtak()
            else -> renderSettingsHelp()
        }
        if (preserveScroll) scroller.post { scroller.scrollTo(0, scrollY) }
    }

    private fun advance() {
        when (step) {
            STEP_SETTINGS -> finishSetup()
            STEP_RADIO -> {
                // The draft, not the stored link: a fresh install that picked
                // USB stored nothing (USB is the default) and was always told
                // "No radio chosen yet" (review finding 18).
                if (radioMode == RadioMode.NONE ||
                    (radioMode == RadioMode.BLUETOOTH && RadioLink.bleAddress(this) == null)) {
                    MaterialAlertDialogBuilder(this)
                        .setTitle("No radio chosen yet")
                        .setMessage("The bridge cannot reach ATAK without one. You can " +
                            "choose it later in Advanced → Radio link.")
                        .setPositiveButton("Continue anyway") { _, _ ->
                            step = STEP_SERVER
                            render()
                        }
                        .setNegativeButton("Choose now") { _, _ -> render(preserveScroll = true) }
                        .show()
                    return
                }
                if (screenTouched) applyScreenSetting()
                applyNodeName()
                step = STEP_SERVER
                render()
            }
            STEP_PIN -> {
                if (pinBusy) return
                val hasPin = pinSetLocally || localInfo?.optBoolean("has_pin") == true
                val newPin = pinField?.text?.toString().orEmpty()
                val again = pinConfirmField?.text?.toString().orEmpty()
                // Never try to set a PIN without knowing whether one exists:
                // on a phone that has one, the attempt counts toward the
                // lockout (review finding 21).
                if (localInfo != null && !hasPin &&
                    (newPin.isNotEmpty() || again.isNotEmpty())) {
                    savePin(advanceAfter = true)
                    return
                }
                step = STEP_ATAK
                render()
            }
            else -> {
                if (step == STEP_ATAK && screenTouched) applyScreenSetting()
                step++
                render()
            }
        }
    }

    /** Finish: the draft radio choice becomes the stored one. Only a choice
     *  the operator actually changed is written; one left as it was restores
     *  exactly what was stored before (a cable-pairing USB write included). */
    private fun commitRadioChoice() {
        // Bluetooth with no paired radio is not a link: committing it would
        // move a working USB phone onto nothing.
        val blePaired = RadioLink.bleAddress(this) != null
        val changed = radioMode != initialMode && radioMode != RadioMode.NONE &&
            (radioMode != RadioMode.BLUETOOTH || blePaired)
        val (transport, firmware) = when {
            changed && radioMode == RadioMode.USB ->
                RadioLink.TRANSPORT_USB to RadioLink.RADIO_RNODE
            changed && radioMode == RadioMode.BLUETOOTH ->
                RadioLink.TRANSPORT_BLE to RadioLink.RADIO_RNODE
            else -> origTransport to origFirmware
        }
        RadioLink.restoreStoredLink(this, transport, firmware)
        linkTouched = false
        if (transport != origTransport || firmware != origFirmware) radioChanged = true
    }

    /** Skip: done with the guide, but nothing it drafted is kept. */
    private fun skipSetup() {
        finished = true
        Onboarding.markDone(this)
        val hadBridge = startedBridge
        val hadLink = linkTouched
        RadioLink.restoreStoredLink(this, origTransport, origFirmware)
        linkTouched = false
        if (hadBridge || hadLink) {
            // The process was set up for the guide's USB path; start clean on
            // the link that is stored again.
            restartBridge()
            return
        }
        if (!manual) startActivity(mainIntent())
        finish()
    }

    private fun finishSetup() {
        finished = true
        commitRadioChoice()
        Onboarding.markDone(this)
        if (startedBridge || radioChanged) {
            restartBridge()
            return
        }
        if (!manual) {
            startActivity(mainIntent())
        } else if (openOnMain != null) {
            // Advanced → Setup guide runs on top of the main screen. No new
            // Intent will be created, so leave the request where its onResume
            // will find it.
            MainActivity.pendingOpen = openOnMain
        }
        finish()
    }

    private fun mainIntent(): Intent = Intent(this, MainActivity::class.java).apply {
        openOnMain?.let { putExtra(MainActivity.EXTRA_OPEN, it) }
    }

    /**
     * Hand off through the restart trampoline, not just start MainActivity.
     * Python was initialised with whatever transport the guide started (USB,
     * so the pairing commands could reach the radio), and the radio-link
     * choice may have saved Bluetooth since. A process that is started fresh
     * with the saved choice is the only state the normal app trusts after a
     * transport change; MainActivity's own restart button does the same.
     */
    private fun restartBridge() {
        RadioLink.stopBridgeServices(this)
        stopService(Intent(this, CotTakServerBridgeService::class.java))
        LogRecorder.stop()
        startActivity(
            Intent(this, RestartActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                .putExtra(RestartActivity.EXTRA_PID, android.os.Process.myPid())
                .putExtra(RestartActivity.EXTRA_OPEN, openOnMain)
        )
        finish()
    }

    // -- step 1: welcome -------------------------------------------------------

    private fun renderWelcome() {
        body.addView(paragraph(
            "This guide connects the radio, sets a PIN for settings changes, " +
                "and points ATAK at the app. It takes about two minutes."
        ))
        body.addView(section("You need"))
        body.addView(bullet("This phone and an RNode radio."))
        body.addView(bullet("A USB data cable, or the radio's Bluetooth."))
        body.addView(bullet("ATAK-CIV installed."))
        body.addView(paragraph(
            "Everything can be changed later. The same guide is under " +
                "Advanced → Setup guide."
        ))
    }

    // -- step 2: permissions ---------------------------------------------------

    private fun renderPermissions() {
        body.addView(paragraph(
            "Allow each row. Android asks one at a time; each row says what it " +
                "is for and nothing is used for anything else."
        ))
        body.addView(paragraph(
            "Audio is for the FM backup link and the audio bench. Location makes " +
                "the Coverage map work, and it is ready to use once allowed."
        ))

        val plan = Onboarding.plan(Build.VERSION.SDK_INT)
        plan.forEach { body.addView(permissionRow(it)) }

        body.addView(full(Ui.outlined(this, "Re-check permissions").apply {
            setOnClickListener { render(preserveScroll = true) }
        }))

        body.addView(paragraph(
            "A USB cable does not need Nearby devices; Bluetooth does."
        ))
        if (!isGranted(Manifest.permission.RECORD_AUDIO)) {
            body.addView(warning(
                "Without audio the FM backup link can transmit but will never " +
                    "hear the handheld."
            ))
        }
        if (Build.VERSION.SDK_INT >= 31 &&
            !isGranted(Manifest.permission.ACCESS_FINE_LOCATION)
        ) {
            body.addView(warning("Without location the Coverage map cannot plot a range."))
        }
    }

    private fun permissionRow(item: Onboarding.Item): View {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(10), 0, dp(10))
        }

        val top = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        top.addView(TextView(this).apply {
            text = item.title
            Ui.style(this, Ui.Type.TITLE_SMALL)
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
        })
        top.addView(TextView(this).apply {
            text = item.neededFor
            textSize = 11f
            setTextColor(Ui.onSurfaceVariant(this@OnboardingActivity))
        })
        box.addView(top)

        box.addView(TextView(this).apply {
            text = item.why
            textSize = 12f
            setTextColor(Ui.onSurfaceVariant(this@OnboardingActivity))
            setPadding(0, dp(2), 0, dp(6))
        })

        val granted = item.permissions.all { isGranted(it) }
        val some = item.permissions.any { isGranted(it) }
        val asked = Onboarding.wasAsked(this, item.id)
        val canAsk = item.permissions.any {
            ActivityCompat.shouldShowRequestPermissionRationale(this, it)
        }
        // Blocked only on real evidence of a permanent refusal, and never for
        // a partial grant such as approximate location (review finding 22).
        val blocked = asked && !granted && !some && !canAsk &&
            Onboarding.isBlocked(this, item.id)

        val stateRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val (label, colour) = when {
            granted -> "Allowed" to Ui.res(this, R.color.status_good)
            blocked -> "Blocked in Android settings" to Ui.res(this, R.color.status_bad)
            some && item.permissions.contains(Manifest.permission.ACCESS_COARSE_LOCATION) &&
                isGranted(Manifest.permission.ACCESS_COARSE_LOCATION) ->
                "Approximate location only" to Ui.res(this, R.color.status_warn)
            some -> "Partly allowed" to Ui.res(this, R.color.status_warn)
            asked -> "Not allowed" to Ui.res(this, R.color.status_warn)
            else -> "Not asked yet" to Ui.res(this, R.color.status_idle)
        }
        stateRow.addView(TextView(this).apply {
            text = label
            textSize = 12f
            setTextColor(colour)
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
        })
        if (!granted) {
            stateRow.addView(Ui.outlined(this, if (blocked) "Open settings" else "Allow").apply {
                textSize = 12f
                setOnClickListener {
                    if (blocked) Onboarding.openAppSettings(this@OnboardingActivity)
                    else requestGroup(item)
                }
            })
        }
        box.addView(stateRow)
        return box
    }

    private fun requestGroup(item: Onboarding.Item) {
        pendingGroup = item.id
        Onboarding.markAsked(this, item.id)
        permissionLauncher.launch(item.permissions.toTypedArray())
    }

    // -- step 3: radio ---------------------------------------------------------

    private fun renderRadio() {
        paragraph("Choose one way to connect. You can change it later in " +
            "Status → Radio link.").also { body.addView(it) }

        radioChoice(
            "USB cable",
            "Plug the radio in. Android asks once and then reconnects by itself.",
            RadioMode.USB
        )
        radioChoice(
            "Bluetooth",
            "Pair once, then unplug. The radio needs its own battery.",
            RadioMode.BLUETOOTH
        )

        when (radioMode) {
            RadioMode.USB -> renderUsbRadio()
            RadioMode.BLUETOOTH -> renderBluetoothRadio()
            RadioMode.FM -> body.addView(paragraph(
                "This phone is set to FM only. Use Status → Radio link to " +
                    "return to an RNode."
            ))
            RadioMode.NONE -> body.addView(paragraph(
                "Tap USB cable or Bluetooth above to start."
            ))
        }

        body.addView(section("Name this phone"))
        body.addView(paragraph(
            "Teammates see this name with the node ID after it. It starts as " +
                "the phone's own name, and you can change it here or later " +
                "on the Status tab."
        ))
        val field = EditText(this).apply {
            setText(NodeName.effective(this@OnboardingActivity))
            setSelection(text.length)
            hint = NodeName.deviceDefault()
            setSingleLine()
            filters = arrayOf(android.text.InputFilter.LengthFilter(NodeName.MAX_CHARS))
            contentDescription = "Phone name"
            addTextChangedListener(object : android.text.TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun afterTextChanged(s: android.text.Editable?) {
                    NodeName.save(this@OnboardingActivity, s?.toString().orEmpty())
                    updateNamePreview()
                }
            })
        }
        nameField = field
        body.addView(field)
        namePreview = paragraph("").also { body.addView(it) }
        updateNamePreview()

        body.addView(section("Telling nodes apart"))
        body.addView(paragraph(
            "The radio's screen can show this phone's node ID. With several " +
                "nodes on the table, that is what tells them apart."
        ))
        body.addView(com.google.android.material.materialswitch.MaterialSwitch(this).apply {
            text = "Show this phone's node ID on the radio's screen"
            isChecked = screenWanted
            setOnCheckedChangeListener { _, on ->
                screenWanted = on
                screenTouched = true
                applyScreenSetting()
            }
        })
        nodeId?.let {
            body.addView(paragraph("This phone's node ID: $it"))
        } ?: run {
            if (!nodeIdLoading) loadNodeId()
        }
    }

    private fun radioChoice(title: String, detail: String, mode: RadioMode) {
        val selected = radioMode == mode
        val button = if (selected) Ui.filled(this, "✓ $title") else Ui.outlined(this, title)
        body.addView(full(button.apply {
            setOnClickListener {
                if (radioMode == mode) return@setOnClickListener
                // A draft only; Finish writes it (commitRadioChoice).
                radioMode = mode
                render(preserveScroll = true)
            }
        }))
        body.addView(TextView(this).apply {
            text = detail
            textSize = 12f
            setTextColor(Ui.onSurfaceVariant(this@OnboardingActivity))
            setPadding(dp(4), dp(2), 0, dp(12))
        })
    }

    private fun renderUsbRadio() {
        body.addView(section("USB steps"))
        body.addView(bullet("1. Plug the RNode into this phone with a USB data cable."))
        body.addView(bullet("2. When Android asks, tap Allow. Tick “Always open ATAK " +
            "Radio Bridge” so it reconnects without asking again."))
        body.addView(bullet("3. Check that the radio below says Ready."))

        if (awaitingUsbName != null) {
            body.addView(paragraph("Waiting for Android's permission dialog for " +
                "$awaitingUsbName…"))
        }
        val drivers = usbDrivers()
        if (drivers.isEmpty()) {
            body.addView(paragraph(
                "No USB radio found yet. Plug it in, then tap Check again. A " +
                    "charge-only cable will not work."
            ))
        } else {
            drivers.forEach { driver -> body.addView(usbRow(driver)) }
        }
        body.addView(full(Ui.outlined(this, "Check again").apply {
            setOnClickListener { render(preserveScroll = true) }
        }))
    }

    private fun usbRow(driver: UsbSerialDriver): View {
        val device = driver.device
        val name = Ui.usbName(device.productName, "the radio")
        val has = usbManager.hasPermission(device)
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(6), 0, dp(6))
        }
        box.addView(TextView(this).apply {
            text = name
            Ui.style(this, Ui.Type.BODY_MEDIUM)
        })
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        row.addView(TextView(this).apply {
            text = if (has) "Ready" else "Waiting for USB access"
            textSize = 12f
            setTextColor(
                if (has) Ui.res(this@OnboardingActivity, R.color.status_good)
                else Ui.res(this@OnboardingActivity, R.color.status_warn)
            )
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
        })
        if (!has) {
            row.addView(Ui.outlined(this, "Allow").apply {
                textSize = 12f
                setOnClickListener { requestUsb(device) }
            })
        }
        box.addView(row)
        return box
    }

    private fun renderBluetoothRadio() {
        val address = RadioLink.bleAddress(this)
        val name = RadioLink.bleName(this)
        if (address != null) {
            val id = Ui.rnodeNodeId(name)
            body.addView(paragraph("Paired: ${name ?: address}" +
                if (id != null) "  ·  node ID $id" else ""))
        } else {
            body.addView(paragraph("Not paired yet. Use one of the two paths below."))
        }

        body.addView(section("Keep the cable in (recommended)"))
        body.addView(bullet("1. Keep the RNode on this phone's USB cable."))
        body.addView(bullet("2. Tap Pair over the cable. The app turns on the radio's " +
            "Bluetooth and puts it into pairing mode."))
        body.addView(bullet("3. Android may ask for a 6-digit code. The app fills it in; " +
            "if it cannot, the code is shown here to type."))
        body.addView(full(Ui.filled(this, "Pair over the cable").apply {
            setOnClickListener { startCablePairing() }
        }))

        body.addView(section("No cable"))
        body.addView(bullet("1. On the radio, turn Bluetooth on."))
        body.addView(bullet("2. Hold the radio's button for 5 seconds. Its screen shows " +
            "a 6-digit code."))
        body.addView(bullet("3. Tap Scan for radios and pick the one with that node ID."))
        body.addView(bullet("4. Android shows a code box. Type those 6 digits there — " +
            "that is the pairing code, not your phone's PIN."))
        body.addView(full(Ui.outlined(this, "Scan for radios").apply {
            setOnClickListener { startManualPairing() }
        }))

        if (address != null) {
            body.addView(paragraph(
                "To use a different radio, pair it with Scan for radios. Only one " +
                    "Bluetooth radio is used at a time."
            ))
        }
    }

    private fun startCablePairing() {
        if (!RadioLinkDialog.hasPermissions(this)) {
            val item = Onboarding.plan(Build.VERSION.SDK_INT)
                .first { it.id == Onboarding.GROUP_BLUETOOTH }
            pairAfterGrant = "cable"
            requestGroup(item)
            return
        }
        if (usbDrivers().none { usbManager.hasPermission(it.device) }) {
            toast("Plug the radio in and allow USB access first; the cable path " +
                "needs the radio on this phone's cable.")
            return
        }
        // BluetoothSetup talks to the radio over the cable. The bridge may not
        // be running yet in a first-run guide, so start it only when the
        // cabled radio is already permitted.
        if (RadioLink.transport(this) != RadioLink.TRANSPORT_USB) {
            RadioLink.setTransport(this, RadioLink.TRANSPORT_USB)
            linkTouched = true
        }
        if (!startedBridge && !UsbSerialBridgeService.running) {
            startedBridge = true
            PythonRnsService.startBridge(applicationContext)
        }
        BluetoothSetup(this) { address, name -> onBluetoothPaired(address, name) }.start()
    }

    private fun startManualPairing() {
        if (!RadioLinkDialog.hasPermissions(this)) {
            val item = Onboarding.plan(Build.VERSION.SDK_INT)
                .first { it.id == Onboarding.GROUP_BLUETOOTH }
            pairAfterGrant = "manual"
            requestGroup(item)
            return
        }
        BluetoothSetup(this) { address, name -> onBluetoothPaired(address, name) }.pairNew()
    }

    private fun onBluetoothPaired(address: String, name: String) {
        // The paired radio is remembered (it is only used when the link is
        // Bluetooth); switching the link to it waits for Finish.
        RadioLink.setBleDevice(this, address, name)
        radioMode = RadioMode.BLUETOOTH
        // Paired during the guide, so Finish must write Bluetooth even if the
        // guide opened on Bluetooth already (a different radio, say).
        if (initialMode == RadioMode.BLUETOOTH) initialMode = RadioMode.NONE
        toast("Paired with $name")
        render(preserveScroll = true)
    }

    private fun usbDrivers(): List<UsbSerialDriver> =
        UsbSerialProber.getDefaultProber().findAllDrivers(usbManager)

    private fun requestUsb(device: UsbDevice) {
        awaitingUsbName = Ui.usbName(device.productName, "the radio")
        val intent = Intent(ACTION_USB_PERMISSION).setPackage(packageName)
        val pending = PendingIntent.getBroadcast(
            this, 0, intent,
            PendingIntent.FLAG_MUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        usbManager.requestPermission(device, pending)
        render(preserveScroll = true)
    }

    // -- step 4: settings from a server ---------------------------------------

    private fun renderServer() {
        loadLocalInfo()
        body.addView(paragraph(
            "Optional. If your team runs a settings server, add it now. Its " +
                "admin can push LoRa and network settings to phones it allows; " +
                "this phone still asks your PIN before changing anything."
        ))
        body.addView(paragraph(
            "The server admin needs this phone's ID to allow it."
        ))
        val id = localInfo?.optString("phone_id").orEmpty()
        if (id.isNotEmpty()) {
            body.addView(paragraph("This phone's ID: " + SettingsShareUi.fingerprint(id)))
        } else if (localInfoLoading) {
            body.addView(paragraph("Reading this phone's ID…"))
        }

        serverStatusView = TextView(this).apply {
            text = serverMessage ?: if (serverBusy) "Adding the server…" else ""
            textSize = 12f
            setTextColor(
                if (serverMessage?.startsWith("Added") == true)
                    Ui.res(this@OnboardingActivity, R.color.status_good)
                else Ui.res(this@OnboardingActivity, R.color.status_bad)
            )
            setPadding(0, dp(6), 0, dp(6))
            visibility = if (text.isEmpty()) View.GONE else View.VISIBLE
        }
        body.addView(serverStatusView)

        body.addView(full(Ui.filled(this, "Scan the server's code").apply {
            isEnabled = !serverBusy
            setOnClickListener {
                qrScan.launch(ScanOptions()
                    .setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                    .setPrompt("Scan the settings server's code")
                    .setBeepEnabled(false)
                    .setOrientationLocked(false))
            }
        }))
        body.addView(full(Ui.outlined(this, "Type the address instead").apply {
            isEnabled = !serverBusy
            setOnClickListener { askServerAddress() }
        }))
        body.addView(paragraph(
            "No server? That is fine. Another phone can share its settings by " +
                "QR code later from Status → Scan QR."
        ))
    }

    private fun askServerAddress() {
        val field = EditText(this).apply {
            hint = "settings.example.org, or 192.168.1.20:47812"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setSingleLine()
        }
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(12), dp(24), 0)
            addView(field)
        }
        MaterialAlertDialogBuilder(this)
            .setTitle("Add a settings server")
            .setView(box)
            .setPositiveButton("Add") { _, _ -> addServer(field.text.toString()) }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun addServer(text: String) {
        val trimmed = text.trim()
        if (trimmed.isEmpty()) return
        serverBusy = true
        serverMessage = null
        render(preserveScroll = true)
        io.execute {
            ensurePython()
            val raw = PythonRnsService.callModule("settings_link", "server_add", trimmed)
            val obj = parseJson(raw)
            main.post {
                serverBusy = false
                serverMessage = if (obj == null || obj.has("error")) {
                    "Could not add the server: " +
                        (obj?.optString("error")?.ifEmpty { null } ?: "no answer")
                } else {
                    val s = obj.optJSONObject("server")
                    "Added " + (s?.optString("name")?.ifEmpty { null }
                        ?: s?.optString("addr") ?: "the server") +
                        ". It connects in the background; its settings arrive on " +
                        "the Share tab."
                }
                if (step == STEP_SERVER) render(preserveScroll = true)
            }
        }
    }

    // -- step 5: PIN -----------------------------------------------------------

    private fun renderPin() {
        loadLocalInfo()
        if (!pinSetLocally && localInfo == null && localInfoTried && !localInfoLoading) {
            // Unknown is not "no PIN". Offering the new-PIN form here let an
            // operator with a PIN burn lockout attempts (review finding 21).
            body.addView(warning(
                "Could not check whether this phone already has a PIN."))
            body.addView(full(Ui.outlined(this, "Try again").apply {
                setOnClickListener {
                    localInfoTried = false
                    loadLocalInfo()
                    render(preserveScroll = true)
                }
            }))
            body.addView(paragraph(
                "Or continue and set it later in Share → PIN and trusted hosts."))
            return
        }
        val hasPin = pinSetLocally || localInfo?.optBoolean("has_pin") == true
        if (hasPin) {
            body.addView(paragraph(
                "A PIN is already set on this phone. A settings host or server " +
                    "must ask for it before changing this phone's LoRa or network " +
                    "settings."
            ))
            body.addView(paragraph(
                "Change it later in Share → PIN and trusted hosts."
            ))
            return
        }

        body.addView(paragraph(
            "Choose a 4–12 digit PIN. When another phone or a settings server " +
                "offers new settings, you review the change and type this PIN to " +
                "accept it."
        ))
        body.addView(paragraph(
            "This is not the phone's lock screen. It only guards shared settings."
        ))
        val newField = pinEntry("New PIN (4–12 digits)")
        pinField = newField
        body.addView(newField)
        val againField = pinEntry("Type the PIN again")
        pinConfirmField = againField
        body.addView(againField)
        if (localInfoLoading) {
            body.addView(paragraph("Checking whether this phone already has a PIN…"))
        }

        pinStatusView = TextView(this).apply {
            text = pinMessage.orEmpty()
            textSize = 12f
            setTextColor(
                if (pinMessage?.startsWith("PIN set") == true)
                    Ui.res(this@OnboardingActivity, R.color.status_good)
                else Ui.res(this@OnboardingActivity, R.color.status_bad)
            )
            setPadding(0, dp(6), 0, dp(6))
            visibility = if (text.isEmpty()) View.GONE else View.VISIBLE
        }
        body.addView(pinStatusView)

        pinButton = Ui.filled(this, if (pinBusy) "Saving…" else "Set PIN").apply {
            isEnabled = !pinBusy
            setOnClickListener { savePin(advanceAfter = false) }
        }
        body.addView(full(pinButton!!))
    }

    private fun pinEntry(hintText: String): EditText = EditText(this).apply {
        hint = hintText
        inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD
        setSingleLine()
        // setSingleLine() resets the transformation; without this the digits
        // showed in clear on the OnePlus (2026-10-20).
        transformationMethod = PasswordTransformationMethod.getInstance()
    }

    private fun savePin(advanceAfter: Boolean) {
        val newPin = pinField?.text?.toString().orEmpty()
        val again = pinConfirmField?.text?.toString().orEmpty()
        if (!Regex("^\\d{4,12}$").matches(newPin)) {
            pinMessage = "The PIN must be 4 to 12 digits."
            pinStatusView?.apply {
                text = pinMessage
                setTextColor(Ui.res(this@OnboardingActivity, R.color.status_bad))
                visibility = View.VISIBLE
            }
            return
        }
        if (newPin != again) {
            pinMessage = "The two PINs do not match."
            pinStatusView?.apply {
                text = pinMessage
                setTextColor(Ui.res(this@OnboardingActivity, R.color.status_bad))
                visibility = View.VISIBLE
            }
            return
        }
        pinBusy = true
        pinMessage = null
        pinButton?.apply {
            isEnabled = false
            text = "Saving…"
        }
        pinStatusView?.text = ""
        io.execute {
            ensurePython()
            val raw = PythonRnsService.callModule("settings_link", "set_pin", newPin, "")
            val obj = parseJson(raw)
            main.post {
                pinBusy = false
                if (obj == null || obj.has("error")) {
                    pinMessage = "Could not set the PIN: " +
                        (obj?.optString("error")?.ifEmpty { null } ?: "no answer")
                    pinButton?.apply {
                        isEnabled = true
                        text = "Set PIN"
                    }
                    pinStatusView?.apply {
                        text = pinMessage
                        setTextColor(Ui.res(this@OnboardingActivity, R.color.status_bad))
                        visibility = View.VISIBLE
                    }
                } else {
                    pinSetLocally = true
                    pinMessage = "PIN set."
                    if (advanceAfter) {
                        step = STEP_ATAK
                        render()
                    } else {
                        render(preserveScroll = true)
                    }
                }
            }
        }
    }

    // -- step 6: ATAK ----------------------------------------------------------

    private fun renderAtak() {
        body.addView(paragraph(
            "The app is the TAK server; ATAK is the client. Add it once."
        ))
        body.addView(bullet("1. Open ATAK."))
        body.addView(bullet("2. Settings → Network Preferences → Add server (streaming)."))
        body.addView(bullet("3. Host 127.0.0.1, port $ATAK_PORT, protocol TCP, no TLS."))
        body.addView(bullet("4. Come back here and tap Continue."))

        atakIntent()?.let { intent ->
            body.addView(full(Ui.outlined(this, "Open ATAK").apply {
                setOnClickListener { startActivity(intent) }
            }))
        } ?: body.addView(warning(
            "ATAK-CIV is not installed. Install it first, then open this guide " +
                "again from Advanced → Setup guide."
        ))

        body.addView(paragraph(
            "If ATAK still says it cannot connect, check that this app's Status " +
                "tab shows Radio ok. Without a radio there is nothing for ATAK to " +
                "talk to."
        ))
    }

    private fun atakIntent(): Intent? =
        packageManager.getLaunchIntentForPackage(ATAK_CIV)
            ?: packageManager.getLaunchIntentForPackage(ATAK)

    // -- step 7: where the settings are ---------------------------------------

    private fun renderSettingsHelp() {
        body.addView(paragraph(
            "You are set up. These are the two places to change radio settings " +
                "later; both are on the Status tab."
        ))

        body.addView(section("Change LoRa and network settings"))
        body.addView(bullet("Status → Network settings: passphrase, LoRa preset, " +
            "frequency and transmit power. Every phone must match all of them."))
        body.addView(bullet("Status → Radio link: which radio, USB or Bluetooth, and " +
            "FM backup."))

        body.addView(section("Take settings from another phone"))
        body.addView(bullet("On the phone that has the right settings: Status → " +
            "Share settings, and show its QR code."))
        body.addView(bullet("On this phone: Status → Scan QR. It shows what will " +
            "change and asks for your PIN."))

        body.addView(section("Coverage map"))
        body.addView(paragraph(
            "Network → Coverage is ready: it uses the location you allowed, and " +
                "plots how far the radio reaches from here."
        ))

        body.addView(full(Ui.filled(this, "Open Network settings").apply {
            setOnClickListener {
                openOnMain = "network"
                finishSetup()
            }
        }))
        body.addView(full(Ui.outlined(this, "Scan settings from another phone").apply {
            setOnClickListener {
                openOnMain = "scan"
                finishSetup()
            }
        }))
    }

    // -- small pieces ----------------------------------------------------------

    private fun ensurePython() {
        // A Python interpreter is enough for the PIN, server and node-id
        // calls; the mesh and its bridge services are started later by
        // MainActivity unless cable pairing needed them first.
        PythonRnsService.startPython(applicationContext)
    }

    private fun loadLocalInfo() {
        if (localInfo != null || localInfoLoading || localInfoTried) return
        localInfoLoading = true
        localInfoTried = true
        io.execute {
            ensurePython()
            val raw = PythonRnsService.callModule("settings_link", "local_info")
            val obj = parseJson(raw)
            main.post {
                localInfoLoading = false
                if (obj != null && !obj.has("error")) localInfo = obj
                if (step == STEP_PIN && localInfo == null) {
                    render(preserveScroll = true)
                    return@post
                }
                // Do not redraw the PIN step over an answer the operator has
                // already started typing into it.
                val typingPin = pinField?.text?.isNullOrEmpty() == false ||
                    pinConfirmField?.text?.isNullOrEmpty() == false
                if (step == STEP_SERVER || (step == STEP_PIN && !typingPin)) {
                    render(preserveScroll = true)
                }
            }
        }
    }

    private fun loadNodeId() {
        if (nodeId != null || nodeIdLoading || nodeIdTried) return
        nodeIdLoading = true
        nodeIdTried = true
        io.execute {
            ensurePython()
            val id = PythonRnsService.call("get_node_id")
            val display = PythonRnsService.call("get_radio_display")
            main.post {
                nodeIdLoading = false
                var redraw = false
                if (!screenTouched && (display == "on" || display == "off")) {
                    redraw = screenWanted != (display == "on")
                    screenWanted = display == "on"
                }
                if (!id.isNullOrBlank()) {
                    nodeId = id
                    redraw = true
                }
                // Never rebuild the screen under a name that is being typed.
                if (redraw && step == STEP_RADIO && nameField?.hasFocus() != true) {
                    render(preserveScroll = true)
                } else if (redraw) {
                    updateNamePreview()
                }
            }
        }
    }

    /** "Teammates see: Alex Pixel · a1b2c3", through the same rule the app uses
     *  everywhere (node_names.py). The id appears once the bridge has one. */
    private fun updateNamePreview() {
        val typed = nameField?.text?.toString().orEmpty().ifBlank { NodeName.deviceDefault() }
        val id = nodeId.orEmpty()
        io.execute {
            ensurePython()
            val shown = NodeName.preview(typed, id)
            main.post {
                namePreview?.text = "Teammates see: " +
                    if (id.isEmpty()) "$shown \u00b7 (node ID)" else shown
            }
        }
    }

    private fun applyNodeName() {
        io.execute {
            ensurePython()
            NodeName.applyToBridge(this)
        }
    }

    private fun applyScreenSetting() {
        val want = screenWanted
        io.execute {
            ensurePython()
            PythonRnsService.call("set_radio_display", if (want) "on" else "off")
        }
    }

    private fun parseJson(raw: String?): JSONObject? = try {
        raw?.let { JSONObject(it) }
    } catch (e: Exception) {
        null
    }

    private fun registerUsbReceiver() {
        val filter = IntentFilter(ACTION_USB_PERMISSION).apply {
            addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
            addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
        }
        ContextCompat.registerReceiver(
            this, usbReceiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED
        )
    }

    private fun isGranted(permission: String) =
        ContextCompat.checkSelfPermission(this, permission) ==
            PackageManager.PERMISSION_GRANTED

    private fun paragraph(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 14f
        setTextColor(Ui.onSurfaceVariant(this@OnboardingActivity))
        setPadding(0, 0, 0, dp(10))
    }

    private fun warning(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 12f
        setTextColor(Ui.res(this@OnboardingActivity, R.color.status_warn))
        setPadding(0, dp(8), 0, dp(4))
    }

    private fun section(text: String): TextView = TextView(this).apply {
        this.text = text
        Ui.heading(this)
        setPadding(0, dp(18), 0, dp(4))
    }

    private fun bullet(text: String): TextView = TextView(this).apply {
        this.text = "•  $text"
        textSize = 13f
        setTextColor(Ui.onSurfaceVariant(this@OnboardingActivity))
        setPadding(dp(4), 0, 0, dp(4))
    }

    private fun full(button: MaterialButton): MaterialButton = button.apply {
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, WRAP)
    }

    private fun toast(text: String) {
        Toast.makeText(this, text, Toast.LENGTH_LONG).show()
    }

    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()
}
