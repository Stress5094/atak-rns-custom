package io.github.stress5094.customrnsbridge

import android.Manifest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OnboardingPlanTest {
    @Test
    fun a_modern_phone_asks_for_the_radio_audio_and_location_by_default() {
        val plan = Onboarding.plan(33)
        assertEquals(listOf(Onboarding.GROUP_NOTIFICATIONS, Onboarding.GROUP_BLUETOOTH,
            Onboarding.GROUP_MICROPHONE, Onboarding.GROUP_LOCATION),
            plan.map { it.id })
        assertTrue(plan.first { it.id == Onboarding.GROUP_BLUETOOTH }
            .permissions.contains(Manifest.permission.BLUETOOTH_SCAN))
        assertEquals(listOf(Manifest.permission.RECORD_AUDIO),
            plan.first { it.id == Onboarding.GROUP_MICROPHONE }.permissions)
        assertEquals(
            listOf(Manifest.permission.ACCESS_FINE_LOCATION,
                   Manifest.permission.ACCESS_COARSE_LOCATION),
            plan.first { it.id == Onboarding.GROUP_LOCATION }.permissions
        )
    }

    @Test
    fun the_optional_groups_can_still_be_turned_off_for_a_usb_only_phone() {
        val plan = Onboarding.plan(33, fm = false, coverage = false)
        assertFalse(plan.any { it.id == Onboarding.GROUP_MICROPHONE })
        assertFalse(plan.any { it.id == Onboarding.GROUP_LOCATION })
        assertEquals(listOf(Onboarding.GROUP_NOTIFICATIONS, Onboarding.GROUP_BLUETOOTH),
            plan.map { it.id })
    }

    @Test
    fun before_android_12_bluetooth_is_location_and_is_not_asked_twice() {
        val plan = Onboarding.plan(30)
        assertEquals(1, plan.count { it.id == Onboarding.GROUP_BLUETOOTH })
        assertEquals(0, plan.count { it.id == Onboarding.GROUP_LOCATION })
        assertEquals(listOf(Manifest.permission.ACCESS_FINE_LOCATION),
            plan.first { it.id == Onboarding.GROUP_BLUETOOTH }.permissions)
    }

    @Test
    fun nothing_is_asked_for_twice() {
        val permissions = Onboarding.plan(33).flatMap { it.permissions }
        assertEquals(permissions.size, permissions.toSet().size)
    }

    // Review finding 22: "Blocked" only on evidence of a permanent refusal.
    @Test
    fun aDismissedFirstRequestIsNotBlocked() {
        assertFalse(Onboarding.blockedAfter(0, anyGranted = false, rationale = false))
    }

    @Test
    fun aFirstRefusalWithRationaleIsNotBlocked() {
        assertFalse(Onboarding.blockedAfter(0, anyGranted = false, rationale = true))
    }

    @Test
    fun aSecondRefusalWithNoRationaleIsBlocked() {
        assertTrue(Onboarding.blockedAfter(1, anyGranted = false, rationale = false))
    }

    @Test
    fun aPartialGrantIsNeverBlocked() {
        assertFalse(Onboarding.blockedAfter(5, anyGranted = true, rationale = false))
    }
}
