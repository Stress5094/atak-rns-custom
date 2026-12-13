package io.github.stress5094.customrnsbridge

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class RnodeIdTest {
    // The algorithm was checked against two real boards (id advertised over
    // Bluetooth vs serial string); these serials are made up, with expected
    // ids computed independently as MD5 of the MAC plus one.
    @Test fun phonesBoardMatchesWhatItAdvertises() =
        assertEquals("D9F1", RnodeId.fromUsbSerial("02:00:5E:10:00:40"))

    @Test fun trackerBoardMatchesWhatItAdvertises() =
        assertEquals("00DB", RnodeId.fromUsbSerial("02:00:5E:10:00:B4"))

    @Test fun lowercaseAndPaddingAreFine() =
        assertEquals("D9F1", RnodeId.fromUsbSerial(" 02:00:5e:10:00:40 "))

    // ...:FF + 1 wraps to ...:00 (the carry does not reach the byte before);
    // expected value computed independently as MD5(02005e100000), last two bytes.
    @Test fun lastByteWrapsAround() =
        assertEquals("90A9", RnodeId.fromUsbSerial("02:00:5E:10:00:FF"))

    @Test fun aSerialThatIsNotAMacHasNoId() {
        assertNull(RnodeId.fromUsbSerial("0001"))          // a CP2102 board
        assertNull(RnodeId.fromUsbSerial("02:00:5E:10:00"))
        assertNull(RnodeId.fromUsbSerial("02:00:5E:10:00:ZZ"))
        assertNull(RnodeId.fromUsbSerial(""))
        assertNull(RnodeId.fromUsbSerial(null))
    }
}
