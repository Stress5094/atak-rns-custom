package io.github.stress5094.customrnsbridge

import android.Manifest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class OnboardingPlanTest {
    @Test
    fun a_modern_phone_asks_for_notifications_and_bluetooth_first() {
        val plan = Onboarding.plan(33)
        assertEquals(listOf(Onboarding.GROUP_NOTIFICATIONS, Onboarding.GROUP_BLUETOOTH),
            plan.map { it.id })
        assertTrue(plan.first { it.id == Onboarding.GROUP_BLUETOOTH }
            .permissions.contains(Manifest.permission.BLUETOOTH_SCAN))
    }

    @Test
    fun fm_adds_the_microphone_only_when_selected() {
        assertFalse(Onboarding.plan(33).any { it.id == Onboarding.GROUP_MICROPHONE })
        val withFm = Onboarding.plan(33, fm = true)
        assertEquals(listOf(Manifest.permission.RECORD_AUDIO),
            withFm.first { it.id == Onboarding.GROUP_MICROPHONE }.permissions)
    }

    @Test
    fun coverage_adds_location_on_modern_android_only_when_selected() {
        assertFalse(Onboarding.plan(33).any { it.id == Onboarding.GROUP_LOCATION })
        val withCoverage = Onboarding.plan(33, coverage = true)
        assertEquals(
            listOf(Manifest.permission.ACCESS_FINE_LOCATION,
                   Manifest.permission.ACCESS_COARSE_LOCATION),
            withCoverage.first { it.id == Onboarding.GROUP_LOCATION }.permissions
        )
    }

    @Test
    fun before_android_12_bluetooth_is_location_and_is_not_asked_twice() {
        val plan = Onboarding.plan(30, fm = true, coverage = true)
        assertEquals(1, plan.count { it.id == Onboarding.GROUP_BLUETOOTH })
        assertEquals(0, plan.count { it.id == Onboarding.GROUP_LOCATION })
        assertEquals(listOf(Manifest.permission.ACCESS_FINE_LOCATION),
            plan.first { it.id == Onboarding.GROUP_BLUETOOTH }.permissions)
    }

    @Test
    fun nothing_is_asked_for_twice() {
        val permissions = Onboarding.plan(33, fm = true, coverage = true)
            .flatMap { it.permissions }
        assertEquals(permissions.size, permissions.toSet().size)
    }
}
