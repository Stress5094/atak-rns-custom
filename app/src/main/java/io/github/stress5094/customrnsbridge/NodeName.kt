package io.github.stress5094.customrnsbridge

import android.content.Context
import android.os.Build

/**
 * The name this phone gives itself.
 *
 * It starts as the phone's own make and model, and the person can change it
 * during setup and later. Teammates see it with the node id after it ("Alex
 * Pixel · a1b2c3"); that is added where names are shown (node_names.py), never
 * stored here, so a renamed phone and a phone that takes a new id both stay
 * right.
 *
 * Python cleans whatever is stored (node_names.clean) and cuts it to what a
 * beacon can carry, so the Kotlin side only has to keep what was typed.
 */
object NodeName {

    /** What a beacon carries (node_names.MAX_NAME_BYTES). The field takes no
     *  more characters than this, so the name typed is the name seen. */
    const val MAX_CHARS = 16

    /** The phone's own name from its make and model: "Google Pixel 7",
     *  "OnePlus KB2003". Pure, so it is a unit test. */
    fun defaultFor(manufacturer: String?, model: String?): String {
        val maker = manufacturer.orEmpty().trim()
        val mdl = model.orEmpty().trim()
        val name = when {
            mdl.isEmpty() -> maker
            maker.isEmpty() -> mdl
            mdl.startsWith(maker, ignoreCase = true) -> mdl
            else -> "$maker $mdl"
        }
        return name.replaceFirstChar { it.uppercase() }.ifEmpty { "Android" }
    }

    fun deviceDefault(): String = defaultFor(Build.MANUFACTURER, Build.MODEL)

    /** The name in use: the one the person chose, else the phone's own. */
    fun effective(context: Context): String =
        RadioLink.chosenNodeName(context) ?: deviceDefault()

    /**
     * Keep what the person typed. A blank box, or the phone's own name typed
     * out again, means "use the phone's name", so a later change to the
     * default still applies.
     */
    fun save(context: Context, typed: String) {
        val t = typed.trim()
        RadioLink.setChosenNodeName(
            context, if (t.isEmpty() || t == deviceDefault()) null else t)
    }

    /** Hand the current name to the running bridge so the next beacon and the
     *  status line use it. Blocking: call it off the main thread. */
    fun applyToBridge(context: Context) {
        PythonRnsService.call("set_node_name", effective(context))
    }

    /** What teammates will see for this name and id, via the same rule
     *  everything else uses; a plain join if Python is not up yet. */
    fun preview(name: String, nodeId: String): String =
        PythonRnsService.callModule("node_names", "phone_label", name, nodeId)
            ?: if (nodeId.isEmpty()) name else "$name · $nodeId"
}
