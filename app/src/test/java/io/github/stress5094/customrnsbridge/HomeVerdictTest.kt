package io.github.stress5094.customrnsbridge

import io.github.stress5094.customrnsbridge.HomeVerdict.Action
import io.github.stress5094.customrnsbridge.HomeVerdict.Inputs
import io.github.stress5094.customrnsbridge.HomeVerdict.Level
import io.github.stress5094.customrnsbridge.HomeVerdict.Link
import io.github.stress5094.customrnsbridge.HomeVerdict.Usb
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HomeVerdictTest {

    /** A phone that is working: USB radio up, ATAK attached, three peers. */
    private fun good(
        link: Link = Link.USB,
        usb: Usb = Usb.READY,
        radioUp: Boolean = true,
        atakUp: Boolean = true,
        peers: Int = 3,
        activeLink: String = "lora",
        fmState: String? = null,
        hasKey: Boolean = true,
        mismatch: Boolean = false,
        update: Boolean = false,
        txStopped: String = "",
    ) = Inputs(
        link = link, usb = usb, radioUp = radioUp, atakUp = atakUp,
        peerCount = peers, activeLink = activeLink, fmState = fmState,
        hasKey = hasKey, keyMismatch = mismatch, keyFingerprint = "63f9",
        peerNeedsUpdate = update, txStopped = txStopped)

    private fun actions(v: HomeVerdict.Verdict) =
        listOfNotNull(v.fix?.primary?.action, v.fix?.secondary?.action)

    // -- the good and idle states -------------------------------------------

    @Test fun aWorkingPhoneSaysSoAndOffersNothingToFix() {
        val v = HomeVerdict.compute(good())
        assertEquals(Level.GOOD, v.level)
        assertEquals("You're connected", v.title)
        assertTrue(v.subtitle.startsWith("3 teammates"))
        assertNull(v.fix)
    }

    @Test fun oneTeammateIsSingular() {
        assertTrue(HomeVerdict.compute(good(peers = 1)).subtitle.startsWith("1 teammate in range"))
    }

    @Test fun aloneIsReadyNotAFault() {
        val v = HomeVerdict.compute(good(peers = 0))
        assertEquals(Level.IDLE, v.level)
        assertEquals("Ready", v.title)
        assertNull(v.fix)
    }

    // -- the radio -----------------------------------------------------------

    @Test fun noUsbRadioAttachedIsTheNoRadioCard() {
        val v = HomeVerdict.compute(good(radioUp = false, usb = Usb.NONE_ATTACHED))
        assertEquals(Level.BAD, v.level)
        assertEquals("Not connected", v.title)
        assertEquals(listOf(Action.OPEN_RADIO_LINK), actions(v))
        assertEquals("Use Bluetooth instead", v.fix!!.secondary!!.label)
        assertNotNull(v.fix!!.hint)
    }

    @Test fun aRadioThatNeedsPermissionOffersTheAllowButton() {
        val v = HomeVerdict.compute(good(radioUp = false, usb = Usb.NEEDS_PERMISSION))
        assertEquals(Action.ALLOW_USB, v.fix!!.primary!!.action)
    }

    @Test fun whileThePromptIsOnScreenThereIsNothingToTap() {
        val v = HomeVerdict.compute(good(radioUp = false, usb = Usb.WAITING_FOR_PROMPT))
        assertEquals(Level.BAD, v.level)
        assertTrue(actions(v).isEmpty())
    }

    @Test fun anAllowedButSilentRadioPointsAtRadioLink() {
        val v = HomeVerdict.compute(good(radioUp = false, usb = Usb.READY))
        assertEquals("Radio not answering", v.title)
        assertEquals(listOf(Action.OPEN_RADIO_LINK), actions(v))
    }

    @Test fun aDeadBluetoothRadioIsNotConnected() {
        val v = HomeVerdict.compute(good(link = Link.BLUETOOTH, radioUp = false))
        assertEquals("Not connected", v.title)
        assertTrue(v.subtitle.contains("Bluetooth"))
    }

    @Test fun usbStateIsIgnoredWhenTheRadioIsUp() {
        assertEquals(Level.GOOD,
            HomeVerdict.compute(good(usb = Usb.NEEDS_PERMISSION)).level)
    }

    // -- FM ------------------------------------------------------------------

    @Test fun fmGarbledIsAWarningThatNamesTheVolumeKnob() {
        val v = HomeVerdict.compute(good(link = Link.FM, activeLink = "fm", fmState = "garbled"))
        assertEquals(Level.WARN, v.level)
        assertTrue(v.fix!!.steps.single().contains("volume"))
    }

    @Test fun fmNoAudioIsAFaultAndOpensRadioLink() {
        val v = HomeVerdict.compute(good(link = Link.FM, activeLink = "fm", fmState = "down",
            radioUp = true))
        assertEquals(Level.BAD, v.level)
        assertEquals(listOf(Action.OPEN_RADIO_LINK), actions(v))
    }

    @Test fun fmSilentIsAFault() {
        assertEquals(Level.BAD,
            HomeVerdict.compute(good(link = Link.FM, activeLink = "fm", fmState = "deaf")).level)
    }

    @Test fun fmQuietIsListeningNotAFault() {
        val v = HomeVerdict.compute(good(link = Link.FM, activeLink = "fm", fmState = "quiet", peers = 0))
        assertEquals(Level.IDLE, v.level)
        assertEquals("Listening", v.title)
    }

    @Test fun fmHearingIsGood() {
        assertEquals(Level.GOOD,
            HomeVerdict.compute(good(link = Link.FM, activeLink = "fm", fmState = "hearing")).level)
    }

    @Test fun aLoraPhoneIgnoresItsBackupFmState() {
        // FM as backup with no cable must not turn a healthy LoRa phone red.
        val v = HomeVerdict.compute(good(activeLink = "lora", fmState = "down"))
        assertEquals(Level.GOOD, v.level)
    }

    // -- the team key --------------------------------------------------------

    @Test fun noKeyAtAllMeansJoinATeam() {
        val v = HomeVerdict.compute(good(hasKey = false))
        assertEquals("Join a team", v.title)
        assertEquals(listOf(Action.SCAN_TEAM_QR, Action.OPEN_NETWORK_SETTINGS), actions(v))
    }

    @Test fun aKeyMismatchOffersScanAndTypeAndShowsTheFingerprint() {
        val v = HomeVerdict.compute(good(mismatch = true))
        assertEquals(Level.WARN, v.level)
        assertEquals("Can't read your team", v.title)
        assertEquals(listOf(Action.SCAN_TEAM_QR, Action.OPEN_NETWORK_SETTINGS), actions(v))
        assertTrue(v.fix!!.steps.first().contains("63f9"))
    }

    @Test fun anOldPeerBeatsAKeyMismatch() {
        // Updating one phone before the other is the likelier cause of "nothing
        // decrypts", and the fix is different.
        val v = HomeVerdict.compute(good(mismatch = true, update = true))
        assertEquals("Another node needs updating", v.title)
    }

    // -- ATAK ----------------------------------------------------------------

    @Test fun atakDownIsAWarningWithTheServerAddress() {
        val v = HomeVerdict.compute(good(atakUp = false))
        assertEquals(Level.WARN, v.level)
        assertTrue(v.fix!!.steps.single().contains("127.0.0.1"))
        assertTrue(v.fix!!.steps.single().contains("7103"))
    }

    // -- transmit stopped ----------------------------------------------------

    @Test fun anExhaustedCounterSaysNotSendingAndOffersANewPassphrase() {
        val v = HomeVerdict.compute(good(txStopped = "counter space used up - set a NEW passphrase"))
        assertEquals(Level.BAD, v.level)
        assertEquals("Not sending", v.title)
        assertEquals(listOf(Action.OPEN_NETWORK_SETTINGS), actions(v))
    }

    @Test fun anUnsavableCounterAsksForStorageNotAPassphrase() {
        val v = HomeVerdict.compute(good(txStopped = "cannot persist the transmit counter"))
        assertEquals("Not sending", v.title)
        assertTrue(actions(v).isEmpty())
        assertTrue(v.fix!!.title.contains("storage"))
    }

    // -- order ---------------------------------------------------------------

    @Test fun stoppedTransmitBeatsEverything() {
        val v = HomeVerdict.compute(
            good(radioUp = false, usb = Usb.NONE_ATTACHED, mismatch = true, atakUp = false,
                txStopped = "counter space used up"))
        assertEquals("Not sending", v.title)
    }

    @Test fun aMissingRadioBeatsAKeyMismatchAndAMissingAtak() {
        val v = HomeVerdict.compute(
            good(radioUp = false, usb = Usb.NONE_ATTACHED, mismatch = true, atakUp = false))
        assertEquals("Not connected", v.title)
    }

    @Test fun aKeyMismatchBeatsAMissingAtak() {
        assertEquals("Can't read your team",
            HomeVerdict.compute(good(mismatch = true, atakUp = false)).title)
    }

    // -- every card is usable ------------------------------------------------

    @Test fun everyFixHasStepsAndNoDuplicateButtons() {
        val cases = listOf(
            good(radioUp = false, usb = Usb.NONE_ATTACHED),
            good(radioUp = false, usb = Usb.NEEDS_PERMISSION),
            good(radioUp = false, usb = Usb.WAITING_FOR_PROMPT),
            good(radioUp = false, usb = Usb.READY),
            good(link = Link.BLUETOOTH, radioUp = false),
            good(link = Link.FM, activeLink = "fm", fmState = "down"),
            good(link = Link.FM, activeLink = "fm", fmState = "deaf"),
            good(link = Link.FM, activeLink = "fm", fmState = "garbled"),
            good(hasKey = false), good(mismatch = true), good(update = true),
            good(atakUp = false), good(txStopped = "used up"),
            good(txStopped = "cannot persist"),
        )
        for (c in cases) {
            val v = HomeVerdict.compute(c)
            assertNotNull("no fix for $c", v.fix)
            assertFalse("no steps for $c", v.fix!!.steps.isEmpty())
            assertEquals("duplicate buttons for $c", actions(v).size, actions(v).toSet().size)
            assertFalse(v.title.isEmpty())
            assertFalse(v.subtitle.isEmpty())
        }
    }
}
