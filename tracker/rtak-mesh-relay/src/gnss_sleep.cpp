#include "gnss_sleep.h"

namespace meshrelay {

const char *gnss_sleep_mode_name(GnssSleepMode m) {
    switch (m) {
        case GNSS_SLEEP_POWER_CUT:   return "power-cut";
        case GNSS_SLEEP_STANDBY_PIN: return "standby-pin";
        case GNSS_SLEEP_COMMAND:     return "pcas12";
        case GNSS_SLEEP_ALTERNATE:   return "alternate";
    }
    return "?";
}

void GnssSleeper::configure(GnssSleepMode mode) {
    mode_ = mode;
    in_use_ = GNSS_SLEEP_POWER_CUT;
    wake_s_ = 0.0;
    wake_sentences_ = 0;
    wake_pending_ = false;
    recoveries_ = 0;
    alternate_n_ = 0;
    for (int i = 0; i < 4; i++) {
        failures_[i] = 0;
        stats_[i].reset();
    }
}

bool GnssSleeper::demoted(GnssSleepMode m) const {
    // Power cut can never be demoted: it is the mechanism of last resort and
    // there is nothing to fall back to behind it.
    if (m == GNSS_SLEEP_POWER_CUT) return false;
    return failures_[(int)m] >= GNSS_SLEEP_MAX_FAILURES;
}

GnssSleepMode GnssSleeper::pick() {
    GnssSleepMode want;
    if (mode_ == GNSS_SLEEP_ALTERNATE) {
        // Interleave rather than block. Comparing a mechanism measured over
        // the first hour against one measured over the second would confound
        // the comparison with however the sky changed in between.
        want = (alternate_n_++ & 1) ? GNSS_SLEEP_STANDBY_PIN
                                    : GNSS_SLEEP_POWER_CUT;
    } else {
        want = mode_;
    }
    if (demoted(want)) want = GNSS_SLEEP_POWER_CUT;
    in_use_ = want;
    return want;
}

void GnssSleeper::note_wake(double now_s) {
    wake_s_ = now_s;
    wake_pending_ = true;
}

bool GnssSleeper::wake_failed(double now_s, uint32_t sentences) const {
    if (!wake_pending_) return false;
    // It spoke. Whatever else is true, the mechanism brought it back.
    if (sentences != wake_sentences_) return false;
    return now_s - wake_s_ >= GNSS_SLEEP_WAKE_GRACE_S;
}

void GnssSleeper::note_fix(double ttff_s) {
    wake_pending_ = false;
    stats_[(int)in_use_].note(ttff_s);
}

void GnssSleeper::note_failure() {
    wake_pending_ = false;
    stats_[(int)in_use_].failures++;
    // Power cut failing is not a mechanism problem -- there is no mechanism
    // left to blame, and no fallback to demote to. Count it and carry on.
    if (in_use_ != GNSS_SLEEP_POWER_CUT) {
        failures_[(int)in_use_]++;
        recoveries_++;
    }
}

void GnssSleeper::note_recovery_wake(double now_s, uint32_t sentences) {
    in_use_ = GNSS_SLEEP_POWER_CUT;
    wake_s_ = now_s;
    wake_sentences_ = sentences;
    wake_pending_ = true;
}

const GnssTtffStats &GnssSleeper::stats(GnssSleepMode m) const {
    return stats_[(int)m];
}

}  // namespace meshrelay
