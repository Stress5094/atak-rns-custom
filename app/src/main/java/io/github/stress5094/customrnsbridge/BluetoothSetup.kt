package io.github.stress5094.customrnsbridge

import android.annotation.SuppressLint
import android.app.Activity
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings
import android.content.IntentFilter
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.core.content.ContextCompat
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.LifecycleOwner
import java.util.concurrent.Executors

/**
 * "Switch to Bluetooth": the whole cable-to-Bluetooth move for an RNode in one
 * tap, while the radio is still on the USB cable.
 *
 *  1. Over the cable: switch the radio's Bluetooth on, then put it into
 *     pairing mode. The radio reports its pairing code back over the cable
 *     (rns_bridge._PinSniffingSerial), so the app has the code before Android
 *     asks for it.
 *  2. Scan for RNodes and take the STRONGEST one. The radio being set up is on
 *     a cable to this phone, so it is the closest; the name is shown so the
 *     operator can see which one was picked.
 *  3. Pair, typing the code into Android's prompt where the phone allows it
 *     (setPin); where it does not, the code is on screen in large type.
 *  4. Hand the address back. The caller saves it and restarts the bridge.
 *
 * Replaces about a dozen taps across Turn on / Pairing mode / Scan / Pair /
 * Save. Those manual controls stay in Radio link for the cases this cannot
 * cover (no cable, two radios side by side).
 */
class BluetoothSetup(
    private val activity: Activity,
    private val onDone: (address: String, name: String) -> Unit,
) {
    private val handler = Handler(Looper.getMainLooper())
    private val executor = Executors.newSingleThreadExecutor()
    private val adapter = (activity.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)?.adapter
    private lateinit var status: TextView
    private var dialog: AlertDialog? = null
    private var cancelled = false
    private var scanning = false
    // address -> (device, best RSSI, advertised name). The name is kept from
    // the advertisement: an unpaired device's own .name is often null.
    private val seen = LinkedHashMap<String, Triple<BluetoothDevice, Int, String>>()
    private var bondReceiver: BroadcastReceiver? = null
    private var pinReceiver: BroadcastReceiver? = null
    private var choiceDialog: AlertDialog? = null

    private var title = "Switch to Bluetooth"
    // true when there is no cable: the radio must already be in pairing mode
    // and the operator reads the code off its screen.
    private var manualPairing = false

    init {
        // The screen this runs on can be destroyed mid-pairing (rotation,
        // Back). Cancel then: stop the scan, unregister the receivers and
        // never show a dialog on a dead window, which crashed the app
        // (review finding 10).
        (activity as? LifecycleOwner)?.lifecycle?.addObserver(
            LifecycleEventObserver { _, event ->
                if (event == Lifecycle.Event.ON_DESTROY) cancel()
            })
    }

    private fun alive(): Boolean = !activity.isFinishing && !activity.isDestroyed

    private fun MaterialAlertDialogBuilder.showIfAlive(): AlertDialog? =
        if (alive()) show() else null

    /**
     * True (and a dialog shown) when Bluetooth permission is missing. A scan
     * without BLUETOOTH_SCAN does not just fail: the Bluetooth service throws
     * a SecurityException into the app and the whole process dies, mid-way
     * through switching the radio (found on a bench phone 2026-12-10). The
     * permission is often denied with "don't ask again", in which case Android
     * will not show its own prompt, so the only way forward is the app's
     * settings page.
     */
    private fun permissionMissing(): Boolean {
        if (RadioLinkDialog.hasPermissions(activity)) return false
        if (alive()) {
            MaterialAlertDialogBuilder(activity)
                .setTitle("Bluetooth permission needed")
                .setMessage("This app needs the \"Nearby devices\" permission to find " +
                    "and pair the radio. Tap Open settings, then Permissions, then " +
                    "Nearby devices, and choose Allow. Then try again.")
                .setNegativeButton("Not now", null)
                .setPositiveButton("Open settings") { _, _ ->
                    activity.startActivity(
                        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                            Uri.fromParts("package", activity.packageName, null)))
                }
                .show()
        }
        return true
    }

    /**
     * [afterRestart]: this run was started automatically right after the app
     * restarted itself (the re-pair flow), rather than from a tap with the
     * app already warm. A cold process start can still be claiming the USB
     * port or waiting on a permission prompt when this begins, so the first
     * command needs longer than the ordinary "app already running" case
     * before giving up (review finding 2).
     */
    fun start(afterRestart: Boolean = false) {
        if (permissionMissing()) return
        manualPairing = false
        title = "Switch to Bluetooth"
        showProgress()
        val onCable = RnodeId.onUsbCable(activity)
        // This step is going to forget every phone the radio was ever paired
        // with (review finding 8) -- said up front, before anything
        // irreversible actually happens below, while Cancel is still live.
        say((if (onCable != null) "Radio on the USB cable: Node ID $onCable\n\n" else "") +
            "Turning on the radio's Bluetooth…\n\nThis also forgets any other " +
            "phone the radio was paired with.")
        executor.execute { radioSteps(if (afterRestart) RESTART_BRIDGE_WAIT_MS else BRIDGE_WAIT_MS) }
    }

    /**
     * Pair a radio with no cable. Scanning comes first; the operator then gets
     * one numbered instruction before Android's code box.
     *
     * This is the second of the setup guide's two Bluetooth paths. It does not
     * touch the bridge: with no cable there is nothing to ask the radio.
     */
    fun pairNew() {
        if (permissionMissing()) return
        manualPairing = true
        title = "Pair by Bluetooth"
        showProgress()
        say("Looking for RNode radios…\n\nTurn the radio on and make sure its " +
            "Bluetooth is on.")
        scan("")
    }

    /**
     * The manual path: the operator picked [device] from the list. If this
     * phone's radio is on the cable, it is put into pairing mode first, so the
     * code arrives over the cable and is filled in; with no cable, the
     * operator puts the radio into pairing mode by its own button and reads
     * the code off its screen. Either way: pair, then [onDone].
     */
    @SuppressLint("MissingPermission")
    fun pairPicked(device: BluetoothDevice, name: String, overCable: Boolean) {
        title = "Pair with $name"
        showProgress()
        if (!overCable) {
            bond(device, name, "")
            return
        }
        // Said up front, before anything irreversible happens -- see start()
        // (review finding 8).
        say("Waiting for the radio link…\n\nThis also forgets any other phone " +
            "the radio was paired with.")
        // Cleared in cleanup() -- see radioSteps() (review finding 6).
        UsbSerialBridgeService.pairingInProgress = true
        executor.execute {
            val pin = enterPairingModeOverCable(BRIDGE_WAIT_MS) ?: return@execute
            handler.post { if (!cancelled) bond(device, name, pin) }
        }
    }

    private fun showProgress() {
        status = TextView(activity).apply {
            textSize = 15f
            setPadding(dp(24), dp(12), dp(24), dp(4))
        }
        dialog = MaterialAlertDialogBuilder(activity)
            .setTitle(title)
            .setView(status)
            .setNegativeButton("Cancel") { _, _ -> cancel() }
            .setCancelable(false)
            .showIfAlive()
    }

    private fun say(text: String) = handler.post { if (::status.isInitialized) status.text = text }

    /**
     * Wait for the bridge's USB link before sending the first command.
     *
     * `enable_rnode_bluetooth` answers "No link to the radio right now" while
     * the link is still coming up, and returns nothing at all until Python is
     * started. Both are retryable for a few seconds; a real refusal (a
     * Meshtastic board, an unknown mode) is not. This is what makes the
     * first-run guide's pairing step work when it starts the bridge itself.
     */
    private fun enableRadioBluetooth(waitMs: Long): String {
        val deadline = System.currentTimeMillis() + waitMs
        var last = ""
        while (!cancelled && System.currentTimeMillis() < deadline) {
            last = PythonRnsService.call("enable_rnode_bluetooth", "on").orEmpty()
            if (last.startsWith("Bluetooth switched on")) return last
            val retryable = last.isEmpty() ||
                last.startsWith("No link to the radio right now") ||
                last.startsWith("Could not reach the radio")
            if (!retryable) return last
            Thread.sleep(400)
        }
        return last
    }

    /**
     * Over the cable: switch the radio's Bluetooth on, then put it into
     * pairing mode, returning the pairing PIN it reports (or "" if none
     * came back). On failure, shows the dialog via [fail] and returns null --
     * callers must check for that rather than proceeding.
     *
     * Always sends "on" before "pair": the pairing-mode command also tells
     * the radio to forget every phone it was paired with (so a stale pairing
     * on OUR side cannot block the new one), and that forget step is a no-op
     * on firmware whose Bluetooth is currently off -- it needs the radio
     * stack actually running first (review finding 3).
     *
     * Does NOT itself manage [UsbSerialBridgeService.pairingInProgress] --
     * the radio has to stay reachable and discoverable through the scan and
     * bond that follow this call returning, not just through this one call,
     * so the caller sets the flag before calling this and clears it only
     * once the whole run ends (review finding 6: clearing it here, right
     * after the PIN comes back but before scanning and bonding even start,
     * left exactly that window unprotected -- the one that matters most).
     */
    private fun enterPairingModeOverCable(waitMs: Long): String? {
        val on = enableRadioBluetooth(waitMs)
        if (cancelled) return null
        if (!on.startsWith("Bluetooth switched on")) {
            fail(on.ifEmpty { "The bridge is not running, so the radio cannot be reached." } +
                "\n\nThis needs the radio on the USB cable and showing as connected.")
            return null
        }
        // Give the radio a moment to bring its Bluetooth up before asking
        // it to pair; a pairing request on a radio still starting is
        // ignored.
        Thread.sleep(1500)
        if (cancelled) return null
        say("Putting the radio into pairing mode…")
        PythonRnsService.call("enable_rnode_bluetooth", "pair")
        return PythonRnsService.call("get_bt_pairing_pin").orEmpty()
    }

    /** Background thread: the two commands over the cable. */
    private fun radioSteps(waitMs: Long) {
        say("Waiting for the radio link…")
        // Set here, cleared in cleanup() -- covers the pairing-mode command
        // AND the scan/bond that follow, the whole window the radio must
        // stay reachable (review finding 6).
        UsbSerialBridgeService.pairingInProgress = true
        val pin = enterPairingModeOverCable(waitMs) ?: return
        if (cancelled) return
        handler.post { scan(pin) }
    }

    @SuppressLint("MissingPermission")
    private fun scan(pin: String) {
        val scanner = adapter?.bluetoothLeScanner
        if (adapter == null || !adapter.isEnabled || scanner == null) {
            fail("Bluetooth is off on this phone. Switch it on and try again.")
            return
        }
        say(if (manualPairing)
            "Looking for RNode radios…\n\nIf several are nearby, pick the one " +
                "whose screen shows the pairing code."
        else "Looking for the radio…")
        seen.clear()
        scanner.startScan(null,
            ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build(),
            scanCallback)
        scanning = true
        // Long enough for a few advertisements from every radio in range, so
        // the strongest is a fair pick; give up after 15 s with none.
        handler.postDelayed({ pick(pin, finalTry = false) }, SCAN_MS)
        handler.postDelayed({ pick(pin, finalTry = true) }, SCAN_GIVE_UP_MS)
    }

    private val scanCallback = object : ScanCallback() {
        @SuppressLint("MissingPermission")
        override fun onScanResult(callbackType: Int, result: ScanResult) {
            val name = result.scanRecord?.deviceName ?: result.device.name ?: return
            if (!name.startsWith(BleSerialBridgeService.RNODE_NAME_PREFIX)) return
            handler.post {
                val best = seen[result.device.address]?.second ?: Int.MIN_VALUE
                seen[result.device.address] = Triple(result.device, maxOf(best, result.rssi), name)
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun stopScan() {
        if (!scanning) return
        scanning = false
        try { adapter?.bluetoothLeScanner?.stopScan(scanCallback) } catch (e: Exception) { }
    }

    @SuppressLint("MissingPermission")
    private fun pick(pin: String, finalTry: Boolean) {
        if (cancelled || !scanning) return
        val candidates = seen.values.sortedByDescending { it.second }
        if (candidates.isEmpty()) {
            if (finalTry) {
                stopScan()
                fail(if (manualPairing)
                    "No RNode found. Check the radio is powered and its Bluetooth " +
                        "is on, then try again."
                else "No RNode found. Check the radio is powered and on the cable, " +
                    "then try again.")
            }
            return
        }
        stopScan()
        handler.removeCallbacksAndMessages(null)
        // With two radios on a bench, the strongest is not necessarily the one
        // on this phone's cable: measured 2026-12-03, when the cabled radio was
        // 7CD4 and the stronger advertisement was A591. Guessing paired the
        // wrong one and the PIN from the cable did not match. Ask instead.
        if (candidates.size > 1) {
            askWhich(candidates, pin)
            return
        }
        val device = candidates[0].first
        val name = candidates[0].third
        if (device.bondState == BluetoothDevice.BOND_BONDED) {
            finish(device, name)
            return
        }
        if (manualPairing) bondManual(device, name) else bond(device, name, pin)
    }

    /** Two or more RNodes are advertising: the cable only tells us the PIN for
     *  one of them, so the operator has to say which one is plugged in. */
    @SuppressLint("MissingPermission")
    private fun askWhich(candidates: List<Triple<BluetoothDevice, Int, String>>, pin: String) {
        dialog?.dismiss()
        // The id the cable's board will advertise, when the board says it (an
        // ESP32-S3 does). That radio goes first and is marked, so the answer
        // is not left to signal strength: a stronger radio on a nearby table
        // is a different board.
        val onCable = if (manualPairing) null else RnodeId.onUsbCable(activity)
        val ordered = candidates.sortedByDescending {
            onCable != null && Ui.rnodeNodeId(it.third) == onCable
        }
        val labels = ordered.map { (_, rssi, name) ->
            val id = Ui.rnodeNodeId(name)
            (if (id != null) "Node ID $id" else name) + "  ·  $rssi dBm" +
                (if (onCable != null && id == onCable) "  ·  ON THE USB CABLE" else "")
        }.toTypedArray()
        choiceDialog = MaterialAlertDialogBuilder(activity)
            .setTitle(if (manualPairing) "Which radio is showing the code?"
                      else if (onCable != null) "Which radio is on the cable? (Node ID $onCable)"
                      else "Which radio is on the cable?")
            .setItems(labels) { _, index ->
                choiceDialog = null
                val (device, _, name) = ordered[index]
                if (device.bondState == BluetoothDevice.BOND_BONDED) {
                    finish(device, name)
                } else if (manualPairing) {
                    bondManual(device, name)
                } else {
                    title = "Pair with $name"
                    showProgress()
                    bond(device, name, pin)
                }
            }
            .setNegativeButton("Cancel") { _, _ ->
                choiceDialog = null
                cancel()
            }
            .setCancelable(false)
            .showIfAlive()
    }

    /**
     * No cable: one short numbered step before Android takes over.
     *
     * The radio's own screen is the only place the code exists in this path,
     * so say exactly where it is typed. Android's dialog is not ours to draw;
     * this is the last screen we control before it appears.
     */
    private fun bondManual(device: BluetoothDevice, name: String) {
        dialog?.dismiss()
        val id = Ui.rnodeNodeId(name)
        MaterialAlertDialogBuilder(activity)
            .setTitle("Pair with " + (if (id != null) "Node ID $id" else name))
            .setMessage(
                "1. Hold the radio's button for 5 seconds. Its screen shows a " +
                    "6-digit code.\n\n" +
                "2. Tap Pair below.\n\n" +
                "3. Android shows a box asking for a code. Type those 6 digits " +
                    "there. It is the radio's code, not your phone's PIN.\n\n" +
                "The radio stays in pairing mode for about a minute."
            )
            .setPositiveButton("Pair") { _, _ ->
                title = "Pair with $name"
                showProgress()
                say("Pairing with $name…")
                bond(device, name, "")
            }
            .setNegativeButton("Cancel") { _, _ -> cancel() }
            .setCancelable(false)
            .showIfAlive()
    }

    @SuppressLint("MissingPermission")
    private fun bond(device: BluetoothDevice, name: String, pin: String) {
        say("Pairing with $name…")
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                val d = deviceExtra(intent) ?: return
                if (d.address != device.address) return
                when (intent.getIntExtra(BluetoothDevice.EXTRA_BOND_STATE, -1)) {
                    BluetoothDevice.BOND_BONDED -> finish(device, name)
                    BluetoothDevice.BOND_NONE -> fail("Pairing with $name did not complete. " +
                        "The radio must be in pairing mode: on the cable the app does " +
                        "that, otherwise hold the radio's button for 5 seconds. It " +
                        "stays in pairing mode for about a minute. Then try again.")
                }
            }
        }
        ContextCompat.registerReceiver(activity, receiver,
            IntentFilter(BluetoothDevice.ACTION_BOND_STATE_CHANGED),
            ContextCompat.RECEIVER_EXPORTED)
        bondReceiver = receiver
        autoEnterPin(device, name, pin)
        if (!device.createBond()) fail("Android refused to start pairing with $name.")
    }

    /**
     * Answers Android's PIN prompt for this one device, where the phone allows.
     *
     * MEASURED (OnePlus 8T + Heltec v3, 2026-11-10): the radio reports its code
     * over the cable only once pairing has STARTED -- 0.4 s after createBond(),
     * not when it entered pairing mode. So the code is fetched when Android's
     * request arrives, waiting up to a few seconds for the radio, and typed in
     * with setPin. Android's prompt is already showing by then; a successful
     * setPin completes the pairing and closes it. Where setPin is refused, the
     * code is shown in this dialog to type by hand.
     */
    private fun autoEnterPin(device: BluetoothDevice, name: String, known: String) {
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                if (intent.action != BluetoothDevice.ACTION_PAIRING_REQUEST) return
                if (deviceExtra(intent)?.address != device.address) return
                val variant = intent.getIntExtra(BluetoothDevice.EXTRA_PAIRING_VARIANT, -1)
                Thread { answer(device, name, known, variant) }.start()
            }
        }
        ContextCompat.registerReceiver(activity, receiver,
            IntentFilter(BluetoothDevice.ACTION_PAIRING_REQUEST).apply {
                priority = IntentFilter.SYSTEM_HIGH_PRIORITY - 1
            }, ContextCompat.RECEIVER_EXPORTED)
        pinReceiver = receiver
    }

    @SuppressLint("MissingPermission")
    private fun answer(device: BluetoothDevice, name: String, known: String, variant: Int) {
        var pin = known
        val deadline = System.currentTimeMillis() + PIN_WAIT_MS
        while (pin.isEmpty() && !cancelled && System.currentTimeMillis() < deadline) {
            pin = PythonRnsService.call("get_bt_pairing_pin").orEmpty()
            if (pin.isEmpty()) Thread.sleep(100)
        }
        if (cancelled) return
        if (pin.isEmpty()) {
            say("Pairing with $name…\n\nThe radio did not report its code. Read it off " +
                "the radio's screen and type it into Android's prompt.")
            return
        }
        val entered = try {
            (variant == BluetoothDevice.PAIRING_VARIANT_PIN || variant == 1) &&
                device.setPin(pin.toByteArray())
        } catch (e: Exception) {
            Log.w(TAG, "Could not enter the PIN automatically", e)
            false
        }
        Log.i(TAG, "Pairing request variant=$variant, PIN entered automatically: $entered")
        say(if (entered) "Pairing with $name… code $pin entered."
            else "Pairing with $name…\n\nType this code into Android's prompt:\n\n$pin")
    }

    private fun deviceExtra(intent: Intent): BluetoothDevice? =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU)
            intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE, BluetoothDevice::class.java)
        else @Suppress("DEPRECATION") intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE)

    private fun finish(device: BluetoothDevice, name: String) = handler.post {
        if (cancelled) return@post
        cleanup()
        dialog?.dismiss()
        Log.i(TAG, "Bluetooth setup paired with $name (${device.address})")
        onDone(device.address, name)
    }

    private fun fail(message: String) = handler.post {
        if (cancelled) return@post
        cleanup()
        dialog?.dismiss()
        MaterialAlertDialogBuilder(activity)
            .setTitle(title)
            .setMessage(message)
            .setPositiveButton("OK", null)
            .showIfAlive()
    }

    private fun cancel() {
        if (cancelled) return
        cancelled = true
        cleanup()
        try { dialog?.dismiss() } catch (e: Exception) { }
        dialog = null
    }

    private fun cleanup() {
        stopScan()
        handler.removeCallbacksAndMessages(null)
        choiceDialog?.dismiss()
        choiceDialog = null
        for (r in listOfNotNull(bondReceiver, pinReceiver)) {
            try { activity.unregisterReceiver(r) } catch (e: Exception) { }
        }
        bondReceiver = null
        pinReceiver = null
        executor.shutdown()
        // Whatever set this (radioSteps/pairPicked, over the cable) is done
        // now, success or not -- finish(), fail() and cancel() all funnel
        // through here, so this is the one place that reliably ends the
        // window (review finding 6). Harmless to clear when it was never set.
        UsbSerialBridgeService.pairingInProgress = false
    }

    private fun dp(v: Int) = (v * activity.resources.displayMetrics.density).toInt()

    companion object {
        private const val TAG = "BluetoothSetup"
        private const val SCAN_MS = 5_000L
        private const val SCAN_GIVE_UP_MS = 15_000L
        private const val PIN_WAIT_MS = 5_000L
        // The first-run guide starts the bridge just before this dialog, and
        // Python plus the USB port take a few seconds to come up. Retrying the
        // first command is cheaper and less error-prone than making every
        // caller know when the bridge is ready.
        private const val BRIDGE_WAIT_MS = 12_000L
        // The re-pair flow (MainActivity.startRepair) begins right after the
        // whole app process was killed and restarted: besides Python and the
        // USB port coming up, a USB permission prompt may still be pending
        // from before the restart. 12 s was measured against an already-warm
        // app and is too tight here (review finding 2); this is a deliberate
        // guess at "generous enough for a cold start", not a measurement.
        private const val RESTART_BRIDGE_WAIT_MS = 30_000L
    }
}
