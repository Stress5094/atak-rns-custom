package io.github.stress5094.customrnsbridge

import android.content.Context
import android.content.res.ColorStateList
import android.widget.TextView
import androidx.core.content.ContextCompat
import androidx.core.widget.TextViewCompat
import com.google.android.material.button.MaterialButton
import com.google.android.material.color.MaterialColors

/**
 * Material 3 pieces for screens built in code, so every screen makes them the
 * same way (Google's guidelines, operator 2026-10-22).
 *
 * BUTTON EMPHASIS, highest to lowest, one rule for the whole app:
 *   filled   the action a screen exists for (Save, Accept, Push) -- one per view
 *   tonal    a frequent action that is not the main one
 *   outlined everything else that does something
 *   text     low-priority or "more" actions
 *   danger   destroys or interrupts (Restart, Quit, Reset): outlined, in the
 *            error colour
 * Labels in sentence case; Material 3 buttons are not all caps.
 *
 * TEXT uses Material's type scale (textAppearance*), never under 12 sp, and
 * colours from the theme, so the dark theme and the 4.5:1 contrast rule hold
 * without each screen checking.
 */
object Ui {
    /**
     * A USB-supplied name, safe to put on screen.
     *
     * MEASURED on the OnePlus, 2026-11-28: the Espressif USB-Serial/JTAG
     * peripheral on the tracker boards reports NUL-TERMINATED string
     * descriptors -- manufacturer "Espressif\u0000", product
     * "USB JTAG/serial debug unit\u0000". dumpsys renders the 0x00 as
     * nothing, so it reads as a harmless trailing space, and it goes
     * unnoticed until something tries to serialise it: 0x00 is not a legal
     * XML character, so `uiautomator dump` dies in
     * KXmlSerializer.writeEscaped on ANY screen showing that name. That took
     * out both the system's USB permission dialog and this app's Flash tab,
     * which is to say it took out the project's own way of driving the UI --
     * text dumps -- for exactly the feature being tested.
     *
     * Nothing can be done about the system dialog from here. What can be done
     * is to stop putting raw descriptor bytes on our own screens: strip every
     * control character, collapse the whitespace that hid the problem, and
     * fall back to a readable placeholder rather than an empty label.
     */
    fun usbName(raw: String?, fallback: String = "USB device"): String {
        val cleaned = (raw ?: "")
            .filter { it.code >= 0x20 && it.code != 0x7F }
            .trim()
            .replace(Regex("\\s+"), " ")
        return cleaned.ifEmpty { fallback }
    }

    /**
     * The short id an RNode advertises after "RNode " ("RNode 7CD4" -> "7CD4").
     *
     * With several RNodes on a table the name alone is easy to miss, and
     * "RNode " is the same on every one of them. Showing the id separately
     * makes the radio the operator is holding easy to match to the row.
     * Null for a name that is not an RNode.
     */
    fun rnodeNodeId(name: String?): String? {
        val clean = usbName(name, "")
        if (!clean.startsWith(BleSerialBridgeService.RNODE_NAME_PREFIX)) return null
        return clean.removePrefix(BleSerialBridgeService.RNODE_NAME_PREFIX)
            .trim().ifEmpty { null }
    }

    fun attr(c: Context, attr: Int, fallback: Int = 0xFF000000.toInt()) =
        MaterialColors.getColor(c, attr, fallback)

    fun onSurface(c: Context) = attr(c, com.google.android.material.R.attr.colorOnSurface)
    fun onSurfaceVariant(c: Context) = attr(c, com.google.android.material.R.attr.colorOnSurfaceVariant)
    fun error(c: Context) = attr(c, androidx.appcompat.R.attr.colorError)
    fun res(c: Context, id: Int) = ContextCompat.getColor(c, id)

    fun filled(c: Context, label: String) = MaterialButton(c).apply { text = label }

    fun tonal(c: Context, label: String) =
        MaterialButton(c, null, R.attr.tonalButtonStyle).apply { text = label }

    fun outlined(c: Context, label: String) =
        MaterialButton(c, null, com.google.android.material.R.attr.materialButtonOutlinedStyle)
            .apply { text = label }

    fun textButton(c: Context, label: String) =
        MaterialButton(c, null, com.google.android.material.R.attr.borderlessButtonStyle)
            .apply { text = label }

    fun danger(c: Context, label: String) = outlined(c, label).apply {
        val e = error(c)
        setTextColor(e)
        strokeColor = ColorStateList.valueOf(e)
    }

    /** Material type scale roles, as used here. */
    enum class Type(val style: Int) {
        TITLE_LARGE(com.google.android.material.R.style.TextAppearance_Material3_TitleLarge),
        TITLE_MEDIUM(com.google.android.material.R.style.TextAppearance_Material3_TitleMedium),
        TITLE_SMALL(com.google.android.material.R.style.TextAppearance_Material3_TitleSmall),
        BODY_LARGE(com.google.android.material.R.style.TextAppearance_Material3_BodyLarge),
        BODY_MEDIUM(com.google.android.material.R.style.TextAppearance_Material3_BodyMedium),
        BODY_SMALL(com.google.android.material.R.style.TextAppearance_Material3_BodySmall),
        LABEL_LARGE(com.google.android.material.R.style.TextAppearance_Material3_LabelLarge),
        LABEL_MEDIUM(com.google.android.material.R.style.TextAppearance_Material3_LabelMedium),
    }

    /** Apply a type role; the colour stays the theme's unless given. */
    fun style(t: TextView, type: Type, color: Int? = null): TextView {
        TextViewCompat.setTextAppearance(t, type.style)
        t.setTextColor(color ?: onSurface(t.context))
        return t
    }

    /** A section heading: Title small, sentence case, in the primary colour. */
    fun heading(t: TextView) = style(t, Type.TITLE_SMALL,
        attr(t.context, androidx.appcompat.R.attr.colorPrimary))
}
