package io.github.stress5094.customrnsbridge

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class RnodeIdTest {
    // Both pairs were read off real boards: the id the board advertised over
    // Bluetooth, and the serial string its USB port reported.
    @Test fun phonesBoardMatchesWhatItAdvertises() =
        assertEquals("5775", RnodeId.fromUsbSerial("F8:5B:1B:A6:76:40"))

    @Test fun trackerBoardMatchesWhatItAdvertises() =
        assertEquals("A591", RnodeId.fromUsbSerial("F8:5B:1B:A7:20:B4"))

    @Test fun lowercaseAndPaddingAreFine() =
        assertEquals("5775", RnodeId.fromUsbSerial(" f8:5b:1b:a6:76:40 "))

    // ...:FF + 1 wraps to ...:00 (the carry does not reach the byte before);
    // expected value computed independently as MD5(f85b1ba67600), last two bytes.
    @Test fun lastByteWrapsAround() =
        assertEquals("142D", RnodeId.fromUsbSerial("F8:5B:1B:A6:76:FF"))

    @Test fun aSerialThatIsNotAMacHasNoId() {
        assertNull(RnodeId.fromUsbSerial("0001"))          // a CP2102 board
        assertNull(RnodeId.fromUsbSerial("F8:5B:1B:A6:76"))
        assertNull(RnodeId.fromUsbSerial("F8:5B:1B:A6:76:ZZ"))
        assertNull(RnodeId.fromUsbSerial(""))
        assertNull(RnodeId.fromUsbSerial(null))
    }
}
