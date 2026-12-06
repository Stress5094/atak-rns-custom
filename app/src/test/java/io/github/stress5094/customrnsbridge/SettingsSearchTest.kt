package io.github.stress5094.customrnsbridge

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SettingsSearchTest {
    @Test
    fun an_empty_query_lists_every_setting() {
        assertEquals(SettingsSearch.entries.size, SettingsSearch.search("").size)
        assertEquals(SettingsSearch.entries.size, SettingsSearch.search("   ").size)
    }

    @Test
    fun a_title_match_ranks_above_a_keyword_only_match() {
        val hits = SettingsSearch.search("frequency")
        assertTrue(hits.isNotEmpty())
        assertTrue(hits.any { it.id == "network.lora_frequency" })
        assertTrue(hits.any { it.id == "coverage.fm_mhz" })
        assertEquals("network.lora_frequency", hits.first().id)
    }

    @Test
    fun every_word_must_match_so_a_second_word_narrows() {
        val all = SettingsSearch.search("frequency")
        val narrowed = SettingsSearch.search("lora frequency")
        assertTrue(narrowed.size < all.size)
        assertTrue(narrowed.all { it.title.lowercase().contains("lora") ||
            it.keywords.lowercase().contains("lora") })
    }

    @Test
    fun words_people_use_for_a_setting_find_it() {
        for ((query, id) in listOf(
            "password" to "network.passphrase",
            "network key" to "network.passphrase",
            "pin" to "share.pin",
            "bluetooth" to "radio.bluetooth",
            "usb" to "radio.usb",
            "wipe" to "advanced.auto_erase",
            "offline map" to "coverage.download",
            "morse" to "radio.callsign",
            "server" to "share.servers",
            "spreading factor" to "network.lora_preset",
        )) {
            assertTrue("$query should find $id: ${SettingsSearch.search(query).map { it.id }}",
                SettingsSearch.search(query).any { it.id == id })
        }
    }

    @Test
    fun a_query_that_matches_nothing_returns_nothing() {
        assertTrue(SettingsSearch.search("qwertyuiop").isEmpty())
    }

    @Test
    fun every_result_has_a_known_action_and_a_unique_id() {
        val actions = setOf(
            SettingsSearch.ACTION_NETWORK,
            SettingsSearch.ACTION_RADIO_LINK,
            SettingsSearch.ACTION_COVERAGE_MODEL,
            SettingsSearch.ACTION_SHARE_QR,
            SettingsSearch.ACTION_SCAN_QR,
            SettingsSearch.ACTION_PIN,
            SettingsSearch.ACTION_SERVERS,
            SettingsSearch.ACTION_HOST,
            SettingsSearch.ACTION_PUSH,
            SettingsSearch.ACTION_SETUP_GUIDE,
            SettingsSearch.ACTION_SHARE_TAB,
            SettingsSearch.ACTION_TAB,
            SettingsSearch.ACTION_GOTO,
        )
        assertEquals(SettingsSearch.entries.size, SettingsSearch.entries.map { it.id }.toSet().size)
        for (hit in SettingsSearch.entries) {
            assertTrue(hit.id, hit.action in actions)
            if (hit.action == SettingsSearch.ACTION_TAB) {
                assertTrue("${hit.id} tab", hit.target.toIntOrNull() in 0..5)
            }
            if (hit.action == SettingsSearch.ACTION_GOTO) {
                assertFalse("${hit.id} target", hit.target.isBlank())
            }
        }
    }
}
