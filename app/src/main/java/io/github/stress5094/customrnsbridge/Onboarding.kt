package io.github.stress5094.customrnsbridge

import android.Manifest
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.Settings

/**
 * The first-run guide's decisions, kept out of the Activity so they can be
 * tested without an Android runtime.
 *
 * The app already asks for a permission at the moment it is needed (the radio
 * picker asks for Bluetooth, the FM link asks for the microphone, the Coverage
 * tab asks for location). That is correct for a running app, but it is how a
 * first run goes wrong: the first thing a new operator meets is a system
 * dialog with no context, and a refusal leaves a screen that cannot explain
 * why it is empty. The guide asks once, in order, with the reason on screen.
 */
object Onboarding {
    const val GROUP_NOTIFICATIONS = "notifications"
    const val GROUP_BLUETOOTH = "bluetooth"
    const val GROUP_MICROPHONE = "microphone"
    const val GROUP_LOCATION = "location"

    private const val PREFS = "onboarding"
    private const val KEY_DONE = "done_v1"
    private const val KEY_ASKED = "asked_"
    private const val KEY_STARTED = "started_v1"
    private const val KEY_DENIALS = "denials_"
    private const val KEY_BLOCKED = "blocked_"

    /**
     * One permission request on the guide's page.
     *
     * [neededFor] is the honest scope: "For Bluetooth", "Optional · FM",
     * never a bare "Required" for something the USB-only path does not use.
     */
    data class Item(
        val id: String,
        val title: String,
        val why: String,
        val neededFor: String,
        val permissions: List<String>,
    )

    /**
     * What to ask for on this phone.
     *
     * The Bluetooth group is the only one whose permission changes with the
     * SDK: before Android 12 a BLE scan counted as location, so FINE_LOCATION
     * is the capability and it also serves the Coverage map. Requesting a
     * location item as well on those phones would put the same permission on
     * screen twice.
     */
    fun plan(sdk: Int, fm: Boolean = true, coverage: Boolean = true): List<Item> {
        val items = mutableListOf<Item>()
        if (sdk >= 33) {
            items += Item(
                GROUP_NOTIFICATIONS,
                "Notifications",
                "Lets the bridge keep its background service visible, and tells " +
                    "you when another phone offers settings.",
                "Recommended",
                listOf(Manifest.permission.POST_NOTIFICATIONS),
            )
        }
        if (sdk >= 31) {
            items += Item(
                GROUP_BLUETOOTH,
                "Nearby devices",
                "Finds and connects an RNode over Bluetooth. A USB cable does not " +
                    "need this.",
                "For Bluetooth",
                listOf(Manifest.permission.BLUETOOTH_SCAN,
                       Manifest.permission.BLUETOOTH_CONNECT),
            )
        } else {
            items += Item(
                GROUP_BLUETOOTH,
                "Location for Bluetooth",
                "Android before 12 treats a Bluetooth scan as location, and " +
                    "returns nothing without it. It also lets the Coverage map work.",
                "For Bluetooth",
                listOf(Manifest.permission.ACCESS_FINE_LOCATION),
            )
        }
        if (fm) {
            items += Item(
                GROUP_MICROPHONE,
                "Audio for the radio",
                "Lets the FM backup link hear the handheld through the USB sound " +
                    "card, and lets the audio bench check the cable. The LoRa " +
                    "radio itself does not need it.",
                "For the radio",
                listOf(Manifest.permission.RECORD_AUDIO),
            )
        }
        if (coverage && sdk >= 31) {
            items += Item(
                GROUP_LOCATION,
                "Location",
                "Lets the Coverage map plot range from this phone's position. It " +
                    "is on by default once allowed; the radio link does not use it.",
                "For the Coverage map",
                listOf(Manifest.permission.ACCESS_FINE_LOCATION,
                       Manifest.permission.ACCESS_COARSE_LOCATION),
            )
        }
        return items
    }

    /**
     * True for a genuinely new install.
     *
     * An install that has already chosen a radio is not interrupted: it is
     * upgraded, not onboarded, and its existing permissions and link are
     * already proven. The flag is remembered so the decision is made once.
     */
    fun shouldShow(context: Context): Boolean {
        val prefs = prefs(context)
        if (prefs.getBoolean(KEY_DONE, false)) return false
        // A guide that was started and left (Back, or the app killed) is not
        // an upgraded install, even if its cable-pairing path stored a
        // transport on the way: show it again (review finding 20).
        if (prefs.getBoolean(KEY_STARTED, false)) return true
        if (RadioLink.hasStoredChoice(context)) {
            prefs.edit().putBoolean(KEY_DONE, true).apply()
            return false
        }
        return true
    }

    fun markDone(context: Context) {
        prefs(context).edit().putBoolean(KEY_DONE, true).remove(KEY_STARTED).apply()
    }

    /** The guide is on screen and has not been finished or skipped. */
    fun markStarted(context: Context) {
        prefs(context).edit().putBoolean(KEY_STARTED, true).apply()
    }

    /**
     * Record the outcome of one request for [group], for the Blocked label.
     *
     * Android gives no direct "permanently denied" answer. The one reliable
     * sign is a refusal with no rationale AFTER an earlier refusal: the first
     * refusal turns the rationale on, and only "don't ask again" (or a second
     * refusal on Android 11+) turns it back off. A first request that comes
     * back refused with no rationale is a dismissed dialog, not a block --
     * calling that "Blocked" was review finding 22.
     */
    fun noteRequestResult(context: Context, group: String, anyGranted: Boolean,
                          rationale: Boolean) {
        val p = prefs(context)
        val e = p.edit()
        if (anyGranted) {
            e.remove(KEY_DENIALS + group).remove(KEY_BLOCKED + group)
        } else {
            val denials = p.getInt(KEY_DENIALS + group, 0)
            if (blockedAfter(denials, anyGranted, rationale)) e.putBoolean(KEY_BLOCKED + group, true)
            e.putInt(KEY_DENIALS + group, denials + 1)
        }
        e.apply()
    }

    /** The rule above as a pure function: refused, no rationale, and at least
     *  one refusal before this one. */
    fun blockedAfter(denialsBefore: Int, anyGranted: Boolean, rationale: Boolean): Boolean =
        !anyGranted && !rationale && denialsBefore >= 1

    fun isBlocked(context: Context, group: String): Boolean =
        prefs(context).getBoolean(KEY_BLOCKED + group, false)

    /** Remember that Android has actually shown this request once. After a
     *  second refusal the system stops showing it, and the row must say
     *  "Blocked" rather than offering a button that does nothing. */
    fun markAsked(context: Context, group: String) {
        prefs(context).edit().putBoolean(KEY_ASKED + group, true).apply()
    }

    fun wasAsked(context: Context, group: String): Boolean =
        prefs(context).getBoolean(KEY_ASKED + group, false)

    /** The only way out of a permanent refusal. */
    fun openAppSettings(context: Context) {
        context.startActivity(Intent(
            Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
            Uri.fromParts("package", context.packageName, null),
        ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    }

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
}
