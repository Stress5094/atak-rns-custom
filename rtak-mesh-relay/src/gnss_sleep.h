#ifndef MESHRELAY_GNSS_SLEEP_H
#define MESHRELAY_GNSS_SLEEP_H

#include <stdint.h>

namespace meshrelay {

// HOW a sleeping receiver is put to sleep -- which is a different question
// from WHEN, which is GnssDuty's job.
//
// WHY THIS EXISTS. The first version of duty cycling cut the receiver's power
// rail. That works, and it saves the most current, but the CASIC AT6558 in
// this board's GNSS module keeps its clock and its orbit data in RAM backed by
// that same rail. Cutting it means every wake is a COLD start: measured here
// at ~65 s, against a 30 s hold, so the receiver spent more time looking for
// satellites than using them and the saving collapsed from a predicted ~13%
// powered to a measured 38%.
//
// Leaving the rail up and sleeping the MODULE keeps the clock and the orbit
// data, so a wake is a hot start -- ~2 s instead of ~65 s -- at ~20 uA against
// ~23 mA running. That is almost all of the saving for a fraction of the wait.
enum GnssSleepMode {
    // Drive VGNSS_Ctrl and remove power. Always available, always a cold
    // start. The fallback, and the default until measurement earns better.
    GNSS_SLEEP_POWER_CUT   = 0,
    // Hold the module's STANDBY pin low. Rail stays up, so hot start.
    GNSS_SLEEP_STANDBY_PIN = 1,
    // $PCAS12,<sec>: ask the module to sleep and wake itself. Rail stays up.
    // Documented in the CASIC spec but reported missing on some L76K
    // firmware, so it must prove itself on the hardware in front of it.
    GNSS_SLEEP_COMMAND     = 2,
    // Bench only: alternate POWER_CUT and STANDBY_PIN sleep by sleep, so the
    // two can be compared within one run instead of across hours of drifting
    // sky. Never a sensible production setting.
    GNSS_SLEEP_ALTERNATE   = 3
};

const char *gnss_sleep_mode_name(GnssSleepMode m);

// How many times a mechanism may fail to bring the receiver back before it is
// written off. Two, not one: a single missed wake could be a bad fix attempt
// or a noisy UART, but a mechanism that fails twice is not wired up.
static const uint32_t GNSS_SLEEP_MAX_FAILURES = 2;

// How long after a wake the receiver has to say ANYTHING before that wake is
// judged a failure. The module streams NMEA unprompted, so silence here means
// it is not running -- not that it has no fix yet. Generous enough to cover a
// cold start's first sentence, which arrives long before its first fix.
static const double GNSS_SLEEP_WAKE_GRACE_S = 5.0;

// Per-mechanism time-to-first-fix, measured. Kept per mechanism because the
// entire point of the change is that the mechanisms differ, and an average
// across both would hide exactly the effect being tested.
struct GnssTtffStats {
    uint32_t fixes;        // wakes that reached a usable fix
    uint32_t failures;     // wakes where the receiver never spoke
    double last_s, min_s, max_s, sum_s;

    void reset() {
        fixes = failures = 0;
        last_s = min_s = max_s = sum_s = 0.0;
    }
    void note(double ttff_s) {
        if (ttff_s < 0.0) ttff_s = 0.0;
        if (fixes == 0 || ttff_s < min_s) min_s = ttff_s;
        if (ttff_s > max_s) max_s = ttff_s;
        last_s = ttff_s;
        sum_s += ttff_s;
        fixes++;
    }
    double mean_s() const { return fixes ? sum_s / (double)fixes : 0.0; }
};

// Chooses the mechanism for each sleep and retires the ones that do not work.
//
// WHAT IT WILL NOT DO: it will not leave the receiver asleep because an
// optimisation failed. A mechanism that does not bring the module back is
// recovered from with a power cycle -- the one mechanism that cannot fail --
// and then demoted. A tracker that went dark to save power has failed at
// being a tracker.
class GnssSleeper {
 public:
    GnssSleeper() { configure(GNSS_SLEEP_POWER_CUT); }

    void configure(GnssSleepMode mode);

    GnssSleepMode mode() const { return mode_; }

    // The mechanism to use for the sleep about to happen. Resolves
    // ALTERNATE, and never returns a mechanism that has been demoted.
    GnssSleepMode pick();

    // The mechanism the current sleep/wake cycle actually used.
    GnssSleepMode in_use() const { return in_use_; }

    // Call on wake, before the receiver has been given a chance to speak.
    void note_wake(double now_s);

    // True once the receiver has had its grace period and still said nothing.
    // `sentences` is the parser's lifetime sentence count: it is compared
    // against the value at wake, so this asks "has it spoken SINCE the wake",
    // which a bare validity flag cannot answer.
    bool wake_failed(double now_s, uint32_t sentences) const;

    // Record the outcome of the wake. Exactly one of these per cycle.
    void note_fix(double ttff_s);
    void note_failure();

    bool demoted(GnssSleepMode m) const;

    const GnssTtffStats &stats(GnssSleepMode m) const;
    uint32_t recoveries() const { return recoveries_; }

    // The caller has power-cycled to recover from a wake that failed. The
    // mechanism that failed has already been charged for it; the wake now in
    // progress is a power cut and must be attributed as one, or a module that
    // is simply broken would keep being counted against the mechanism that
    // was merely being tried when it broke.
    void note_recovery_wake(double now_s, uint32_t sentences);

    // The sentence count at the last wake, so the caller can hand back the
    // right delta without tracking it twice.
    void set_wake_sentences(uint32_t n) { wake_sentences_ = n; }

 private:
    GnssSleepMode mode_;
    GnssSleepMode in_use_;
    double wake_s_;
    uint32_t wake_sentences_;
    bool wake_pending_;
    uint32_t failures_[4];
    uint32_t recoveries_;
    GnssTtffStats stats_[4];
    uint32_t alternate_n_;
};

}  // namespace meshrelay

#endif  // MESHRELAY_GNSS_SLEEP_H
