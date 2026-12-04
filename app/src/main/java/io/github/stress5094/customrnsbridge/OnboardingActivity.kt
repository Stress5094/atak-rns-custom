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
import android.view.Gravity
import android.view.View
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
import com.google.android.material.checkbox.MaterialCheckBox
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.google.android.material.progressindicator.LinearProgressIndicator
import com.hoho.android.usbserial.driver.UsbSerialDriver
import com.hoho.android.usbserial.driver.UsbSerialProber

/**
 * The first-run guide: permissions, the radio link, and ATAK, in the order
 * they actually fail.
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
        private const val STEP_ATAK = 3
        private const val STEPS = 4

        private const val ACTION_USB_PERMISSION =
            "io.github.stress5094.customrnsbridge.ONBOARDING_USB_PERMISSION"
        private const val ATAK_CIV = "com.atakmap.app.civ"
        private const val ATAK = "com.atakmap.app"
        private const val ATAK_PORT = 7103

        private const val WRAP = LinearLayout.LayoutParams.WRAP_CONTENT
    }

    private var step = STEP_WELCOME
    private var manual = false
    private var wantsFm = false
    private var wantsCoverage = false
    private var pendingGroup: String? = null
    private var openRadioAfterGrant = false
    private var awaitingUsbName: String? = null
    // The radio step may have to start the bridge for the one-tap
    // "Switch to Bluetooth" path: it asks Python to put the radio into pairing
    // mode and read its PIN over the USB cable. If we start it, or if the
    // chosen transport changes, finish hands off through RestartActivity so
    // the new link is born in a fresh process.
    private var startedBridge = false
    private var radioChanged = false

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

    private val permissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) {
        val group = pendingGroup
        pendingGroup = null
        if (group == Onboarding.GROUP_BLUETOOTH && openRadioAfterGrant) {
            openRadioAfterGrant = false
            if (RadioLinkDialog.hasPermissions(this)) {
                openRadioPicker()
            } else {
                toast("Bluetooth permission is still needed to choose a radio. " +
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
        setContentView(buildRoot())
        registerUsbReceiver()
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (step > STEP_WELCOME) {
                    step--
                    render()
                } else {
                    // Nothing before the welcome page: let the system close
                    // the guide, as Back on the launcher would.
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

    override fun onDestroy() {
        active = false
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
            setOnClickListener { finishSetup() }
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
            else -> "Point ATAK at this app"
        }
        backButton.visibility = if (step > STEP_WELCOME) View.VISIBLE else View.GONE
        skipButton.visibility = if (step == STEP_ATAK) View.GONE else View.VISIBLE
        nextButton.text = when (step) {
            STEP_WELCOME -> "Start"
            STEP_ATAK -> "Finish"
            else -> "Continue"
        }
        body.removeAllViews()
        when (step) {
            STEP_WELCOME -> renderWelcome()
            STEP_PERMISSIONS -> renderPermissions()
            STEP_RADIO -> renderRadio()
            else -> renderAtak()
        }
        if (preserveScroll) scroller.post { scroller.scrollTo(0, scrollY) }
    }

    private fun advance() {
        when (step) {
            STEP_ATAK -> finishSetup()
            STEP_RADIO -> {
                if (!RadioLink.hasStoredChoice(this)) {
                    MaterialAlertDialogBuilder(this)
                        .setTitle("No radio chosen yet")
                        .setMessage("The bridge cannot reach ATAK without one. You can " +
                            "choose it later in Advanced → Radio link.")
                        .setPositiveButton("Continue anyway") { _, _ ->
                            step = STEP_ATAK
                            render()
                        }
                        .setNegativeButton("Choose now") { _, _ -> openRadioPicker() }
                        .show()
                    return
                }
                step++
                render()
            }
            else -> {
                step++
                render()
            }
        }
    }

    private fun finishSetup() {
        Onboarding.markDone(this)
        if (startedBridge || radioChanged) {
            restartBridge()
            return
        }
        if (!manual) {
            startActivity(Intent(this, MainActivity::class.java))
        }
        finish()
    }

    /**
     * Hand off through the restart trampoline, not just start MainActivity.
     * Python was initialised with whatever transport the guide started (USB,
     * so the pairing commands could reach the radio), and the radio-link
     * dialog may have saved Bluetooth since. A process that is started fresh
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
        )
        finish()
    }

    // -- step 1: welcome -------------------------------------------------------

    private fun renderWelcome() {
        body.addView(paragraph(
            "This guide sets up the two things that decide whether the bridge " +
                "works: Android permissions, and the radio link."
        ))
        body.addView(paragraph(
            "You need this phone, an RNode radio (USB cable or Bluetooth), and " +
                "ATAK-CIV installed. The guide takes about two minutes."
        ))
        body.addView(section("What it will do"))
        body.addView(bullet("Ask for the permissions the radio and the background service need."))
        body.addView(bullet("Find the radio and let Android grant this app access to it."))
        body.addView(bullet("Show the one ATAK setting that makes the map work."))
        body.addView(paragraph(
            "USB does not need a runtime permission. Android will still ask once " +
                "for the radio itself, and you can tick “Always open ATAK Radio " +
                "Bridge” so it reconnects without asking again."
        ))
    }

    // -- step 2: permissions ---------------------------------------------------

    private fun renderPermissions() {
        body.addView(paragraph(
            "Android asks for these one at a time. Each row says what it is for; " +
                "none of them is used for anything else."
        ))

        body.addView(MaterialCheckBox(this).apply {
            text = "I also use an FM handheld as a backup"
            isChecked = wantsFm
            setOnCheckedChangeListener { _, on ->
                if (on != wantsFm) {
                    wantsFm = on
                    render(preserveScroll = true)
                }
            }
        })
        body.addView(MaterialCheckBox(this).apply {
            text = "I want the Coverage map"
            isChecked = wantsCoverage
            setOnCheckedChangeListener { _, on ->
                if (on != wantsCoverage) {
                    wantsCoverage = on
                    render(preserveScroll = true)
                }
            }
        })

        val plan = Onboarding.plan(Build.VERSION.SDK_INT, wantsFm, wantsCoverage)
        plan.forEach { body.addView(permissionRow(it)) }

        body.addView(full(Ui.outlined(this, "Re-check permissions").apply {
            setOnClickListener { render(preserveScroll = true) }
        }))

        if (!RadioLinkDialog.hasPermissions(this)) {
            body.addView(warning(
                "Needed only if the radio is connected over Bluetooth. " +
                    "A USB cable does not use it."
            ))
        }
        if (wantsFm && !isGranted(Manifest.permission.RECORD_AUDIO)) {
            body.addView(warning(
                "Without the microphone permission the FM link can transmit but " +
                    "will never hear anything."
            ))
        }
        if (wantsCoverage && !isGranted(Manifest.permission.ACCESS_FINE_LOCATION)) {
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
        val blocked = asked && !granted && !canAsk

        val stateRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        val (label, colour) = when {
            granted -> "Allowed" to Ui.res(this, R.color.status_good)
            blocked -> "Blocked in Android settings" to Ui.res(this, R.color.status_bad)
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
        body.addView(paragraph(
            "Choose how this phone reaches the radio. USB is the simplest; " +
                "Bluetooth needs one pairing first. The full radio settings are " +
                "in the same picker when you need them."
        ))

        val chosen = RadioLink.hasStoredChoice(this)
        body.addView(TextView(this).apply {
            text = when {
                !chosen -> "No radio chosen yet."
                RadioLink.isFm(this@OnboardingActivity) -> "FM handheld only."
                RadioLink.isBluetooth(this@OnboardingActivity) ->
                    "Bluetooth: " + (RadioLink.bleName(this@OnboardingActivity)
                        ?: RadioLink.bleAddress(this@OnboardingActivity)
                        ?: "no device chosen")
                else -> "USB cable."
            }
            Ui.style(this, Ui.Type.TITLE_SMALL)
            setPadding(0, dp(4), 0, dp(8))
        })

        body.addView(full(Ui.filled(this, "Choose radio (USB or Bluetooth)…").apply {
            setOnClickListener { openRadioPicker() }
        }))
        body.addView(full(Ui.outlined(this, "Use the USB cable").apply {
            setOnClickListener {
                RadioLink.setTransport(this@OnboardingActivity, RadioLink.TRANSPORT_USB)
                render(preserveScroll = true)
            }
        }))

        body.addView(section("USB"))
        val drivers = usbDrivers()
        if (awaitingUsbName != null) {
            body.addView(paragraph("Waiting for Android's permission dialog for " +
                "$awaitingUsbName…"))
        }
        if (drivers.isEmpty()) {
            body.addView(paragraph(
                "No USB radio found. Plug the RNode in with a data cable, then " +
                    "tap Check again."
            ))
        } else {
            drivers.forEach { driver ->
                body.addView(usbRow(driver))
            }
        }
        body.addView(full(Ui.outlined(this, "Check again").apply {
            setOnClickListener { render(preserveScroll = true) }
        }))
        body.addView(paragraph(
            "In Android's USB dialog, tick “Always open ATAK Radio Bridge”. That " +
                "lets the radio reconnect without another prompt."
        ))

        body.addView(section("Bluetooth"))
        body.addView(paragraph(
            if (RadioLink.isBluetooth(this) && RadioLink.bleAddress(this) != null)
                "Bluetooth radio: " + (RadioLink.bleName(this) ?: RadioLink.bleAddress(this))
            else
                "No Bluetooth radio chosen. Choose one with the button above; the " +
                    "radio has to be paired once."
        ))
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
            text = if (has) "USB access granted" else "USB access needed"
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

    private fun openRadioPicker() {
        if (!RadioLinkDialog.hasPermissions(this)) {
            val item = Onboarding.plan(Build.VERSION.SDK_INT)
                .first { it.id == Onboarding.GROUP_BLUETOOTH }
            openRadioAfterGrant = true
            requestGroup(item)
            return
        }
        // The one-tap "Switch to Bluetooth" asks Python to turn the radio's
        // Bluetooth on and read its pairing code over the USB cable. That
        // needs the bridge running, and a first-run guide starts before
        // MainActivity would have started it. Start it only when the radio is
        // actually on the cable and already permitted, so the button is not
        // offered a dead end. BluetoothSetup waits for the link to come up.
        if (!startedBridge && !UsbSerialBridgeService.running &&
            RadioLink.transport(this) == RadioLink.TRANSPORT_USB &&
            usbDrivers().any { usbManager.hasPermission(it.device) }
        ) {
            startedBridge = true
            PythonRnsService.startBridge(applicationContext)
        }
        RadioLinkDialog(this) { changed ->
            if (changed) radioChanged = true
            if (step == STEP_RADIO) render(preserveScroll = true)
        }.show()
    }

    // -- step 4: ATAK ----------------------------------------------------------

    private fun renderAtak() {
        body.addView(paragraph(
            "The app is the TAK server; ATAK is the client. Add it once, and the " +
                "Status tab should show Radio ok and ATAK ok."
        ))
        body.addView(bullet("Open ATAK."))
        body.addView(bullet("Settings → Network Preferences → Add server (streaming)."))
        body.addView(bullet("Host 127.0.0.1, port $ATAK_PORT, protocol TCP, no TLS."))
        body.addView(bullet("Return here and tap Finish."))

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

    // -- small pieces ----------------------------------------------------------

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
