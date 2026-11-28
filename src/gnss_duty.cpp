#include "gnss_duty.h"

namespace meshrelay {

const char *gnss_state_name(GnssState s) {
    switch (s) {
        case GNSS_ON_ACQUIRE: return "acquire";
        case GNSS_ON_HOLD:    return "hold";
        case GNSS_OFF:        return "off";
    }
    return "?";
}

void GnssDuty::configure(bool enabled, double off_s, double acquire_timeout_s,
                         double hold_s) {
    enabled_ = enabled;
    // Guard rails rather than trust: these arrive from provisioning, where a
    // fat-fingered 0 would turn the receiver into a power-cycling oscillator.
    off_s_ = off_s > 1.0 ? off_s : 1.0;
    acquire_timeout_s_ = acquire_timeout_s > 5.0 ? acquire_timeout_s : 5.0;
    hold_s_ = hold_s >= 0.0 ? hold_s : 0.0;
}

void GnssDuty::reset(double now_s) {
    // Always start POWERED. A node that booted into a sleep would have no fix
    // and no reason to think it needed one.
    state_ = GNSS_ON_ACQUIRE;
    since_s_ = now_s;
    last_accrue_s_ = now_s;
    powered_s_ = total_s_ = 0.0;
    sleeps_ = acquire_timeouts_ = 0;
    wake_s_ = now_s;
    ttff_s_ = 0.0;
    // The boot acquisition is not a duty-cycle wake, so it is not timed. See
    // take_ttff().
    measuring_ttff_ = false;
    have_ttff_ = false;
}

void GnssDuty::accrue(double now_s) {
    double dt = now_s - last_accrue_s_;
    // A clock that went backwards (or a first call before reset) must not
    // poison the measurement with negative time.
    if (dt < 0.0) dt = 0.0;
    last_accrue_s_ = now_s;
    total_s_ += dt;
    if (state_ != GNSS_OFF) powered_s_ += dt;
}

void GnssDuty::enter(GnssState s, double now_s) {
    const GnssState was = state_;

    // Waking from a sleep starts the clock on time-to-first-fix. Only from
    // GNSS_OFF: an ACQUIRE entered from HOLD never happens, and one entered
    // at boot is a cold start that says nothing about the sleep mechanism.
    if (s == GNSS_ON_ACQUIRE && was == GNSS_OFF) {
        wake_s_ = now_s;
        measuring_ttff_ = true;
    }
    // Reaching a usable fix ends it. Guarded on measuring_ttff_ so a HOLD
    // entered for any other reason -- disabled, or moving -- cannot
    // manufacture a measurement.
    if (s == GNSS_ON_HOLD && measuring_ttff_) {
        double dt = now_s - wake_s_;
        ttff_s_ = dt > 0.0 ? dt : 0.0;
        have_ttff_ = true;
        measuring_ttff_ = false;
    }
    // A sleep abandons any wake still being timed: whatever that wake was
    // doing, it did not end in a fix, and timing it to the next one would
    // report the sleep as part of the acquisition.
    if (s == GNSS_OFF) measuring_ttff_ = false;

    state_ = s;
    since_s_ = now_s;
}

bool GnssDuty::take_ttff(double *out_s) {
    if (!have_ttff_) return false;
    have_ttff_ = false;
    if (out_s) *out_s = ttff_s_;
    return true;
}

bool GnssDuty::update(double now_s, bool fix_valid, bool moving) {
    accrue(now_s);
    const bool was_powered = powered();

    if (!enabled_) {
        // Disabled means continuously powered, and it must also HOLD, not sit
        // in acquire for ever: acquire is a timed state and its timeout would
        // otherwise fire and sleep a receiver that is meant to stay up.
        if (state_ == GNSS_OFF) enter(GNSS_ON_ACQUIRE, now_s);
        if (fix_valid && state_ != GNSS_ON_HOLD) enter(GNSS_ON_HOLD, now_s);
        return was_powered != powered();
    }

    // Moving wins over everything. The tracker is reporting anyway, the fix
    // has to keep up with it, and this is exactly when a blind spot costs the
    // most.
    if (moving) {
        if (state_ == GNSS_OFF) enter(GNSS_ON_ACQUIRE, now_s);
        if (fix_valid && state_ != GNSS_ON_HOLD) enter(GNSS_ON_HOLD, now_s);
        return was_powered != powered();
    }

    switch (state_) {
        case GNSS_ON_ACQUIRE:
            if (fix_valid) {
                enter(GNSS_ON_HOLD, now_s);
            } else if (now_s - since_s_ >= acquire_timeout_s_) {
                // Indoors, under a roof, antenna unplugged -- whatever the
                // reason, burning the battery on a fix that is not coming is
                // worse than trying again later.
                acquire_timeouts_++;
                sleeps_++;
                enter(GNSS_OFF, now_s);
            }
            break;
        case GNSS_ON_HOLD:
            if (now_s - since_s_ >= hold_s_) {
                sleeps_++;
                enter(GNSS_OFF, now_s);
            }
            break;
        case GNSS_OFF:
            if (now_s - since_s_ >= off_s_) enter(GNSS_ON_ACQUIRE, now_s);
            break;
    }
    return was_powered != powered();
}

void GnssDuty::note_cycle_done(double now_s) {
    // Only meaningful while holding a fix: a report sent from a stale fix is
    // not evidence that this cycle is done, and neither is one suppressed on
    // the strength of one.
    if (!enabled_ || state_ != GNSS_ON_HOLD) return;
    accrue(now_s);
    sleeps_++;
    enter(GNSS_OFF, now_s);
}

uint32_t GnssDuty::powered_percent() const {
    if (total_s_ <= 0.0) return 100;
    double pct = 100.0 * powered_s_ / total_s_;
    if (pct < 0.0) pct = 0.0;
    if (pct > 100.0) pct = 100.0;
    return (uint32_t)(pct + 0.5);
}

}  // namespace meshrelay
