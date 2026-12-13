#include "tx_policy.h"
#include <math.h>

namespace meshrelay {

const char *tx_reason_name(TxReason r) {
    switch (r) {
        case TX_FIRST_FIX: return "first fix";
        case TX_ONSET:     return "movement onset";
        case TX_MOVING:    return "moving";
        case TX_HEARTBEAT: return "heartbeat";
        default:           return "suppressed";
    }
}

double tx_distance_m(int32_t lat_a_e7, int32_t lon_a_e7,
                     int32_t lat_b_e7, int32_t lon_b_e7) {
    const double R = 6371000.0;
    const double d2r = 3.14159265358979323846 / 180.0;
    const double la = lat_a_e7 * 1e-7 * d2r, lb = lat_b_e7 * 1e-7 * d2r;
    const double dla = lb - la;
    const double dlo = (lon_b_e7 - lon_a_e7) * 1e-7 * d2r;
    const double s1 = sin(dla / 2.0), s2 = sin(dlo / 2.0);
    const double a = s1 * s1 + cos(la) * cos(lb) * s2 * s2;
    return 2.0 * R * atan2(sqrt(a), sqrt(1.0 - a));
}

void TxPolicy::reset() {
    have_last_ = false;
    last_lat_e7_ = last_lon_e7_ = 0;
    last_sent_s_ = 0.0;
    moving_ = false;
    have_slot_ = false;
    last_slot_s_ = 0.0;
    sent_ = suppressed_ = 0;
    // The tracked-receiver default. A duty-cycled node raises it through
    // set_min_distance_m(), which must therefore be called AFTER any reset().
    min_distance_m_ = TX_MIN_DISTANCE_M;
    distance_counts_ = true;
    max_move_m_ = 0.0;
}

TxReason TxPolicy::decide(int32_t lat_e7, int32_t lon_e7, double now_s,
                          bool fix_mature, bool speed_moving) const {
    if (!have_last_) return TX_FIRST_FIX;

    const double d = tx_distance_m(last_lat_e7_, last_lon_e7_, lat_e7, lon_e7);
    const double since = now_s - last_sent_s_;
    // An immature fix cannot establish movement, so it falls through to the
    // heartbeat: still findable, never chattering about scatter.
    // Record what the threshold is being asked to judge, before judging it.
    // On a tracker known to be stationary this IS the scatter between
    // independently acquired fixes, which is the only honest basis for
    // choosing min_distance_m_.
    if (fix_mature && d < TX_IMPLAUSIBLE_MOVE_M && d > max_move_m_)
        max_move_m_ = d;

    // Either signal will do. Speed says "I am moving now", with nothing to
    // accumulate first; distance says "I have ended up somewhere else", which
    // still catches a creep too slow to break the speed threshold.
    const bool moved_far = distance_counts_ && d >= min_distance_m_ &&
                           d < TX_IMPLAUSIBLE_MOVE_M;
    const bool moved = fix_mature && (moved_far || speed_moving);

    if (moved && !moving_) return TX_ONSET;        // never rate-limited
    if (moved) return since >= TX_MOVING_INTERVAL_S ? TX_MOVING : TX_SUPPRESSED;
    // Not moving. Still say so occasionally, so a node that joins late can
    // learn where this one is.
    if (since >= TX_HEARTBEAT_S) return TX_HEARTBEAT;
    return TX_SUPPRESSED;
}

void TxPolicy::commit(int32_t lat_e7, int32_t lon_e7, double now_s,
                     bool fix_mature, bool speed_moving) {
    // Only a mature fix may change the moving flag. Letting an immature one
    // set it is what cost the battery saving: moving() is also what stops the
    // duty cycler sleeping, so one bad comparison pins the receiver on.
    if (have_last_ && fix_mature) {
        const double d = tx_distance_m(last_lat_e7_, last_lon_e7_, lat_e7, lon_e7);
        // Recorded before the threshold is applied: the point of this figure
        // is to show what the threshold is being asked to reject.
        if (d < TX_IMPLAUSIBLE_MOVE_M && d > max_move_m_) max_move_m_ = d;
        moving_ = speed_moving ||
                  (distance_counts_ && d >= min_distance_m_ &&
                   d < TX_IMPLAUSIBLE_MOVE_M);
    }
    have_last_ = true;
    last_lat_e7_ = lat_e7;
    last_lon_e7_ = lon_e7;
    last_sent_s_ = now_s;
    // A send consumes the slot it lands in, so a suppression moments later
    // is not counted as a second slot.
    have_slot_ = true;
    last_slot_s_ = now_s;
    sent_++;
}

}  // namespace meshrelay
