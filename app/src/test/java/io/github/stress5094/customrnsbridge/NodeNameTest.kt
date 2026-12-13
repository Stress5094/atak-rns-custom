package io.github.stress5094.customrnsbridge

import org.junit.Assert.assertEquals
import org.junit.Test

class NodeNameTest {
    @Test fun makerAndModelAreJoined() {
        assertEquals("Google Pixel 7", NodeName.defaultFor("Google", "Pixel 7"))
    }

    @Test fun aModelThatAlreadyStartsWithTheMakerIsNotRepeated() {
        assertEquals("OnePlus KB2003", NodeName.defaultFor("OnePlus", "OnePlus KB2003"))
        // The comparison ignores case; the first letter is then capitalised.
        assertEquals("Oneplus KB2003", NodeName.defaultFor("ONEPLUS", "oneplus KB2003"))
    }

    @Test fun aLowercaseMakerGetsACapital() {
        assertEquals("Samsung SM-S918B", NodeName.defaultFor("samsung", "SM-S918B"))
    }

    @Test fun oneMissingPartStillMakesAName() {
        assertEquals("Pixel 7", NodeName.defaultFor("", "Pixel 7"))
        assertEquals("Google", NodeName.defaultFor("Google", ""))
        assertEquals("Google", NodeName.defaultFor("Google", null))
    }

    @Test fun nothingAtAllIsAndroid() {
        assertEquals("Android", NodeName.defaultFor(null, null))
        assertEquals("Android", NodeName.defaultFor("  ", ""))
    }

    @Test fun theLimitMatchesTheBeacon() {
        // node_names.MAX_NAME_BYTES; test_node_names pins the Python side.
        assertEquals(16, NodeName.MAX_CHARS)
    }
}
