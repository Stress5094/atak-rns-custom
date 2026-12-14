package io.github.stress5094.customrnsbridge

/**
 * The settings the search box can find, and what opening each one means.
 *
 * This is a hand-written index rather than a walk of the live view tree. The
 * screens are built in code and rebuilt on every status tick, so their text is
 * not a stable thing to search; and a setting is more than its label -- "PIN",
 * "security" and "approve" are the same place, and a person looking for it may
 * type any of them. Each entry names the words people actually use, the path
 * the screen shows, and one action for the activity to run.
 *
 * Kept free of Android types so the matching can be tested on the desktop.
 * The UI side is SettingsSearchDialog.
 */
object SettingsSearch {
    const val ACTION_NETWORK = "network"
    const val ACTION_RADIO_LINK = "radio_link"
    const val ACTION_COVERAGE_MODEL = "coverage_model"
    const val ACTION_SHARE_QR = "share_qr"
    const val ACTION_SCAN_QR = "scan_qr"
    const val ACTION_PIN = "pin"
    const val ACTION_SERVERS = "servers"
    const val ACTION_HOST = "host"
    const val ACTION_PUSH = "push"
    const val ACTION_SETUP_GUIDE = "setup_guide"
    const val ACTION_SHARE_TAB = "share_tab"
    const val ACTION_TAB = "tab"
    const val ACTION_GOTO = "goto"

    data class Hit(
        val id: String,
        val title: String,
        /** Where the setting lives, in the words the screen uses. */
        val where: String,
        val summary: String,
        /** Extra words that are not necessarily on screen. */
        val keywords: String,
        val action: String,
        /** Tab index for ACTION_TAB, or a target key for ACTION_GOTO. */
        val target: String = "",
    )

    /**
     * Results for [query]. Every word must appear somewhere in the entry, so
     * "lora freq" narrows rather than broadens. A title match ranks above a
     * keyword-only match, and the shorter of two equal titles comes first.
     */
    fun search(query: String): List<Hit> {
        val q = query.trim().lowercase()
        if (q.isEmpty()) return entries
        val words = q.split(Regex("\\s+")).filter { it.isNotEmpty() }
        return entries.mapNotNull { hit ->
            val title = hit.title.lowercase()
            val where = hit.where.lowercase()
            val summary = hit.summary.lowercase()
            val keywords = hit.keywords.lowercase()
            val all = "$title $where $summary $keywords ${hit.id}"
            if (!words.all { all.contains(it) }) return@mapNotNull null

            var score = 0
            if (title == q) score += 200
            if (title.startsWith(q)) score += 100
            if (title.contains(q)) score += 60
            if (words.all { title.contains(it) }) score += 40
            if (where.contains(q)) score += 20
            if (keywords.contains(q)) score += 10
            Scored(score - title.length, hit)
        }.sortedWith(compareByDescending<Scored> { it.score }.thenBy { it.hit.title })
            .map { it.hit }
    }

    private data class Scored(val score: Int, val hit: Hit)

    val entries: List<Hit> = listOf(
        // -- Status -> Network settings -----------------------------------
        Hit(
            "network.settings", "Network settings", "Home → Type the key",
            "Passphrase, LoRa preset, frequency and transmit power.",
            "network settings radio lora", ACTION_NETWORK,
        ),
        Hit(
            "network.passphrase", "Network passphrase", "Home → Type the key",
            "The shared key every phone on the mesh must match.",
            "passphrase pass phrase network key password secret encryption " +
                "change new generate", ACTION_NETWORK,
        ),
        Hit(
            "network.lora_preset", "LoRa preset", "Home → Type the key",
            "Spreading factor, bandwidth and coding rate; every phone must match.",
            "lora preset spreading factor bandwidth coding rate sf bw cr " +
                "data rate channel", ACTION_NETWORK,
        ),
        Hit(
            "network.lora_frequency", "LoRa frequency", "Home → Type the key",
            "The frequency in MHz, such as 915.000. It must be legal where you are.",
            "lora frequency freq mhz band 915 868 433 radio channel", ACTION_NETWORK,
        ),
        Hit(
            "network.lora_power", "LoRa transmit power", "Home → Type the key",
            "Transmit power in dBm, up to the radio's maximum.",
            "lora transmit power tx dbm watts output", ACTION_NETWORK,
        ),
        Hit(
            "network.lora_raw_tx", "Send LoRa without the Reticulum header",
            "Home → Type the key",
            "Saves 19 bytes a packet. Only once every phone and tracker is updated.",
            "lora raw header reticulum rns bytes airtime smaller packets", ACTION_NETWORK,
        ),

        // -- Status -> Radio link -----------------------------------------
        Hit(
            "radio.link", "Radio link", "Status → Radio link",
            "Choose the radio, USB or Bluetooth, FM backup and the WiFi link.",
            "radio link connection usb cable bluetooth ble serial rnode " +
                "meshtastic fm audio backup wifi mesh", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.usb", "USB radio connection", "Status → Radio link",
            "Use the RNode over a USB cable.",
            "usb cable serial otg radio connection", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.bluetooth", "Bluetooth radio connection", "Status → Radio link",
            "Pair and use an RNode over Bluetooth.",
            "bluetooth ble pair pairing radio connection wireless", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.fm_backup", "FM automatic backup", "Status → Radio link",
            "Keep an FM handheld as a backup link when LoRa fails.",
            "fm backup automatic failover handheld audio", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.callsign", "FM station ID (callsign)", "Status → Radio link",
            "Morse station identification for licensed FM operation.",
            "callsign station id morse licence license transmit identify", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.fm_clear", "Send FM unencrypted", "Status → Radio link",
            "Send FM traffic as plain text; LoRa stays encrypted.",
            "fm unencrypted clear plain text encryption secure", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.vox", "VOX cable", "Status → Radio link",
            "A cable with no PTT pin keys the radio by voice.",
            "vox ptt cable keying voice", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.screen", "Radio screen", "Status → Radio link",
            "Show this node on the RNode's screen, or give the screen back.",
            "radio screen display node id identify blink led", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.identify", "Identify the radio", "Status → Radio link",
            "Flash the light on the radio this phone is using.",
            "identify find radio blink led which radio multiple", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.meshtastic", "Meshtastic board", "Status → Radio link",
            "Use a Meshtastic board as the LoRa radio.",
            "meshtastic board rak tracker firmware lora", ACTION_RADIO_LINK,
        ),
        Hit(
            "radio.wifi", "WiFi mesh link", "Status → Radio link",
            "Use a WiFi mesh as an additional link.",
            "wifi mesh interface wlan autointerface additional link", ACTION_RADIO_LINK,
        ),

        // -- Status -> sharing ---------------------------------------------
        Hit(
            "status.share_qr", "Share settings (QR)", "Status → Share settings",
            "Show this phone's radio settings as a QR code.",
            "share settings qr code show export team", ACTION_SHARE_QR,
        ),
        Hit(
            "status.scan_qr", "Scan settings (QR)", "Status → Scan QR",
            "Take radio settings from another phone's QR code.",
            "scan qr code import receive settings team", ACTION_SCAN_QR,
        ),

        // -- Network -> Coverage ------------------------------------------
        Hit(
            "network.mesh", "Mesh view", "Network → Mesh",
            "See what this node hears and how it is linked.",
            "mesh view nodes links diagram network peers", ACTION_TAB, "2",
        ),
        Hit(
            "network.coverage", "Coverage map", "Network → Coverage",
            "How far the radio reaches from a point.",
            "coverage map range network reach", ACTION_TAB, "3",
        ),
        Hit(
            "coverage.model", "Coverage model", "Network → Coverage → Model",
            "FM frequency and power, and the transmit antenna height.",
            "coverage model range map fm frequency power antenna height",
            ACTION_COVERAGE_MODEL,
        ),
        Hit(
            "coverage.fm_mhz", "FM coverage frequency", "Network → Coverage → Model",
            "The FM frequency the range model uses.",
            "fm frequency freq mhz vhf uhf coverage", ACTION_COVERAGE_MODEL,
        ),
        Hit(
            "coverage.fm_power", "FM coverage power", "Network → Coverage → Model",
            "FM transmit power in watts for the model.",
            "fm power watts coverage", ACTION_COVERAGE_MODEL,
        ),
        Hit(
            "coverage.height", "Antenna height", "Network → Coverage → Model",
            "How high the transmitter is, in metres.",
            "antenna height meters metres tx coverage", ACTION_COVERAGE_MODEL,
        ),
        Hit(
            "coverage.radio", "Coverage radio", "Network → Coverage",
            "Draw the range for LoRa or FM.",
            "coverage radio lora fm picker model", ACTION_GOTO, "coverage_radio",
        ),
        Hit(
            "coverage.satellite", "Coverage map view", "Network → Coverage",
            "Switch between satellite and streets.",
            "coverage map satellite streets view imagery", ACTION_GOTO, "coverage_satellite",
        ),
        Hit(
            "coverage.peers", "Show other nodes' coverage", "Network → Coverage",
            "Overlay the range other nodes report.",
            "coverage peers other nodes show overlay", ACTION_GOTO, "coverage_peers",
        ),
        Hit(
            "coverage.download", "Download an area for offline use", "Network → Coverage",
            "Save map tiles for an area with no signal.",
            "coverage download offline map area tiles", ACTION_GOTO, "coverage_download",
        ),
        Hit(
            "coverage.location", "Coverage at my location", "Network → Coverage",
            "Recompute from this phone's GPS fix.",
            "coverage my location gps recompute here", ACTION_GOTO, "coverage_location",
        ),

        // -- Share ---------------------------------------------------------
        Hit(
            "share.pin", "PIN and trusted hosts", "Share → Security",
            "Change the settings PIN or stop trusting a host.",
            "pin password trusted hosts security settings approval accept",
            ACTION_PIN,
        ),
        Hit(
            "share.passphrase_network", "Accept the passphrase over the network",
            "Share → Security",
            "Allow a trusted host to send the network passphrase.",
            "passphrase network accept security allow", ACTION_PIN,
        ),
        Hit(
            "share.servers", "Settings servers", "Share → Settings servers and phones",
            "Add a server by code or address, or remove one.",
            "server settings address code connect host remove", ACTION_SERVERS,
        ),
        Hit(
            "share.host", "Host settings on this WiFi", "Share → Send settings to nearby phones",
            "Send this phone's settings to the team.",
            "host hosting share push settings roster wifi hotspot", ACTION_HOST,
        ),
        Hit(
            "share.push", "Push settings to phones", "Share → Send settings to nearby phones",
            "Send LoRa, FM, coverage and optionally the passphrase.",
            "push send share settings phones roster", ACTION_PUSH,
        ),
        Hit(
            "share.listen", "Listen for settings hosts", "Share tab → Receiving",
            "Find other phones sharing settings on this WiFi.",
            "listen receive find hosts wifi settings", ACTION_SHARE_TAB,
        ),
        Hit(
            "share.undo", "Undo the last shared change", "Share tab → Receiving",
            "Put back the settings this phone had before a shared change.",
            "undo revert shared change", ACTION_SHARE_TAB,
        ),

        // -- Advanced -------------------------------------------------------
        Hit(
            "advanced.setup_guide", "Setup guide", "More → Radio and team",
            "Permissions, the radio link and ATAK in one place.",
            "setup guide onboarding permissions radio atak", ACTION_SETUP_GUIDE,
        ),
        Hit(
            "advanced.advanced_features", "Advanced features", "Advanced",
            "Show link forcing, WiFi mesh and FM tone settings.",
            "advanced features developer expert unlock", ACTION_GOTO,
            "adv_advanced_features",
        ),
        Hit(
            "advanced.status_details", "Detailed status", "More → Expert mode → Display",
            "Show the full radio and channel lines on Status.",
            "detailed status diagnostics radio channel lines verbose",
            ACTION_GOTO, "adv_status_details",
        ),
        Hit(
            "advanced.share_tab", "Share tab (Expert mode)", "More → Expert mode",
            "Expert mode adds the Share tab to the bottom bar.",
            "share tab show hide navigation bar expert advanced", ACTION_GOTO, "adv_advanced_features",
        ),
        Hit(
            "advanced.tracker_setup", "Tracker name and key (Expert mode)", "More → Expert mode",
            "Expert mode adds the Tracker tab for naming a tracker and setting its mesh key.",
            "tracker name rename callsign key provision tab board expert advanced", ACTION_GOTO,
            "adv_advanced_features",
        ),
        Hit(
            "advanced.auto_erase", "Auto-erase", "More → Privacy",
            "Erase every setting and key after a time, or after silence.",
            "auto erase wipe security deadman silence timer lost phone",
            ACTION_GOTO, "adv_auto_erase",
        ),
        Hit(
            "advanced.link_override", "Force a link", "More → Expert mode → Link",
            "Suspend automatic failover and use LoRa, FM or WiFi.",
            "force link override failover lora fm wifi auto", ACTION_GOTO, "adv_link",
        ),
        Hit(
            "advanced.log", "Log recording", "More → Expert mode → Log",
            "Start, stop or export the bridge log.",
            "log recording export file diagnostics save", ACTION_GOTO, "adv_log",
        ),
        Hit(
            "advanced.diagnostics", "Survey and range test", "More → Expert mode → Link diagnostics",
            "Run coverage and distance checks over the live mesh.",
            "survey range test diagnostics distance coverage", ACTION_GOTO,
            "adv_diagnostics",
        ),
        Hit(
            "advanced.bridge", "Restart bridge", "More → Expert mode → Bridge",
            "Stop the radio, ATAK connection and mesh, then start again.",
            "restart bridge reboot reload", ACTION_GOTO, "adv_bridge",
        ),
        Hit(
            "advanced.build", "Build and protocol version", "Status tab",
            "The build stamp and protocol version this phone is running.",
            "build version protocol stamp about update", ACTION_TAB, "0",
        ),
    )
}
