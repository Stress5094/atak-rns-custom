package io.github.stress5094.customrnsbridge

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.View
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.RadioButton
import android.widget.RadioGroup
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import java.util.concurrent.Executors

/**
 * Choosing how the phone reaches the radio, and — for Bluetooth — which
 * radio.
 *
 * Its own screen rather than a section of the radio dialog for one reason:
 * the radio dialog is built from settings read out of Python, so it is
 * unavailable exactly when the link is broken. This one must work when
 * nothing else does, so it asks Android for everything it shows and asks
 * Python only for the one action that genuinely needs the radio.
 *
 * ANDROID HIDES BLE DEVICES FROM ITS OWN BLUETOOTH SETTINGS SCREEN, which is
 * why there is a scan and a pairing flow in here at all rather than a line of
 * documentation pointing at the system settings. Sideband carries the same
 * screen for the same reason.
 */
class RadioLinkDialog(
    private val activity: Activity,
    private val onSaved: (restartNeeded: Boolean) -> Unit,
) {

    companion object {
        // Mirrors fm_callsign.normalize(): 3-12 of A-Z 0-9 /, at least one
        // letter and one digit. Python re-checks before anything is sent.
        private val CALLSIGN_RE = Regex("^(?=.*[0-9])(?=.*[A-Z])[A-Z0-9/]{3,12}$")

        private const val TAG = "RadioLinkDialog"
        private const val SCAN_MS = 10_000L

        /** Everything the picker needs; the bridge service itself needs only CONNECT. */
        fun requiredPermissions(): Array<String> =
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                arrayOf(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT)
            } else {
                // Before Android 12 a BLE scan was treated as a location
                // capability, and refusing this made scans return nothing at
                // all -- silently, with no error.
                arrayOf(Manifest.permission.ACCESS_FINE_LOCATION)
            }

        fun hasPermissions(context: Context): Boolean = requiredPermissions().all {
            ContextCompat.checkSelfPermission(context, it) == PackageManager.PERMISSION_GRANTED
        }

    }

    private val COLOR_IDLE by lazy { Ui.res(activity, R.color.status_idle) }
    private val COLOR_UP by lazy { Ui.res(activity, R.color.status_good) }
    private val COLOR_WARN by lazy { Ui.res(activity, R.color.status_warn) }

    private val adapter: BluetoothAdapter? =
        (activity.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager)?.adapter

    private val handler = Handler(Looper.getMainLooper())
    private val executor = Executors.newSingleThreadExecutor()

    private var transport = RadioLink.transport(activity)
    private var chosenAddress: String? = RadioLink.bleAddress(activity)
    private var chosenName: String? = RadioLink.bleName(activity)
    private var fmBackup = RadioLink.fmBackupEnabled(activity)
    private var btOffOnCable = RadioLink.btOffOnCable(activity)
    private lateinit var btOffSection: View
    private lateinit var fmBackupCheckbox: CheckBox

    // The LoRa board runs Meshtastic firmware rather than RNode. Offered over
    // USB and Bluetooth, not FM (see RadioLink.radioFirmware()). Initialised
    // from the STORED choice, not the effective one, so a value saved before a
    // trip through FM is still there when LoRa comes back.
    private var meshtastic = RadioLink.storedRadioFirmware(activity) == RadioLink.RADIO_MESHTASTIC
    private lateinit var connectionSection: View

    // The FM tone placement. Shown whenever FM could carry traffic at all (as
    // the transport itself, or as backup), hidden otherwise -- on a LoRa-only
    // node it is a setting with no effect, and this dialog already hides the
    // controls that do not apply.
    private var toneProfile = RadioLink.fmToneProfile(activity)
    private lateinit var toneProfileSection: View
    // The saved-plan picker and the measurement tool. Shown whenever FM is in
    // use; the raw tone/custom controls stay behind Advanced.
    private lateinit var profileSection: View

    // The FM cable has no PTT pin (K1 PRO class): VOX keys the radio. Lives in
    // the FM section, so it shows and hides with the tone picker.
    private var voxCable = RadioLink.fmVoxCable(activity)
    private lateinit var voxSection: View

    // Silent carrier time between key-up and the waveform. A per-radio trait:
    // the TYT pair needs none, the Baofeng Mini needs about a second.
    private var silentLeadInMs = RadioLink.fmSilentLeadInMs(activity)
    private var preRollGroup: RadioGroup? = null
    private val preRollButtons = linkedMapOf<Int, RadioButton>()

    // The custom FM settings (fm_custom JSON), edited in FmCustomDialog and
    // saved with the rest of this dialog. "" until first set up.
    private var customSpec = RadioLink.fmCustomSpec(activity)
    private lateinit var customLabel: TextView
    private lateinit var customEditButton: View

    // Saved per-radio plans. The USB interface has no serial, so this is a
    // named snapshot the operator picks, not an automatic detection.
    private var toneGroup: RadioGroup? = null
    private var toneNames: List<String> = emptyList()
    private var toneButtons: List<RadioButton> = emptyList()
    private var voxCheck: com.google.android.material.checkbox.MaterialCheckBox? = null
    private var profileSpinner: Spinner? = null
    private var profileAdapter: ArrayAdapter<String>? = null
    private var profileDeleteButton: Button? = null
    private val profileEntries = mutableListOf<String>()
    private var profileSpinnerReady = false
    // Which saved plan this dialog is editing. null = leave the active profile
    // alone; "" = the operator chose "Default"; a name = save into that plan.
    // Kept until Save so Cancel changes nothing.
    private var selectedProfileName: String? = null

    // The Advanced tab's "Advanced features" switch: off hides the WiFi mesh and
    // the whole FM tone section (placement, custom FM, no-PTT cable, test
    // mode) below. Hidden settings keep their
    // values -- this only decides what is shown.
    private val advanced = RadioLink.advancedEnabled(activity)

    // Test mode: receive only. Read per burst by the audio service, so unlike
    // the settings around it this one does NOT need a restart and is left out
    // of the `changed` comparison on purpose.
    private var txOff = RadioLink.fmTxOff(activity)

    // Station ID: callsign sent as clear Morse on FM every N minutes. Shown
    // whenever FM is in use, advanced or not -- an operator who must identify
    // should not have to find a hidden switch. Like txOff, read live by the
    // audio service, so it needs no restart and stays out of `changed`.
    private lateinit var callsignSection: View
    private lateinit var callsignField: EditText
    private lateinit var callsignIntervalField: EditText
    private var fmClear = RadioLink.fmClear(activity)
    private var fmModem = RadioLink.fmModem(activity)

    // The WiFi link (802.11s BLOS mesh) -- independent of transport/FM backup
    // entirely, so it lives outside the RadioGroup below rather than as a
    // fourth option in it. See RadioLink.wifiEnabled()'s own comment.
    private var wifiEnabled = RadioLink.wifiEnabled(activity)
    private var wifiIfname = RadioLink.wifiIfname(activity)
    private lateinit var wifiIfnameField: EditText

    /** Address -> name, paired radios and anything a scan has turned up. */
    private val found = LinkedHashMap<String, String>()

    /** The addresses in [found] known to be Meshtastic boards: they advertise
     * the Meshtastic service, or Android has it cached for a paired one. The
     * picker shows these or the others, matching the firmware checkbox. */
    private val meshFound = HashSet<String>()
    private var scanning = false

    private lateinit var deviceBox: LinearLayout
    private lateinit var statusLine: TextView
    private lateinit var scanButton: Button
    private lateinit var screenButton: Button
    private var screenOn = false
    private lateinit var bluetoothSection: View
    private var dialog: AlertDialog? = null

    /** Refreshes the list the moment a pairing completes, so it stops lying. */
    private val bondReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (intent.action == BluetoothDevice.ACTION_BOND_STATE_CHANGED) renderDevices()
        }
    }

    fun show() {
        val body = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(12), dp(20), 0)
        }

        // Every RadioButton needs its own explicit id. RadioGroup's
        // exclusivity (unchecking the previous selection when a new one is
        // tapped) looks up the previously-checked child by id via
        // findViewById() -- left at the default NO_ID (-1, what a
        // programmatically-created View has until something sets it),
        // View.findViewById(-1) short-circuits to null before it even
        // searches, so the lookup silently fails and the old button is
        // never unchecked. Found by hand while adding the third (FM) button:
        // tapping it left BOTH it and "USB cable" showing checked.
        if (RadioLink.transport(activity) == RadioLink.TRANSPORT_USB &&
            !RadioLink.isMeshtastic(activity) && !RadioLink.pendingRestart(activity)) {
            body.addView(Ui.filled(activity, "Switch to Bluetooth").apply {
                setOnClickListener {
                    BluetoothSetup(activity) { address, name ->
                        transport = RadioLink.TRANSPORT_BLE
                        meshtastic = false
                        chosenAddress = address
                        chosenName = name
                        save()
                    }.start()
                }
            })
            body.addView(TextView(activity).apply {
                val onCable = RnodeId.onUsbCable(activity)
                text = "Pairs the radio by Bluetooth and switches over. Keep the " +
                    "cable in until the bridge restarts." +
                    (if (onCable != null) "\nOn the cable now: Node ID $onCable." else "")
                textSize = 12f
                setTextColor(COLOR_IDLE)
                setPadding(0, dp(2), 0, dp(10))
            })
        }
        // Two questions, each asked once (operator, 2026-11-10): WHICH radio,
        // then HOW it is connected. They used to be one list (USB / Bluetooth
        // / FM audio) plus a separate "Meshtastic firmware" checkbox. Stored
        // exactly as before: transport usb/ble/fm, plus the firmware flag.
        //
        // Every RadioButton needs its own explicit id: RadioGroup unchecks the
        // previous choice through findViewById(), which silently does nothing
        // at the default NO_ID and leaves two buttons checked.
        fun choice(label: String, checked: Boolean) = RadioButton(activity).apply {
            id = View.generateViewId()
            text = label
            isChecked = checked
        }
        fun heading(text: String) = TextView(activity).apply {
            this.text = text
            textSize = 12f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(8), 0, 0)
        }
        var connection = if (transport == RadioLink.TRANSPORT_BLE) RadioLink.TRANSPORT_BLE
                         else RadioLink.TRANSPORT_USB

        body.addView(heading("Radio"))
        val radioGroup = RadioGroup(activity).apply { orientation = RadioGroup.VERTICAL }
        val rnodeButton = choice("RNode (LoRa)",
            transport != RadioLink.TRANSPORT_FM && !meshtastic)
        val meshButton = choice("Meshtastic board (LoRa)",
            transport != RadioLink.TRANSPORT_FM && meshtastic)
        val fmOnlyButton = choice("FM radio only, through a USB sound card",
            transport == RadioLink.TRANSPORT_FM)
        radioGroup.addView(rnodeButton)
        radioGroup.addView(meshButton)
        radioGroup.addView(fmOnlyButton)
        body.addView(radioGroup)

        val connectionGroup = RadioGroup(activity).apply { orientation = RadioGroup.VERTICAL }
        val usbButton = choice("USB cable", connection == RadioLink.TRANSPORT_USB)
        val bleButton = choice("Bluetooth", connection == RadioLink.TRANSPORT_BLE)
        connectionGroup.addView(usbButton)
        connectionGroup.addView(bleButton)
        connectionSection = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            addView(heading("Connection"))
            addView(connectionGroup)
            btOffSection = LinearLayout(activity).apply {
                orientation = LinearLayout.VERTICAL
                addView(com.google.android.material.checkbox.MaterialCheckBox(activity).apply {
                    text = "Turn the radio's Bluetooth off while it is on the cable"
                    isChecked = btOffOnCable
                    setOnCheckedChangeListener { _, on -> btOffOnCable = on }
                })
                addView(TextView(activity).apply {
                    text = "Stops a phone's Bluetooth connection from taking the " +
                        "radio away from the cable. The radio keeps this setting " +
                        "after you unplug it, so before you take it off the cable " +
                        "pick Bluetooth here (or use Switch to Bluetooth) while " +
                        "it is still plugged in."
                    textSize = 12f
                    setTextColor(COLOR_IDLE)
                    setPadding(dp(32), 0, 0, dp(6))
                })
                visibility = if (connection == RadioLink.TRANSPORT_USB &&
                    transport != RadioLink.TRANSPORT_FM && !meshtastic) View.VISIBLE else View.GONE
            }
            addView(btOffSection)
            visibility = if (transport == RadioLink.TRANSPORT_FM) View.GONE else View.VISIBLE
        }
        body.addView(connectionSection)

        fun refreshSections() {
            val fmOnly = transport == RadioLink.TRANSPORT_FM
            connectionSection.visibility = if (fmOnly) View.GONE else View.VISIBLE
            btOffSection.visibility =
                if (!fmOnly && connection == RadioLink.TRANSPORT_USB && !meshtastic) View.VISIBLE
                else View.GONE
            bluetoothSection.visibility =
                if (transport == RadioLink.TRANSPORT_BLE) View.VISIBLE else View.GONE
            fmBackupCheckbox.visibility = if (fmOnly) View.GONE else View.VISIBLE
            profileSection.visibility =
                if (fmInUse()) View.VISIBLE else View.GONE
            toneProfileSection.visibility =
                if (fmInUse() && advanced) View.VISIBLE else View.GONE
            callsignSection.visibility = if (fmInUse()) View.VISIBLE else View.GONE
        }
        radioGroup.setOnCheckedChangeListener { _, checked ->
            when (checked) {
                fmOnlyButton.id -> transport = RadioLink.TRANSPORT_FM
                else -> {
                    transport = connection
                    val wantMesh = checked == meshButton.id
                    if (wantMesh != meshtastic) {
                        meshtastic = wantMesh
                        // A radio chosen as the other kind is not a choice any
                        // more: connecting to an RNode as a Meshtastic board (or
                        // back) finds the wrong service and retries forever.
                        val chosen = chosenAddress
                        if (chosen != null && chosen in found && (chosen in meshFound) != wantMesh) {
                            chosenAddress = null
                            chosenName = null
                        }
                        renderDevices()
                    }
                }
            }
            refreshSections()
        }
        connectionGroup.setOnCheckedChangeListener { _, checked ->
            connection = if (checked == bleButton.id) RadioLink.TRANSPORT_BLE
                         else RadioLink.TRANSPORT_USB
            if (transport != RadioLink.TRANSPORT_FM) transport = connection
            refreshSections()
        }

        // LoRa-primary/FM-backup routing: FM stays attached and keeps
        // listening even while LoRa is carrying traffic, and the bridge fails
        // over to it automatically if LoRa goes unhealthy. See
        // RadioLink.fmBackupEnabled() and rns_bridge.py's
        // set_fm_backup_enabled().
        fmBackupCheckbox = com.google.android.material.checkbox.MaterialCheckBox(activity).apply {
            text = "Use FM as automatic backup"
            isChecked = fmBackup
            visibility = if (transport == RadioLink.TRANSPORT_FM) View.GONE else View.VISIBLE
            setOnCheckedChangeListener { _, checked ->
                fmBackup = checked
                // Turning backup on is the other way FM starts carrying
                // traffic, so it reveals the profile picker and the tone
                // picker too.
                profileSection.visibility =
                    if (fmInUse()) View.VISIBLE else View.GONE
                toneProfileSection.visibility =
                    if (fmInUse() && advanced) View.VISIBLE else View.GONE
                callsignSection.visibility = if (fmInUse()) View.VISIBLE else View.GONE
            }
        }
        body.addView(fmBackupCheckbox)

        profileSection = buildRadioProfileSection().apply {
            visibility = if (fmInUse()) View.VISIBLE else View.GONE
        }
        body.addView(profileSection)

        toneProfileSection = buildToneProfileSection().apply {
            visibility = if (fmInUse() && advanced) View.VISIBLE else View.GONE
        }
        body.addView(toneProfileSection)

        callsignSection = buildCallsignSection().apply {
            visibility = if (fmInUse()) View.VISIBLE else View.GONE
        }
        body.addView(callsignSection)

        // Not a fourth RadioButton above: WiFi is not another way of reaching
        // the LoRa radio, it is its own separate link that runs alongside
        // whichever of USB/BLE/FM is selected -- the same relationship FM
        // backup has to LoRa, wired into rns_bridge.py's N-way failover (LoRa
        // primary, then FM, then WiFi last) rather than exclusive with any of
        // them. WiFi being last means enabling this checkbox cannot preempt a
        // working LoRa/FM link; it only becomes active when nothing else is.
        val wifiCheckbox = com.google.android.material.checkbox.MaterialCheckBox(activity).apply {
            text = "Use a WiFi mesh as an additional link"
            isChecked = wifiEnabled
            visibility = if (advanced) View.VISIBLE else View.GONE
            setOnCheckedChangeListener { _, checked ->
                wifiEnabled = checked
                wifiIfnameField.visibility = if (checked) View.VISIBLE else View.GONE
            }
        }
        body.addView(wifiCheckbox)

        wifiIfnameField = EditText(activity).apply {
            hint = "Mesh interface name, e.g. wlan0 -- blank uses every interface"
            textSize = 12f
            setText(wifiIfname)
            visibility = if (advanced && wifiEnabled) View.VISIBLE else View.GONE
        }
        body.addView(wifiIfnameField)

        bluetoothSection = buildBluetoothSection().apply {
            visibility = if (transport == RadioLink.TRANSPORT_BLE) View.VISIBLE else View.GONE
        }
        body.addView(bluetoothSection)

        body.addView(buildRadioBluetoothControls())

        dialog = MaterialAlertDialogBuilder(activity)
            .setTitle("Radio link")
            .setView(ScrollView(activity).apply { addView(body) })
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Save", null) // wired below so it can validate
            .create()

        dialog?.setOnShowListener {
            dialog?.getButton(AlertDialog.BUTTON_POSITIVE)?.setOnClickListener { save() }
        }
        dialog?.setOnDismissListener {
            stopScan()
            unregisterPinReceiver()
            try { activity.unregisterReceiver(bondReceiver) } catch (e: Exception) { /* never registered */ }
            executor.shutdownNow()
        }

        ContextCompat.registerReceiver(
            activity,
            bondReceiver,
            IntentFilter(BluetoothDevice.ACTION_BOND_STATE_CHANGED),
            ContextCompat.RECEIVER_NOT_EXPORTED
        )
        loadPairedDevices()
        renderDevices()
        dialog?.show()
    }

    /** Whether FM would carry traffic at all with the current selections. The
     * dialog's own version of RadioLink.fmInUse(), reading the UNSAVED choices
     * -- the picker has to appear the moment FM is selected, not after a
     * save. */
    private fun fmInUse(): Boolean =
        transport == RadioLink.TRANSPORT_FM || fmBackup

    private fun buildRadioProfileSection(): View {
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(10), 0, 0)
        }
        buildRadioProfileBlock(box)
        return box
    }

    /**
     * Saved per-radio modem plans.
     *
     * The USB audio interface is anonymous (every Digirig reports the same
     * product name and no serial), so this cannot auto-detect the radio. It
     * is a named snapshot the operator picks once per swap, which is still
     * far less error-prone than re-entering tones, rate, keying and lead-in.
     */
    private fun buildRadioProfileBlock(box: LinearLayout) {
        box.addView(TextView(activity).apply {
            text = "Radio profile"
            textSize = 12f
            setTypeface(typeface, Typeface.BOLD)
        })
        box.addView(TextView(activity).apply {
            text = "Remembers tones, rate, keying and lead-in for a radio. The " +
                "USB cable has no serial number, so pick the profile for the " +
                "radio you plugged in. \u201CDefault\u201D only clears the label; " +
                "the settings below stay."
            textSize = 12f
        })

        val active = RadioLink.fmActiveRadio(activity)
        profileEntries.clear()
        profileEntries.add("Default (no saved profile)")
        profileEntries.addAll(RadioLink.fmRadioProfileNames(activity))
        profileAdapter = ArrayAdapter(
            activity, android.R.layout.simple_spinner_dropdown_item, profileEntries)
        profileSpinner = Spinner(activity).apply {
            adapter = profileAdapter
            setSelection(profileEntries.indexOf(active).coerceAtLeast(0))
            onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                override fun onItemSelected(
                    parent: AdapterView<*>?, view: View?, position: Int, id: Long,
                ) {
                    if (!profileSpinnerReady) return
                    val name = profileEntries.getOrNull(position).orEmpty()
                    if (position == 0) {
                        selectedProfileName = ""
                        profileDeleteButton?.isEnabled = false
                    } else if (name != selectedProfileName) {
                        // The spinner reports its initial selection after the
                        // dialog is built. That is not an edit: the active
                        // profile is already the one the bridge loaded.
                        if (selectedProfileName == null &&
                            name == RadioLink.fmActiveRadio(activity)) {
                            selectedProfileName = name
                        } else {
                            loadProfileIntoDialog(name)
                        }
                    }
                }

                override fun onNothingSelected(parent: AdapterView<*>?) {}
            }
        }
        box.addView(profileSpinner)

        val row = LinearLayout(activity).apply { orientation = LinearLayout.HORIZONTAL }
        row.addView(Ui.outlined(activity, "Save current as…").apply {
            setOnClickListener { saveProfileAs() }
        })
        profileDeleteButton = Ui.outlined(activity, "Delete").apply {
            isEnabled = active.isNotBlank()
            setOnClickListener { deleteActiveProfile() }
        }
        row.addView(profileDeleteButton)
        box.addView(row)
        box.addView(Ui.outlined(activity, "Measure this radio…").apply {
            setOnClickListener { measureRadio() }
        })
        box.addView(TextView(activity).apply {
            text = "Silent pre-roll after key-up"
            textSize = 12f
            setTypeface(typeface, Typeface.BOLD)
            setPadding(0, dp(8), 0, 0)
        })
        box.addView(TextView(activity).apply {
            text = "Some radios need the carrier up before the waveform. Off " +
                "for the TYT bench pair; about 1 s for the Baofeng Mini."
            textSize = 12f
        })
        preRollGroup = RadioGroup(activity).apply { orientation = RadioGroup.VERTICAL }
        preRollButtons.clear()
        listOf(0 to "Off", 500 to "0.5 s", 1000 to "1 s", 1500 to "1.5 s").forEach { (ms, label) ->
            val button = RadioButton(activity).apply {
                id = View.generateViewId()
                text = label
                textSize = 12f
                isChecked = silentLeadInMs == ms
                setOnCheckedChangeListener { _, checked ->
                    if (checked) silentLeadInMs = ms
                }
            }
            preRollButtons[ms] = button
            preRollGroup!!.addView(button)
        }
        box.addView(preRollGroup)
        box.addView(TextView(activity).apply {
            text = "The Home tab's net code is still the only check that " +
                "both ends agree."
            textSize = 12f
        })
        box.addView(View(activity).apply { minimumHeight = dp(8) })
    }

    private fun loadProfileIntoDialog(name: String) {
        val plan = RadioLink.fmRadioProfiles(activity)[name]
        if (plan == null) {
            refreshProfileSpinner()
            return
        }
        selectedProfileName = name
        showFmPlan(plan.toneProfile, plan.customSpec, plan.voxCable, plan.silentLeadInMs)
        profileDeleteButton?.isEnabled = true
        Toast.makeText(activity, "Loaded profile: $name", Toast.LENGTH_SHORT).show()
    }

    /** Put one FM plan into the dialog's fields and controls. */
    private fun showFmPlan(tone: String, custom: String, vox: Boolean, leadInMs: Int) {
        toneProfile = tone
        customSpec = custom
        voxCable = vox
        selectTone(toneProfile)
        voxCheck?.isChecked = voxCable
        silentLeadInMs = leadInMs
        preRollButtons.entries.forEach { (ms, b) -> b.isChecked = ms == silentLeadInMs }
        showCustomState()
    }

    /** Back to the FM settings actually in use, e.g. after the profile that
     * was loaded into the dialog has been deleted. */
    private fun showLiveFmSettings() {
        showFmPlan(RadioLink.fmToneProfile(activity), RadioLink.fmCustomSpec(activity),
                   RadioLink.fmVoxCable(activity), RadioLink.fmSilentLeadInMs(activity))
    }

    private fun selectTone(name: String) {
        val index = toneNames.indexOf(name)
        if (index >= 0) toneButtons.getOrNull(index)?.isChecked = true
        // Custom is advanced-only, but it must stay visible while it is the
        // selected plan -- a hidden setting must never be the one in use.
        val customIndex = toneNames.indexOf(RadioLink.PROFILE_CUSTOM)
        toneButtons.getOrNull(customIndex)?.visibility =
            if (advanced || toneProfile == RadioLink.PROFILE_CUSTOM) View.VISIBLE
            else View.GONE
    }

    private fun refreshProfileSpinner() {
        val shown = selectedProfileName ?: RadioLink.fmActiveRadio(activity)
        profileEntries.clear()
        profileEntries.add("Default (no saved profile)")
        profileEntries.addAll(RadioLink.fmRadioProfileNames(activity))
        profileAdapter?.notifyDataSetChanged()
        profileSpinnerReady = false
        profileSpinner?.setSelection(profileEntries.indexOf(shown).coerceAtLeast(0))
        profileSpinnerReady = true
        profileDeleteButton?.isEnabled = shown.isNotBlank()
    }

    private fun saveProfileAs() {
        val field = EditText(activity).apply {
            hint = "Radio name (e.g. Baofeng Mini)"
            setSingleLine()
        }
        val dlg = MaterialAlertDialogBuilder(activity)
            .setTitle("Save radio profile")
            .setMessage("Remembers the current tones, rate, keying and lead-in.")
            .setView(field)
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Save", null)
            .create()
        dlg.setOnShowListener {
            dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val name = field.text.toString().trim()
                if (name.isEmpty()) {
                    field.error = "Enter a name"
                    return@setOnClickListener
                }
                if (RadioLink.fmRadioProfiles(activity).containsKey(name)) {
                    MaterialAlertDialogBuilder(activity)
                        .setTitle("Overwrite profile?")
                        .setMessage("A profile named \"$name\" already exists.")
                        .setNegativeButton("Cancel", null)
                        .setPositiveButton("Overwrite") { _, _ ->
                            doSaveProfile(name)
                            dlg.dismiss()
                        }
                        .show()
                } else {
                    doSaveProfile(name)
                    dlg.dismiss()
                }
            }
        }
        dlg.show()
    }

    private fun doSaveProfile(name: String) {
        if (toneProfile == RadioLink.PROFILE_CUSTOM && customSpec.isBlank()) {
            Toast.makeText(
                activity, "Set up the custom FM settings first", Toast.LENGTH_LONG).show()
            return
        }
        if (!RadioLink.saveFmRadioPlan(
                activity, name, toneProfile, customSpec, voxCable,
                silentLeadInMs = silentLeadInMs, activate = false)) return
        selectedProfileName = name
        refreshProfileSpinner()
        Toast.makeText(activity, "Saved profile: $name", Toast.LENGTH_SHORT).show()
    }

    /** The tone sweep, run from the radio-profile section. It saves the chosen
     * candidate as a profile and loads it into this dialog; the normal Save
     * still owns applying it and asking for the restart. */
    private fun measureRadio() {
        FmTuneDialog(activity, onSaveProfile = { specJson, netCode, preRollMs ->
            saveMeasuredProfile(specJson, netCode, preRollMs)
        }).show()
    }

    private fun saveMeasuredProfile(specJson: String, netCode: String, preRollMs: Int) {
        // Snap the measurement to the profile's 0.5 s steps. The value is the
        // SENDER's pre-roll, so the dialog says to use the same on both ends.
        val pre = listOf(0, 500, 1000, 1500)
            .minByOrNull { kotlin.math.abs(it - preRollMs) } ?: 0
        val suggested = (selectedProfileName
            ?: RadioLink.fmActiveRadio(activity)).ifBlank { "Measured radio" }
        val field = EditText(activity).apply {
            setText(suggested)
            hint = "Radio name"
            setSingleLine()
        }
        val dlg = MaterialAlertDialogBuilder(activity)
            .setTitle("Save measured plan")
            .setMessage(("Net code $netCode. Sender pre-roll %.1f s; use the " +
                "same value on both ends.").format(pre / 1000.0))
            .setView(field)
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Save", null)
            .create()
        dlg.setOnShowListener {
            dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val name = field.text.toString().trim()
                if (name.isEmpty()) {
                    field.error = "Enter a name"
                    return@setOnClickListener
                }
                if (!RadioLink.saveFmRadioPlan(
                        activity, name, RadioLink.PROFILE_CUSTOM, specJson, voxCable,
                        silentLeadInMs = pre, activate = false))
                    return@setOnClickListener
                selectedProfileName = name
                toneProfile = RadioLink.PROFILE_CUSTOM
                customSpec = specJson
                silentLeadInMs = pre
                selectTone(RadioLink.PROFILE_CUSTOM)
                preRollButtons[pre]?.isChecked = true
                showCustomState()
                refreshProfileSpinner()
                Toast.makeText(activity,
                    "Saved \"$name\" with a %.1f s pre-roll. Use the same on both ends."
                        .format(pre / 1000.0),
                    Toast.LENGTH_LONG).show()
                dlg.dismiss()
            }
        }
        dlg.show()
    }

    private fun deleteActiveProfile() {
        val name = (selectedProfileName ?: RadioLink.fmActiveRadio(activity)).trim()
        if (name.isEmpty()) return
        MaterialAlertDialogBuilder(activity)
            .setTitle("Delete radio profile?")
            .setMessage("Remove \"$name\"? The current FM settings stay as they are.")
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Delete") { _, _ ->
                RadioLink.deleteFmRadioProfile(activity, name)
                if (selectedProfileName == name) {
                    // The dialog is still showing the deleted profile's
                    // settings. Left there, the next Save wrote them into the
                    // ACTIVE profile (review finding 17). Show what is
                    // actually in use instead.
                    selectedProfileName = null
                    showLiveFmSettings()
                }
                refreshProfileSpinner()
                Toast.makeText(
                    activity, "Deleted profile: $name", Toast.LENGTH_SHORT).show()
            }
            .show()
    }

    /**
     * The FM tone placement picker.
     *
     * CARRIES A WARNING LINE rather than just a list, because this is the only
     * setting in this dialog that can take a node off the air with no symptom
     * an operator can read off their own phone: two nodes on different
     * profiles recover nothing from each other, and neither one can be told
     * why. Everything else here fails visibly (no such radio, no paired
     * device, a dead USB cable).
     */
    private fun buildToneProfileSection(): View {
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(10), 0, 0)
        }
        box.addView(TextView(activity).apply {
            text = "FM tone placement"
            textSize = 12f
        })
        box.addView(TextView(activity).apply {
            text = "All FM phones must match (check the net code on Status)."
            textSize = 12f
        })

        // Same explicit-id requirement as the transport group above -- see its
        // comment: RadioGroup unchecks the previous selection by
        // findViewById(), which silently no-ops at the default NO_ID.
        toneGroup = RadioGroup(activity).apply { orientation = RadioGroup.VERTICAL }
        toneNames = RadioLink.TONE_PROFILES + RadioLink.PROFILE_CUSTOM
        toneButtons = toneNames.map { name ->
            RadioButton(activity).apply {
                id = View.generateViewId()
                text = if (name == RadioLink.PROFILE_CUSTOM)
                    "Custom - your own tones, rate and keying"
                else RadioLink.toneProfileLabel(name)
                textSize = 12f
                isChecked = name == toneProfile
                // Custom is advanced -- but stays listed while it is the one
                // in use, so a hidden setting is never the selected one.
                if (name == RadioLink.PROFILE_CUSTOM && !advanced &&
                    toneProfile != RadioLink.PROFILE_CUSTOM) visibility = View.GONE
                toneGroup!!.addView(this)
            }
        }
        toneGroup!!.setOnCheckedChangeListener { _, checked ->
            val index = toneButtons.indexOfFirst { it.id == checked }
            if (index < 0) return@setOnCheckedChangeListener
            toneProfile = toneNames[index]
            showCustomState()
            // Nothing to run on yet: open the editor straight away.
            if (toneProfile == RadioLink.PROFILE_CUSTOM && customSpec.isBlank()) {
                openCustomEditor()
            }
        }
        box.addView(toneGroup)

        customLabel = TextView(activity).apply {
            textSize = 12f
            setPadding(dp(32), 0, 0, 0)
        }
        box.addView(customLabel)
        customEditButton = Ui.outlined(activity, "Edit custom settings\u2026").apply {
            setOnClickListener { openCustomEditor() }
        }
        box.addView(customEditButton)

        // Custom settings carry their own keying (chosen in the editor), so
        // this checkbox applies to the presets only and hides for Custom.
        voxSection = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            val check = com.google.android.material.checkbox.MaterialCheckBox(activity).apply {
                text = "Cable has no PTT pin (K1 PRO / VOX radio)"
                isChecked = voxCable
                setOnCheckedChangeListener { _, checked -> voxCable = checked }
            }
            voxCheck = check
            addView(check)
            addView(TextView(activity).apply {
                text = "Off for a Digirig Lite. On adds ~1 s lead-in for VOX."
                textSize = 12f
            })
        }
        box.addView(voxSection)
        showCustomState()
        // Only now can a spinner change safely redraw the tone group: the
        // buttons and the VOX checkbox exist.
        profileSpinnerReady = true

        if (advanced) box.addView(com.google.android.material.checkbox.MaterialCheckBox(activity).apply {
            text = "Test mode: receive only, do not transmit"
            isChecked = txOff
            setOnCheckedChangeListener { _, checked -> txOff = checked }
        })
        if (advanced) box.addView(TextView(activity).apply {
            text = "Stops ALL FM sending from this phone. Turn off after testing."
            textSize = 12f
        })
        return box
    }

    private fun buildCallsignSection(): View {
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(10), 0, 0)
        }
        // Which modem this phone SENDS on. Not a net setting: every phone
        // decodes both, so phones on different choices still hear each other.
        box.addView(TextView(activity).apply {
            text = "FM modem"
            textSize = 12f
        })
        val modemGroup = RadioGroup(activity).apply { orientation = RadioGroup.VERTICAL }
        listOf(
            RadioLink.FM_MODEM_AUTO to "Auto: APRS, codec2 when weak",
            RadioLink.FM_MODEM_CODEC2 to "codec2 only",
            RadioLink.FM_MODEM_APRS to "APRS only (testing)",
        ).forEach { (mode, label) ->
            modemGroup.addView(RadioButton(activity).apply {
                id = View.generateViewId()
                text = label
                textSize = 12f
                isChecked = fmModem == mode
                setOnCheckedChangeListener { _, checked -> if (checked) fmModem = mode }
            })
        }
        box.addView(modemGroup)
        box.addView(TextView(activity).apply {
            text = "APRS is about 2-4x faster but needs a stronger signal. " +
                "Resends always use codec2. Phones on different choices still " +
                "hear each other."
            textSize = 12f
        })
        box.addView(View(activity).apply { minimumHeight = dp(8) })
        box.addView(TextView(activity).apply {
            text = "FM station ID"
            textSize = 12f
        })
        box.addView(com.google.android.material.checkbox.MaterialCheckBox(activity).apply {
            text = "Send FM unencrypted"
            isChecked = fmClear
            setOnCheckedChangeListener { _, checked -> fmClear = checked }
        })
        box.addView(TextView(activity).apply {
            text = "For ham use. LoRa stays encrypted. All FM phones must match."
            textSize = 12f
        })
        callsignField = EditText(activity).apply {
            hint = "Callsign (blank = off)"
            textSize = 12f
            isSingleLine = true
            inputType = android.text.InputType.TYPE_CLASS_TEXT or
                android.text.InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS or
                android.text.InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            setText(RadioLink.fmCallsign(activity))
        }
        callsignIntervalField = EditText(activity).apply {
            hint = "10"
            textSize = 12f
            isSingleLine = true
            inputType = android.text.InputType.TYPE_CLASS_NUMBER
            setText(RadioLink.fmCallsignIntervalMin(activity).toString())
        }
        // Callsign and interval on one row: "[callsign      ] every [10] min".
        box.addView(LinearLayout(activity).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = android.view.Gravity.CENTER_VERTICAL
            addView(callsignField, LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
            addView(TextView(activity).apply {
                text = " every "
                textSize = 12f
            })
            addView(callsignIntervalField, LinearLayout.LayoutParams(
                dp(48), LinearLayout.LayoutParams.WRAP_CONTENT))
            addView(TextView(activity).apply {
                text = " min"
                textSize = 12f
            })
        })
        box.addView(TextView(activity).apply {
            text = "Sent as Morse tone, in the clear (~5 s)."
            textSize = 12f
        })
        return box
    }

    /** The custom line under the picker: its net code once set up, and
     * whether the VOX checkbox applies. */
    private fun showCustomState() {
        val custom = toneProfile == RadioLink.PROFILE_CUSTOM
        voxSection.visibility = if (custom || !advanced) View.GONE else View.VISIBLE
        val showCustom = advanced || custom
        customLabel.visibility = if (showCustom) View.VISIBLE else View.GONE
        customEditButton.visibility = if (showCustom) View.VISIBLE else View.GONE
        customLabel.text = when {
            customSpec.isBlank() -> "Custom: not set up yet"
            else -> "Custom: " + customNetCode()
        }
        customLabel.setTextColor(if (custom) COLOR_WARN else COLOR_IDLE)
    }

    private fun customNetCode(): String = try {
        if (!com.chaquo.python.Python.isStarted()) {
            com.chaquo.python.Python.start(
                com.chaquo.python.android.AndroidPlatform(activity.applicationContext))
        }
        val d = org.json.JSONObject(com.chaquo.python.Python.getInstance()
            .getModule("fm_custom").callAttr("describe_json", customSpec, false).toString())
        if (d.optBoolean("ok")) d.optString("net_code")
        else "UNUSABLE - " + d.optString("error")
    } catch (e: Exception) {
        Log.w(TAG, "could not describe the custom FM settings", e)
        "(could not read)"
    }

    private fun openCustomEditor() {
        FmCustomDialog(activity, customSpec) { spec ->
            customSpec = spec
            showCustomState()
        }.show()
    }

    private fun buildBluetoothSection(): View {
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(10), 0, 0)
        }
        box.addView(TextView(activity).apply {
            text = "Which radio"
            textSize = 12f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(COLOR_IDLE)
        })
        deviceBox = LinearLayout(activity).apply { orientation = LinearLayout.VERTICAL }
        box.addView(deviceBox)

        statusLine = TextView(activity).apply {
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(6), 0, dp(2))
        }
        box.addView(statusLine)

        scanButton = Button(activity).apply {
            text = "Scan for radios"
            textSize = 12f
            setOnClickListener { if (scanning) stopScan() else startScan() }
        }
        box.addView(scanButton)
        return box
    }

    /**
     * The radio ships with Bluetooth switched off, and the command to switch
     * it on has to travel down a wire. That is a genuine chicken and egg, and
     * the usual answer is a laptop and rnodeconf — but this app already owns
     * the byte pipe to the radio, so it is one short command over whatever
     * link is currently up.
     */
    private fun buildRadioBluetoothControls(): View {
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, dp(18), 0, dp(4))
        }
        box.addView(TextView(activity).apply {
            text = "On the radio itself"
            textSize = 12f
            setTypeface(typeface, Typeface.BOLD)
            setTextColor(COLOR_IDLE)
        })
        box.addView(TextView(activity).apply {
            text = "All of these need a working link right now."
            textSize = 12f
            setTextColor(COLOR_IDLE)
            setPadding(0, dp(2), 0, dp(6))
        })

        // First, because it answers the question you have before any of the
        // others: which of the radios on the table is the one this phone is
        // talking to. The cable used to answer that by existing.
        box.addView(Button(activity).apply {
            text = "Identify — flash this phone's radio"
            textSize = 12f
            setOnClickListener { identifyRadio() }
        })

        // The radio's screen is the radio's by default. Taking it over is a
        // choice, and reversible from the same button.
        screenButton = Button(activity).apply {
            text = "Radio screen…"
            textSize = 12f
            setOnClickListener { toggleRadioScreen() }
        }
        box.addView(screenButton)
        refreshScreenButton()

        return box
    }

    /** Reads the current setting out of Python so the button states a fact. */
    private fun refreshScreenButton() {
        executor.execute {
            val on = PythonRnsService.call("get_radio_display") == "on"
            handler.post {
                screenOn = on
                screenButton.text =
                    if (on) "Give the screen back to the radio"
                    else "Show this node on the radio's screen"
            }
        }
    }

    private fun toggleRadioScreen() {
        val want = !screenOn
        executor.execute {
            val reply = PythonRnsService.call("set_radio_display", if (want) "on" else "off")
            handler.post {
                Toast.makeText(
                    activity,
                    reply ?: "The bridge is not running, so the radio cannot be told",
                    Toast.LENGTH_LONG
                ).show()
                refreshScreenButton()
            }
        }
    }

    private fun identifyRadio() {
        Toast.makeText(activity, "Asking the radio to flash…", Toast.LENGTH_SHORT).show()
        executor.execute {
            val reply = PythonRnsService.call("identify_radio")
            handler.post {
                Toast.makeText(
                    activity,
                    reply ?: "The bridge is not running, so there is no link to the radio",
                    Toast.LENGTH_LONG
                ).show()
            }
        }
    }

    @SuppressLint("MissingPermission") // gated on hasPermissions() before the dialog opens
    private fun loadPairedDevices() {
        val adapter = this.adapter ?: return
        if (!hasPermissions(activity)) return
        adapter.bondedDevices.orEmpty().forEach { device ->
            val name = device.name ?: device.address
            when {
                device.uuids?.any { it.uuid == BleSerialBridgeService.MESH_SERVICE } == true ||
                        // Android does not always cache an LE device's services,
                        // so a paired board under its stock name counts too.
                        device.name?.startsWith("Meshtastic") == true -> {
                    found[device.address] = name
                    meshFound.add(device.address)
                }
                device.name?.startsWith(BleSerialBridgeService.RNODE_NAME_PREFIX) == true ->
                    found[device.address] = name
            }
        }
        // The saved choice is always listed, so it can be seen and changed even
        // when nothing above recognised it -- a board renamed by its owner.
        val chosen = chosenAddress
        if (chosen != null && chosen !in found) {
            found[chosen] = chosenName ?: chosen
            if (meshtastic) meshFound.add(chosen)
        }
    }

    /** The radios in [found] of the kind the firmware checkbox says. */
    private fun shownDevices(): Map<String, String> =
        found.filterKeys { (it in meshFound) == meshtastic }

    @SuppressLint("MissingPermission")
    private fun renderDevices() {
        if (!::deviceBox.isInitialized) return
        deviceBox.removeAllViews()

        val shown = shownDevices()
        // One paired radio and nothing chosen: that is the radio (replaces the
        // old "Use the only paired radio" row, 2026-11-10). With several, the
        // operator picks; save() insists.
        if (chosenAddress == null) {
            val paired = shown.keys.filter {
                try { adapter?.getRemoteDevice(it)?.bondState == BluetoothDevice.BOND_BONDED }
                catch (e: Exception) { false }
            }
            if (paired.size == 1) {
                chosenAddress = paired[0]
                chosenName = shown[paired[0]]
            }
        }
        if (shown.isEmpty()) {
            deviceBox.addView(TextView(activity).apply {
                text = if (meshtastic)
                    "No Meshtastic boards found yet. Make sure the board's Bluetooth is " +
                        "on and no other phone or app is connected to it, then scan."
                else "No radios found yet. With the radio on the cable, use Switch to Bluetooth above; otherwise scan."
                textSize = 12f
                setTextColor(COLOR_WARN)
                setPadding(0, dp(6), 0, dp(2))
            })
            return
        }

        shown.forEach { (address, name) ->
            val device = try { adapter?.getRemoteDevice(address) } catch (e: Exception) { null }
            val bonded = device?.bondState == BluetoothDevice.BOND_BONDED
            val id = Ui.rnodeNodeId(name)
            deviceBox.addView(deviceRow(
                label = if (id != null) "Node ID $id" else name,
                detail = (if (id != null) "$name · " else "") + address +
                    (if (bonded) " · paired" else " · tap to pair"),
                selected = address == chosenAddress,
                bonded = bonded,
            ) {
                chosenAddress = address
                chosenName = name
                if (!bonded && device != null) pair(device)
                renderDevices()
            })
        }
    }

    private fun deviceRow(
        label: String,
        detail: String,
        selected: Boolean,
        bonded: Boolean,
        onClick: () -> Unit,
    ): View {
        val box = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(10), dp(8), dp(10), dp(8))
            isClickable = true
            setOnClickListener { onClick() }
        }
        box.addView(TextView(activity).apply {
            // The marker is a character, not just a colour: this screen gets
            // read outdoors.
            text = (if (selected) "● " else "○ ") + label
            textSize = 14f
            setTypeface(typeface, if (selected) Typeface.BOLD else Typeface.NORMAL)
        })
        box.addView(TextView(activity).apply {
            text = detail
            textSize = 12f
            setTextColor(if (bonded) COLOR_IDLE else COLOR_WARN)
            setPadding(dp(16), 0, 0, 0)
        })
        return box
    }

    /**
     * Manual pairing of an RNode picked from the list (BluetoothSetup.pairPicked).
     *
     * The radio reports its pairing code only once pairing has started, so the
     * code cannot be shown before the Pair tap (measured 2026-11-10). With the
     * radio on this phone's cable, the app puts it into pairing mode and fills
     * the code in; without, the radio's own button does that and the code is
     * read off its screen.
     */
    @SuppressLint("MissingPermission")
    private fun pair(device: BluetoothDevice) {
        if (meshtastic) {
            pairMeshtastic(device)
            return
        }
        val name = device.name ?: found[device.address] ?: device.address
        val overCable = RadioLink.transport(activity) == RadioLink.TRANSPORT_USB &&
            !RadioLink.isMeshtastic(activity)
        MaterialAlertDialogBuilder(activity)
            .setTitle("Pair with $name")
            .setMessage(if (overCable)
                    "1. Keep this radio on the phone's USB cable.\n" +
                        "2. Tap Pair below. The app turns on its Bluetooth and puts " +
                        "it into pairing mode.\n" +
                        "3. Android may ask for a 6-digit code. The app fills it in; " +
                        "if it cannot, the code is shown here to type."
                else "1. Hold the radio's button for 5 seconds. Its screen shows a " +
                    "6-digit code.\n" +
                        "2. Tap Pair below.\n" +
                        "3. Android shows a code box: type those 6 digits there. " +
                        "That is the radio's pairing code, not your phone's PIN.")
            .setNegativeButton("Not now", null)
            .setPositiveButton("Pair") { _, _ ->
                BluetoothSetup(activity) { _, _ -> renderDevices() }
                    .pairPicked(device, name, overCable)
            }
            .show()
    }

    /**
     * A board with no screen cannot show a PIN, so the app supplies it: the
     * managed profile ("Use the app's settings") gives each board its own PIN,
     * derived from the mesh passphrase and the board's node number
     * (mt_config.derive_bt_pin). The node number is in the board's Bluetooth
     * address, so every phone with the passphrase can work out the PIN here.
     *
     * The PIN is also typed into Android's prompt for you when Android allows
     * it (setPin on the pairing request). Whether it does depends on the phone,
     * so the PIN is always shown as well.
     */
    @SuppressLint("MissingPermission")
    private fun pairMeshtastic(device: BluetoothDevice) {
        executor.execute {
            val pin = PythonRnsService.call(
                "get_mesh_bt_pin", device.address, device.name ?: ""
            ).orEmpty()
            handler.post {
                val message = if (pin.isNotEmpty()) {
                    "PIN: $pin\n\nThis is the PIN this board gets from \"Use " +
                        "the app's settings\" (it comes from the mesh passphrase " +
                        "and the board's own number, so each board has a " +
                        "different one). The app will try to enter it for you; if " +
                        "Android asks, type it.\n\nA board that has never had " +
                        "the app's settings applied still has the factory PIN, " +
                        "123456 (or, if it has a screen, the one it shows). " +
                        "Plug it in by USB once and apply the settings to " +
                        "switch it over.\n\nA board talks to one phone or app " +
                        "at a time: disconnect the Meshtastic app first."
                } else {
                    "There is no mesh passphrase yet, so the app has no PIN to " +
                        "offer. A board never set up by this app uses 123456, or " +
                        "the PIN on its screen if it has one."
                }
                MaterialAlertDialogBuilder(activity)
                    .setTitle("Pair with ${device.name ?: device.address}")
                    .setMessage(message)
                    .setNegativeButton("Not now", null)
                    .setPositiveButton("Pair") { _, _ ->
                        if (pin.isNotEmpty()) autoEnterPin(device, pin)
                        if (!device.createBond()) {
                            Toast.makeText(
                                activity, "Android refused to start pairing", Toast.LENGTH_LONG
                            ).show()
                        }
                    }
                    .show()
            }
        }
    }

    private var pinReceiver: BroadcastReceiver? = null

    /** Answers Android's PIN prompt for this one device, once, if allowed. */
    private fun autoEnterPin(device: BluetoothDevice, pin: String) {
        unregisterPinReceiver()
        val receiver = object : BroadcastReceiver() {
            @SuppressLint("MissingPermission")
            override fun onReceive(context: Context, intent: Intent) {
                if (intent.action != BluetoothDevice.ACTION_PAIRING_REQUEST) return
                val asked: BluetoothDevice? =
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU)
                        intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE, BluetoothDevice::class.java)
                    else @Suppress("DEPRECATION") intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE)
                if (asked?.address != device.address) return
                val variant = intent.getIntExtra(BluetoothDevice.EXTRA_PAIRING_VARIANT, -1)
                val entered = try {
                    // 0 is PAIRING_VARIANT_PIN; 1 (passkey) is hidden API but
                    // takes the same digits through the same call.
                    (variant == BluetoothDevice.PAIRING_VARIANT_PIN || variant == 1) &&
                            device.setPin(pin.toByteArray())
                } catch (e: Exception) {
                    Log.w(TAG, "Could not enter the PIN automatically", e)
                    false
                }
                Log.i(TAG, "Pairing request variant=$variant, PIN entered automatically: $entered")
                if (entered && isOrderedBroadcast) abortBroadcast()
                unregisterPinReceiver()
            }
        }
        val filter = IntentFilter(BluetoothDevice.ACTION_PAIRING_REQUEST).apply {
            priority = IntentFilter.SYSTEM_HIGH_PRIORITY - 1
        }
        ContextCompat.registerReceiver(activity, receiver, filter, ContextCompat.RECEIVER_EXPORTED)
        pinReceiver = receiver
        // Not left listening: a pairing that never starts must not leave a
        // receiver answering some later request.
        handler.postDelayed({ unregisterPinReceiver() }, 60_000L)
    }

    private fun unregisterPinReceiver() {
        val r = pinReceiver ?: return
        pinReceiver = null
        try { activity.unregisterReceiver(r) } catch (e: Exception) { /* already gone */ }
    }

    @SuppressLint("MissingPermission")
    private fun startScan() {
        val adapter = this.adapter
        if (adapter == null) {
            statusLine.text = "This phone has no Bluetooth"
            return
        }
        if (!adapter.isEnabled) {
            statusLine.text = "Bluetooth is switched off on this phone"
            return
        }
        val scanner = adapter.bluetoothLeScanner
        if (scanner == null) {
            statusLine.text = "Bluetooth scanning is unavailable"
            return
        }
        // Deliberately unfiltered. Filtering on the serial service UUID would
        // be tidier, but it only matches radios that advertise that UUID, and
        // whether they do depends on the firmware build -- a filter that
        // silently finds nothing is worse than a short noisy scan.
        scanner.startScan(
            null,
            ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY).build(),
            scanCallback
        )
        scanning = true
        scanButton.text = "Stop scanning"
        statusLine.text = "Scanning…"
        statusLine.setTextColor(COLOR_UP)
        handler.postDelayed({ stopScan() }, SCAN_MS)
    }

    @SuppressLint("MissingPermission")
    private fun stopScan() {
        if (!scanning) return
        scanning = false
        try {
            adapter?.bluetoothLeScanner?.stopScan(scanCallback)
        } catch (e: Exception) {
            Log.w(TAG, "Could not stop the scan", e)
        }
        handler.removeCallbacksAndMessages(null)
        scanButton.text = "Scan for radios"
        statusLine.setTextColor(COLOR_IDLE)
        statusLine.text =
            if (shownDevices().isEmpty()) "No radios found. Is the radio's Bluetooth switched on?"
            else "${shownDevices().size} radio(s) known"
    }

    private val scanCallback = object : ScanCallback() {
        @SuppressLint("MissingPermission")
        override fun onScanResult(callbackType: Int, result: ScanResult) {
            val record = result.scanRecord
            val address = result.device.address
            val advertisesMesh =
                record?.serviceUuids?.any { it.uuid == BleSerialBridgeService.MESH_SERVICE } == true
            val name = record?.deviceName ?: result.device.name
                ?: (if (advertisesMesh) address else return)
            val advertisesUart =
                record?.serviceUuids?.any { it.uuid == BleSerialBridgeService.UART_SERVICE } == true
            if (!advertisesMesh && !name.startsWith(BleSerialBridgeService.RNODE_NAME_PREFIX) &&
                !advertisesUart) return

            // Posted, so the maps are only ever touched on the main thread.
            handler.post {
                val isNew = found.put(address, name) == null
                if (advertisesMesh) meshFound.add(address)
                if (isNew) {
                    renderDevices()
                    statusLine.text = "Scanning… ${shownDevices().size} found"
                }
            }
        }

        override fun onScanFailed(errorCode: Int) {
            handler.post {
                scanning = false
                scanButton.text = "Scan for radios"
                statusLine.text = "Scan failed (code $errorCode)"
                statusLine.setTextColor(COLOR_WARN)
            }
        }
    }

    private fun save() {
        val newWifiIfname = wifiIfnameField.text.toString().trim()

        // A SETTING ONLY COUNTS AS CHANGED WHEN IT WOULD ACTUALLY TAKE EFFECT.
        // The FM backup toggle is compared through
        // RadioLink.fmBackupEnabled() rather than against the raw checkbox
        // state, because that function already forces false whenever
        // transport == TRANSPORT_FM -- comparing against the raw field would
        // flag a change that setFmBackupEnabled() below would not actually
        // produce (e.g. switching straight from "USB + backup on" to "FM").
        // The tone profile is compared only while FM is going to run, for the
        // same class of reason: picking a placement on a LoRa-only node
        // changes nothing that is carrying traffic. Both traps apply to any
        // per-link setting added here later; see RadioLink.pendingRestart().
        val changed = transport != RadioLink.transport(activity) ||
                chosenAddress != RadioLink.bleAddress(activity) ||
                (fmBackup && transport != RadioLink.TRANSPORT_FM) != RadioLink.fmBackupEnabled(activity) ||
                // Only takes effect through UsbSerialBridgeService's own
                // Python-reconnect hook, so a plain save() with no restart
                // left it stuck until some unrelated later restart happened
                // to apply it (review finding 4c). Compared directly, not
                // "as it would take effect" like the toggles below: an extra
                // restart when it would not have mattered is harmless, unlike
                // the silent no-op this replaces.
                btOffOnCable != RadioLink.btOffOnCable(activity) ||
                wifiEnabled != RadioLink.wifiEnabled(activity) ||
                // Compared as it would take effect (not on FM), the same trap
                // the FM backup toggle documents above.
                ((meshtastic && transport != RadioLink.TRANSPORT_FM) !=
                        RadioLink.isMeshtastic(activity)) ||
                (wifiEnabled && newWifiIfname != RadioLink.wifiIfname(activity)) ||
                (fmInUse() && toneProfile != RadioLink.activeFmToneProfile(activity)) ||
                (fmInUse() && voxCable != RadioLink.activeFmVoxCable(activity)) ||
                (fmInUse() && fmClear != RadioLink.fmClear(activity)) ||
                (fmInUse() && toneProfile == RadioLink.PROFILE_CUSTOM &&
                        customSpec != RadioLink.activeFmCustomSpec(activity))

        if (fmInUse() && toneProfile == RadioLink.PROFILE_CUSTOM && customSpec.isBlank()) {
            Toast.makeText(
                activity,
                "Set up the custom FM settings first, or pick a preset",
                Toast.LENGTH_LONG
            ).show()
            return
        }

        val callsign = callsignField.text.toString().trim().uppercase()
        if (callsign.isNotEmpty() && !CALLSIGN_RE.matches(callsign)) {
            Toast.makeText(
                activity,
                "Callsign must be 3-12 letters/digits (and /), with at least one digit",
                Toast.LENGTH_LONG
            ).show()
            return
        }
        val idMinutes = callsignIntervalField.text.toString().trim().toIntOrNull()
        if (idMinutes == null || idMinutes < RadioLink.CALLSIGN_INTERVAL_MIN_MIN ||
            idMinutes > RadioLink.CALLSIGN_INTERVAL_MAX_MIN) {
            Toast.makeText(
                activity,
                "Station ID interval must be ${RadioLink.CALLSIGN_INTERVAL_MIN_MIN}-" +
                    "${RadioLink.CALLSIGN_INTERVAL_MAX_MIN} minutes",
                Toast.LENGTH_LONG
            ).show()
            return
        }

        if (transport == RadioLink.TRANSPORT_BLE && meshtastic && chosenAddress == null) {
            Toast.makeText(
                activity,
                "Pick the Meshtastic board — scan if it is not listed",
                Toast.LENGTH_LONG
            ).show()
            return
        }
        if (transport == RadioLink.TRANSPORT_BLE && chosenAddress == null) {
            Toast.makeText(
                activity,
                if (found.isEmpty()) "No radio paired yet — scan and pair one first"
                else "Pick which radio to use",
                Toast.LENGTH_LONG
            ).show()
            return
        }

        // Leaving the cable for Bluetooth while the radio's Bluetooth is being
        // held off on the cable: it has to be switched back on now, over the
        // cable, because once it is unplugged nothing can reach it. Judged by
        // the saved setting, which is what the radio was last told.
        //
        // Only reachable at all when the OLD transport was USB: FM never
        // opens a link to the radio (FmAudioBridgeService does not touch the
        // USB serial port), so "on" would always answer "No link to the
        // radio right now" from FM -- broadening this to also cover FM
        // (review finding 4a, first attempt) made a save from FM to
        // Bluetooth impossible rather than catching it up; FM gets a
        // non-blocking warning instead, below.
        //
        // PythonRnsService.call() blocks -- it can wait on the Python
        // interpreter, the radio's tx lock, or a 1 s serial write -- and must
        // never run on the UI thread, which is the thread save() runs on
        // (review finding 5). This is the only blocking call in save(), so it
        // alone moves to a background thread; everything else below
        // continues from its result, on the main thread, in finishSave(). The
        // Save button is disabled for that wait so a second tap cannot start
        // a second attempt and duplicate everything finishSave() does
        // (review finding 5), and the dialog's continued existence is
        // rechecked before touching it -- the screen can be gone by the time
        // a background thread reports back (same class of bug as
        // BluetoothSetup's own alive() check, see review finding 10 there).
        val oldTransport = RadioLink.transport(activity)
        if (transport == RadioLink.TRANSPORT_BLE && !meshtastic &&
            RadioLink.btOffOnCable(activity)) {
            if (oldTransport == RadioLink.TRANSPORT_USB) {
                val saveButton = dialog?.getButton(AlertDialog.BUTTON_POSITIVE)
                saveButton?.isEnabled = false
                Thread {
                    val r = PythonRnsService.call("enable_rnode_bluetooth", "on").orEmpty()
                    Handler(Looper.getMainLooper()).post {
                        if (dialog?.isShowing != true) return@post
                        saveButton?.isEnabled = true
                        if (r.startsWith("Bluetooth switched on")) {
                            finishSave(changed, newWifiIfname, callsign, idMinutes)
                        } else {
                            Toast.makeText(
                                activity,
                                "Plug the radio into the cable and wait for it to show as " +
                                    "connected first. Its Bluetooth is switched off while it " +
                                    "is on the cable, and this has to switch it back on.",
                                Toast.LENGTH_LONG
                            ).show()
                        }
                    }
                }.start()
                return
            } else if (oldTransport == RadioLink.TRANSPORT_FM) {
                Toast.makeText(
                    activity,
                    "The radio's Bluetooth may still be off from running FM-only. " +
                        "If pairing can't find it, plug it into the cable and switch " +
                        "its Bluetooth on first.",
                    Toast.LENGTH_LONG
                ).show()
            }
        }
        finishSave(changed, newWifiIfname, callsign, idMinutes)
    }

    private fun finishSave(
        changed: Boolean, newWifiIfname: String, callsign: String, idMinutes: Int
    ) {
        // Unticking the box on the cable gives the radio its Bluetooth back, so
        // the setting cannot be left stuck off with nothing in the app saying so.
        val wasHeldOff = RadioLink.btOffOnCable(activity)
        RadioLink.setBtOffOnCable(activity, btOffOnCable)
        if (wasHeldOff && !btOffOnCable && transport == RadioLink.TRANSPORT_USB && !meshtastic) {
            Thread { PythonRnsService.call("enable_rnode_bluetooth", "on") }.start()
        }
        RadioLink.setTransport(activity, transport)
        RadioLink.setBleDevice(activity, chosenAddress, chosenName)
        RadioLink.setFmBackupEnabled(activity, fmBackup)
        RadioLink.setRadioFirmware(
            activity,
            if (meshtastic) RadioLink.RADIO_MESHTASTIC else RadioLink.RADIO_RNODE
        )
        RadioLink.setWifiEnabled(activity, wifiEnabled)
        RadioLink.setWifiIfname(activity, newWifiIfname)
        // Saved UNCONDITIONALLY, unlike the restart decision above: the choice
        // is worth remembering even on a node where FM is currently off, so
        // enabling FM later does not silently revert it.
        RadioLink.setFmToneProfile(activity, toneProfile)
        RadioLink.setFmVoxCable(activity, voxCable)
        RadioLink.setFmCustomSpec(activity, customSpec)
        // Read per burst by the audio service, so this one needs no restart.
        RadioLink.setFmSilentLeadInMs(activity, silentLeadInMs)
        // The selected profile is the plan this save is editing. A profile
        // selection only changes the dialog until here, so Cancel changes
        // nothing; Save makes it active and updates its snapshot.
        val selected = selectedProfileName
        if (selected != null) {
            if (selected.isBlank()) {
                RadioLink.setFmActiveRadio(activity, "")
            } else {
                RadioLink.setFmActiveRadio(activity, selected)
                RadioLink.saveCurrentFmRadioProfile(activity, selected)
            }
        } else {
            val activeProfile = RadioLink.fmActiveRadio(activity)
            if (activeProfile.isNotBlank()) {
                RadioLink.saveCurrentFmRadioProfile(activity, activeProfile)
            }
        }
        RadioLink.setFmTxOff(activity, txOff)
        RadioLink.setFmCallsign(activity, callsign)
        RadioLink.setFmClear(activity, fmClear)
        if (fmModem != RadioLink.fmModem(activity)) {
            RadioLink.setFmModem(activity, fmModem)
            // Live: the next burst uses it, no restart (fm_modem_select).
            val mode = fmModem
            Thread { PythonRnsService.call("set_fm_modem", mode) }.start()
        }
        RadioLink.setFmCallsignIntervalMin(activity, idMinutes)
        dialog?.dismiss()
        // Changing the wire under a running bridge means two services fighting
        // over one loopback port and RNS talking to a radio that is no longer
        // there. The restart is not politeness, it is the only coherent way to
        // land the change.
        onSaved(changed)
    }

    private fun dp(value: Int) = (value * activity.resources.displayMetrics.density).toInt()
}

/** Asks for the Bluetooth permissions the picker needs. */
fun Activity.requestBluetoothPermissions(requestCode: Int) {
    ActivityCompat.requestPermissions(this, RadioLinkDialog.requiredPermissions(), requestCode)
}
