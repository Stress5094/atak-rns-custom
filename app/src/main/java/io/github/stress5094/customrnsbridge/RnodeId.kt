package io.github.stress5094.customrnsbridge

import android.content.Context
import android.hardware.usb.UsbManager
import java.security.MessageDigest

/**
 * Which RNode is on the USB cable, named the way it will be named over
 * Bluetooth.
 *
 * Switching a radio from the cable to Bluetooth means picking it out of a list
 * of every RNode in range, and with two boards on a bench the strongest one is
 * not always the one in the phone: on 2026-12-10 the stronger of two was a
 * tracker on a laptop. The firmware advertises "RNode XXXX", where XXXX is the
 * last two bytes of the MD5 of its Bluetooth address (Bluetooth.h), and an
 * ESP32-S3 reports its base MAC as the USB serial string; its Bluetooth
 * address is that plus one. So the id can be worked out BEFORE pairing and
 * shown next to the list. Checked against two real boards, whose
 * advertised ids matched the ones computed here.
 *
 * Only for boards whose USB serial is a MAC (the ESP32-S3 native USB ones). A
 * CP2102 board reports a short serial; those return null and the list simply
 * shows no marker.
 */
object RnodeId {
    private const val ESPRESSIF = 0x303A

    /** "02:00:5E:10:00:40" -> "D9F1", or null when [serial] is not a MAC. */
    fun fromUsbSerial(serial: String?): String? {
        val parts = serial?.trim()?.split(":") ?: return null
        if (parts.size != 6) return null
        val bytes = ByteArray(6)
        for (i in 0 until 6) {
            if (parts[i].length != 2) return null
            bytes[i] = (parts[i].toIntOrNull(16) ?: return null).toByte()
        }
        bytes[5] = (bytes[5] + 1).toByte()
        val h = MessageDigest.getInstance("MD5").digest(bytes)
        return "%02X%02X".format(h[14].toInt() and 0xFF, h[15].toInt() and 0xFF)
    }

    /** "RNode D9F1" -> "D9F1", or null when [name] is not that shape. */
    fun fromBleName(name: String?): String? {
        val n = name?.trim() ?: return null
        if (!n.startsWith("RNode ")) return null
        val id = n.removePrefix("RNode ").trim()
        return if (id.length == 4 && id.all { it.isDigit() || it in 'A'..'F' }) id else null
    }

    /** The id of the RNode plugged into this phone, or null if unknown. */
    fun onUsbCable(context: Context): String? = try {
        val usb = context.getSystemService(Context.USB_SERVICE) as UsbManager
        usb.deviceList.values
            .filter { it.vendorId == ESPRESSIF }
            .firstNotNullOfOrNull { fromUsbSerial(it.serialNumber) }
    } catch (e: SecurityException) {
        null            // no permission for this device's serial string
    } catch (e: Exception) {
        null
    }
}
