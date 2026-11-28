#ifndef MESHRELAY_GNSS_DUTY_H
#define MESHRELAY_GNSS_DUTY_H

#include <stdint.h>

namespace meshrelay {

// Defaults. See the honesty note on GnssDuty: duty-cycling is OFF unless an
// operator turns it on, because it trades responsiveness for battery and only
// the operator knows which they want.
static const double GNSS_OFF_S = 120.0;              // receiver unpowered
static const double GNSS_ACQUIRE_TIMEOUT_S = 90.0;   // give up waiting for a fix
// Stay up after a fix. NOT just "long enough to send": long enough for the
// solution to settle, because the position is also the input to the movement
// test. Measured 2026-11-22 at 10 s: a stationary tracker reported moving, the
// duty cycler then correctly refused to sleep, and the saving fell from a
// predicted ~17% powered to a measured 47%.
static const double GNSS_HOLD_S = 30.0;

enum GnssState {
    GNSS_ON_ACQUIRE = 0,   // powered, no usable fix yet this cycle
    GNSS_ON_HOLD    = 1,   // powered, fix in hand
    GNSS_OFF        = 2    // unpowered
};

const char *gnss_state_name(GnssState s);

// When the GNSS receiver may be switched off.
//
// WHY. A GNSS module is the tracker's largest avoidable draw and a parked
// tracker has nothing to say. The transmit policy already stops it SPEAKING
// when it has not moved; this stops it LISTENING as well.
//
// THE COST, STATED PLAINLY: a tracker whose receiver is off cannot see that it
// has started moving. Movement onset -- the update the transmit policy
// deliberately never rate-limits, because it is the one that matters most --
// is delayed by up to one off period plus the time to re-acquire. There is no
// way to have both; an off receiver is blind by definition. So this is OFF by
// default and the off period is provisioned, because the trade belongs to
// whoever is looking at the map, not to this module.
//
// WHAT IT WILL NOT DO. It never sleeps while the tracker is known to be
// moving, and it never claims a fix it does not have: the caller must
// invalidate the parsed fix on wake (see NmeaParser::invalidate_fix), or a
// position from before the sleep would be reported as current.
class GnssDuty {
 public:
    GnssDuty() { configure(false, GNSS_OFF_S, GNSS_ACQUIRE_TIMEOUT_S,
                           GNSS_HOLD_S); reset(0.0); }

    void configure(bool enabled, double off_s, double acquire_timeout_s,
                   double hold_s);
    void reset(double now_s);

    bool enabled() const { return enabled_; }
    GnssState state() const { return state_; }
    bool powered() const { return state_ != GNSS_OFF; }

    // Call every loop. Returns true when the power state CHANGED, which is
    // the caller's cue to drive the power pin and the UART.
    bool update(double now_s, bool fix_valid, bool moving);

    // Call when this cycle's work is finished and the off period should start
    // now rather than when the hold happens to expire.
    //
    // That is TWO events, not one. A position going out is the obvious one.
    // The other is a position deliberately SUPPRESSED on a fix good enough to
    // decide with: a decision not to send is still a decision, and holding
    // the receiver up for the rest of the hold afterwards buys nothing. With
    // re-acquisition measured at ~6 s, the hold became the dominant cost of
    // duty cycling, so this is where the remaining saving is.
    //
    // An IMMATURE fix must NOT end the cycle: it has not earned a verdict on
    // movement yet and has to keep tracking until it has.
    void note_cycle_done(double now_s);

    // The original name, kept because "a position went out" is the common
    // case and reads better at that call site.
    void note_report(double now_s) { note_cycle_done(now_s); }

    // How long the present fix has been held, or 0 when not holding one.
    // The movement test uses this: a displacement measured against a fix the
    // receiver produced seconds ago is scatter, not travel.
    double held_s(double now_s) const {
        return state_ == GNSS_ON_HOLD && now_s > since_s_ ? now_s - since_s_
                                                          : 0.0;
    }

    uint32_t sleeps() const { return sleeps_; }
    uint32_t acquire_timeouts() const { return acquire_timeouts_; }

    // MEASURED time from wake to first usable fix, handed over exactly once
    // per cycle. One-shot on purpose: the caller has to attribute it to the
    // sleep mechanism that was in use, and a value read twice would be
    // counted twice.
    //
    // The boot acquisition is deliberately NOT measured. It is a cold start
    // by definition -- nothing was retained because nothing was there to
    // retain -- so including it would flatter whichever mechanism happened to
    // be configured at power-on.
    bool take_ttff(double *out_s);
    bool measuring_ttff() const { return measuring_ttff_; }

    // Drop a wake that is being timed, without recording a fix. For the case
    // where the receiver never came back and the caller is recovering: the
    // elapsed time is a failure, not a time-to-first-fix.
    void abandon_ttff() { measuring_ttff_ = false; have_ttff_ = false; }

    // MEASURED powered time, not an assumed duty. The saving this module
    // exists for is a current-draw figure nobody here can measure, so the
    // honest thing to report is the one quantity that can be: the fraction of
    // wall time the receiver was actually powered. Multiply by a datasheet
    // current to get a battery claim, and label it as arithmetic.
    uint32_t powered_percent() const;

 private:
    void enter(GnssState s, double now_s);
    void accrue(double now_s);

    bool enabled_;
    double off_s_, acquire_timeout_s_, hold_s_;
    double wake_s_;          // when the receiver was last powered back up
    double ttff_s_;          // the measurement waiting to be collected
    bool measuring_ttff_;    // a wake is in progress and being timed
    bool have_ttff_;         // ttff_s_ is unread
    GnssState state_;
    double since_s_;        // when the current state was entered
    double last_accrue_s_;
    double powered_s_, total_s_;
    uint32_t sleeps_, acquire_timeouts_;
};

}  // namespace meshrelay

#endif  // MESHRELAY_GNSS_DUTY_H
