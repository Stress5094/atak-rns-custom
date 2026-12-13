package io.github.stress5094.customrnsbridge

/**
 * The one-line answer to "is this working", and when it is not, what to do.
 *
 * The Status tab used to answer with three pills, four tiles and a table of
 * FM states in the user guide, and left the reader to work out which of them
 * mattered. This reads the same status and says it in a sentence, leading with
 * the most blocking problem, with a card of steps and buttons that go to the
 * screens that already exist.
 *
 * PURE ON PURPOSE: no Android types, so every case is a unit test and not a
 * thing to reproduce with a radio. MainActivity gathers the inputs and draws
 * the result.
 *
 * ORDER IS THE POINT. A phone with no radio does not also need to be told its
 * team key could not be checked, and a key mismatch is a better explanation
 * of "nobody is readable" than "ATAK is not connected". The first rule that
 * applies wins.
 */
object HomeVerdict {

    enum class Level { GOOD, WARN, BAD, IDLE }

    /** What a fix button does. MainActivity maps each to an existing screen. */
    enum class Action { ALLOW_USB, OPEN_RADIO_LINK, SCAN_TEAM_QR, OPEN_NETWORK_SETTINGS }

    /** How this phone reaches its radio. */
    enum class Link { USB, BLUETOOTH, FM }

    /** What Android says about a USB radio right now. */
    enum class Usb {
        NONE_ATTACHED,
        NEEDS_PERMISSION,
        /** The system's Allow prompt is on screen and waiting. */
        WAITING_FOR_PROMPT,
        READY,
    }

    data class Button(val label: String, val action: Action)

    data class Fix(
        val title: String,
        val steps: List<String>,
        val primary: Button? = null,
        val secondary: Button? = null,
        val hint: String? = null,
    )

    data class Verdict(
        val level: Level,
        val title: String,
        val subtitle: String,
        val fix: Fix? = null,
    )

    data class Inputs(
        val link: Link,
        val usb: Usb = Usb.READY,
        val radioUp: Boolean,
        val atakUp: Boolean,
        val peerCount: Int,
        /** "lora", "fm" or "wifi": the link carrying traffic now. */
        val activeLink: String = "lora",
        /** FM receive state (fm_health.py), when an FM link is built. */
        val fmState: String? = null,
        /** False until the phone has a team key at all. */
        val hasKey: Boolean = true,
        /** Messages are arriving that this phone's key cannot read. */
        val keyMismatch: Boolean = false,
        val keyFingerprint: String = "",
        /** A neighbour speaks an older protocol or radio frame format. */
        val peerNeedsUpdate: Boolean = false,
        /** The cause when this phone has stopped transmitting, else "". */
        val txStopped: String = "",
    )

    fun compute(i: Inputs): Verdict {
        stoppedTransmitting(i)?.let { return it }
        radioProblem(i)?.let { return it }

        if (i.peerNeedsUpdate) {
            return Verdict(
                Level.WARN, "Another node needs updating",
                "A radio nearby uses an older message format and cannot talk to this phone.",
                Fix(
                    "Update that node",
                    listOf("Install the current app, or flash the current firmware, on the " +
                        "node that cannot be heard.")))
        }
        if (!i.hasKey) {
            return Verdict(
                Level.IDLE, "Join a team",
                "This phone has no team key yet, so it cannot read or send anything.",
                Fix(
                    "Get the team's key",
                    listOf("Ask a teammate to open Share settings and show their QR code.",
                        "Scan it, and this phone gets the same key, channel and frequency."),
                    Button("Scan team QR", Action.SCAN_TEAM_QR),
                    Button("Type a passphrase", Action.OPEN_NETWORK_SETTINGS)))
        }
        if (i.keyMismatch) {
            val key = if (i.keyFingerprint.isEmpty()) "" else " (${i.keyFingerprint})"
            return Verdict(
                Level.WARN, "Can't read your team",
                "Radios nearby are sending, but their team key is not this phone's.",
                Fix(
                    "Compare keys with a teammate",
                    listOf("This phone's key is$key. Ask a teammate to read theirs aloud.",
                        "If they differ, join the team again."),
                    Button("Scan team QR", Action.SCAN_TEAM_QR),
                    Button("Type a passphrase", Action.OPEN_NETWORK_SETTINGS)))
        }
        if (!i.atakUp) {
            return Verdict(
                Level.WARN, "ATAK isn't connected",
                "The radio is ready. ATAK has not connected to this app yet.",
                Fix(
                    "Point ATAK at this app",
                    listOf("In ATAK, add a TCP server at 127.0.0.1, port 7103.")))
        }
        if (i.link == Link.FM || i.activeLink == "fm") {
            if (i.fmState == "quiet") {
                return Verdict(
                    Level.IDLE, "Listening",
                    "Nobody has sent anything yet. ATAK is connected.")
            }
        }
        if (i.peerCount == 0) {
            return Verdict(
                Level.IDLE, "Ready",
                "No teammates in range yet. ATAK is connected.")
        }
        val who = if (i.peerCount == 1) "1 teammate" else "${i.peerCount} teammates"
        return Verdict(Level.GOOD, "You're connected", "$who in range. ATAK is connected.")
    }

    private fun stoppedTransmitting(i: Inputs): Verdict? {
        if (i.txStopped.isEmpty()) return null
        val storage = i.txStopped.contains("persist", ignoreCase = true)
        return if (storage) {
            Verdict(
                Level.BAD, "Not sending",
                "This phone could not save its transmit counter, so it has stopped sending to keep messages secure.",
                Fix(
                    "Free up storage",
                    listOf("Free some storage space on this phone.",
                        "Close and reopen this app.")))
        } else {
            Verdict(
                Level.BAD, "Not sending",
                "This phone has used up its transmit counter for this team key, so it has stopped sending. It can still receive.",
                Fix(
                    "Set a new team passphrase",
                    listOf("Open Network settings and tap New passphrase.",
                        "Give the same new passphrase to every phone."),
                    Button("Network settings", Action.OPEN_NETWORK_SETTINGS)))
        }
    }

    private fun radioProblem(i: Inputs): Verdict? {
        // FM carries its own graded health: an FM link is "online" from the
        // moment it is built, so radioUp says nothing about the handheld.
        if (i.activeLink == "fm" && i.fmState != null) {
            return when (i.fmState) {
                "down" -> Verdict(
                    Level.BAD, "No audio",
                    "This phone has no sound card to listen to, so it cannot hear the handheld.",
                    Fix(
                        "Check the cable",
                        listOf("Check the USB sound card is plugged into this phone.",
                            "Unplug and replug it if it is."),
                        Button("Radio link", Action.OPEN_RADIO_LINK)))
                "deaf" -> Verdict(
                    Level.BAD, "Hearing nothing",
                    "No audio is coming in from the handheld.",
                    Fix(
                        "Check the handheld",
                        listOf("Check the handheld is on and its squelch is open.",
                            "Check the cable between the handheld and the sound card.")))
                "garbled" -> Verdict(
                    Level.WARN, "Signal is garbled",
                    "Signal is arriving but is not decoding.",
                    Fix(
                        "Adjust the volume",
                        listOf("Turn the handheld's volume knob as the level readout below says.")))
                else -> null
            }
        }
        if (i.radioUp) return null

        return when (i.link) {
            Link.USB -> when (i.usb) {
                Usb.NEEDS_PERMISSION -> Verdict(
                    Level.BAD, "Radio needs USB access",
                    "The radio is plugged in, but Android has not been told to let this app use it.",
                    Fix(
                        "Allow USB access",
                        listOf("Tap Allow USB access, then Allow in the Android prompt.",
                            "Tick \"Always open\" so it reconnects by itself."),
                        Button("Allow USB access", Action.ALLOW_USB)))
                Usb.WAITING_FOR_PROMPT -> Verdict(
                    Level.BAD, "Waiting for you to allow USB",
                    "Android is asking whether this app may use the radio.",
                    Fix(
                        "Answer the Android prompt",
                        listOf("Tap Allow in the prompt on screen.",
                            "Tick \"Always open\" so it does not ask again.")))
                Usb.NONE_ATTACHED -> Verdict(
                    Level.BAD, "Not connected",
                    "No radio found. Messages can't leave this phone.",
                    Fix(
                        "Connect your radio",
                        listOf("Plug the RNode into this phone with a USB data cable.",
                            "When Android asks, tap Allow."),
                        secondary = Button("Use Bluetooth instead", Action.OPEN_RADIO_LINK),
                        hint = "A charge-only cable will not work."))
                Usb.READY -> Verdict(
                    Level.BAD, "Radio not answering",
                    "The radio is plugged in and allowed, but it is not replying.",
                    Fix(
                        "Restart the connection",
                        listOf("Unplug the radio and plug it back in.",
                            "If it still does not answer, check it has RNode or Meshtastic firmware."),
                        Button("Radio link", Action.OPEN_RADIO_LINK)))
            }
            Link.BLUETOOTH -> Verdict(
                Level.BAD, "Not connected",
                "The radio is not answering over Bluetooth. Messages can't leave this phone.",
                Fix(
                    "Reconnect the radio",
                    listOf("Check the radio is on and within a few metres.",
                        "If you have paired a different radio, choose it in Radio link."),
                    Button("Radio link", Action.OPEN_RADIO_LINK)))
            Link.FM -> null
        }
    }
}
