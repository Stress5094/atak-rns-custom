// Should this position report be sent? -- the tracker's half of tx_policy.py.
//
// A tracker bolted to a parked machine should not spend airtime saying so
// twice a minute. But it must not go silent either: a node that joins LATE has
// no way to learn where a stationary peer is except by hearing it say so.
// So: suppress while still, report immediately when movement STARTS, rate-cap
// while moving, and keep a slow heartbeat underneath everything.
//
// Thresholds follow tx_policy.py, which sized them against real benches:
//   25 m   is where a marker visibly jumps at tactical zoom, and is
//          comfortably outside consumer GPS jitter (~5-10 m), so a stationary
//          device does not retrigger on noise alone
//   onset  is NEVER rate-limited -- delaying "it just started moving" is
//          delaying the one update that matters most
#pragma once
#include <stdint.h>
#include <stdbool.h>

// DELIBERATE DIVERGENCE FROM THE PYTHON tx_policy.py.
//
// This file began as a port of the bridge's tx_policy.py and the two were kept
// the same shape, constant for constant. They are no longer identical, on
// purpose: this one gained a ground-speed input because it governs a GNSS
// SLEEP decision, and the Python one does not have one to govern. There, a
// position report is throttled purely to save LoRa airtime, a false "moved"
// costs one frame, and distance-since-last-send is the right measure because
// it is what says how stale the far end's marker is. Velocity does not.
//
// Nothing enforces agreement between the two (there are no shared vectors for
// this module), so the difference is recorded here and in tx_policy.py rather
// than left for someone to find.

namespace meshrelay {

static const double TX_MIN_DISTANCE_M = 25.0;      // tx_policy DEFAULT_MIN_DISTANCE_M
static const double TX_MOVING_INTERVAL_S = 60.0;   // tx_policy DEFAULT_MOVING_INTERVAL_S
static const double TX_HEARTBEAT_S = 300.0;        // slower than a phone's 90 s:
                                                   // a tracker is the thing we are
                                                   // trying to keep quiet
// A jump beyond this is a receiver glitch, not travel. Reported anyway (the
// position may be right and we cannot tell), but never treated as "movement"
// for the purposes of the onset rule.
static const double TX_IMPLAUSIBLE_MOVE_M = 100000.0;

// RETIRED: there was briefly a second, wider threshold (75 m) used whenever
// GNSS duty cycling was on, because a parked tracker reported itself moving in
// 30 of 128 samples at 25 m and that stopped the duty cycler sleeping.
//
// It was the wrong fix. 75 m is a dead zone the length of a football pitch: a
// tracker could walk most of it without saying anything, and movement onset is
// the one update this policy exists not to delay. The real defect was that a
// single flag, measured by DIFFERENCING TWO POSITIONS, drove both the report
// trigger (which wants sensitivity) and the GNSS sleep inhibit (which wants to
// be unfoolable). Those want opposite things, so no single threshold serves
// both.
//
// The answer is a second SIGNAL rather than a second threshold: ground speed,
// which the receiver derives from Doppler and not from differencing positions,
// so it does not carry the position scatter. See `speed_moving` below.

enum TxReason {
    TX_SUPPRESSED = 0,
    TX_FIRST_FIX,        // nothing has been sent yet
    TX_ONSET,            // started moving after being still -- never delayed
    TX_MOVING,           // still moving, rate-capped
    TX_HEARTBEAT,        // nothing changed, but say so occasionally
};
const char *tx_reason_name(TxReason r);

// Great-circle distance in metres. Equirectangular would be cheaper but drifts
// badly near the poles, and a tracker has no business being wrong there.
double tx_distance_m(int32_t lat_a_e7, int32_t lon_a_e7,
                     int32_t lat_b_e7, int32_t lon_b_e7);

class TxPolicy {
 public:
    TxPolicy() { reset(); }
    void reset();

    // Call with every valid fix. Returns why it should be sent, or
    // TX_SUPPRESSED. Only call commit() when the frame actually goes out, so
    // a refusal further down does not advance the state.
    // fix_mature: has the receiver been tracking long enough, with enough
    // satellites, for a DISPLACEMENT to mean travel rather than scatter? A
    // continuously powered receiver is always mature; one that just woke from
    // a duty-cycle sleep is not. An immature fix can still be reported -- it
    // is the best position available and the marker should not go stale -- but
    // it can never be read as movement, because the post-reacquisition scatter
    // between two such fixes exceeds TX_MIN_DISTANCE_M on a desk.
    // `speed_moving` is the caller's verdict from the receiver's own ground
    // speed, already thresholded. Passed in rather than computed here so the
    // threshold and the "does this module even report speed" fallback live
    // with the hardware, and this stays unit-free and testable.
    //
    // It is OR'd with the distance test, not substituted for it. Speed
    // catches "just started moving" on the first fix, with no distance to
    // accumulate first -- that is what removes the dead zone. Distance still
    // catches a slow creep that never breaks the speed threshold.
    TxReason decide(int32_t lat_e7, int32_t lon_e7, double now_s,
                    bool fix_mature = true, bool speed_moving = false) const;
    void commit(int32_t lat_e7, int32_t lon_e7, double now_s,
                bool fix_mature = true, bool speed_moving = false);

    uint32_t sent() const { return sent_; }
    uint32_t suppressed() const { return suppressed_; }
    bool moving() const { return moving_; }

    // The displacement threshold currently in force.
    double min_distance_m() const { return min_distance_m_; }

    // Whether a displacement between fixes may, by itself, declare movement.
    // True until the receiver proves it reports ground speed; from then on
    // speed is the authority and distance is ignored. Measured on a parked
    // bench tracker indoors (2026-12-10): the position drifted 20-45 m a
    // minute at HDOP 1.1-1.5 while the receiver's Doppler speed read 0.00,
    // so the distance test reported a stationary tracker as moving and ATAK
    // drew it walking across the map.
    void set_distance_counts(bool v) { distance_counts_ = v; }
    bool distance_counts() const { return distance_counts_; }

    // Raise the threshold for a duty-cycled receiver. Called when duty
    // cycling is configured, because that is exactly when consecutive fixes
    // stop being consecutive observations of one solution.
    void set_min_distance_m(double m) {
        min_distance_m_ = m > 1.0 ? m : 1.0;   // guard, not trust
    }

    // The largest displacement ever seen between two consecutive mature
    // fixes, in metres.
    //
    // On a bench where the tracker is KNOWN to be stationary this is the
    // scatter, and so it is the evidence for whatever the threshold above
    // should be. In the field it is indistinguishable from real travel, so it
    // is a diagnostic and never an input to any decision.
    uint32_t max_move_m() const { return (uint32_t)(max_move_m_ + 0.5); }

    // Counts suppressed REPORT SLOTS, not calls.
    //
    // decide() runs on every fix, which is every loop iteration -- thousands
    // of times a second -- so a counter that incremented per suppressed call
    // measured the loop rate and nothing else. On 2026-11-22 a node that had
    // withheld a few dozen reports read 24,823,552, and the provisioning
    // client is what surfaced it.
    //
    // A slot is TX_MOVING_INTERVAL_S wide and is consumed by whichever
    // happens in it, a send or a suppression, so sent() + suppressed() is
    // the number of slots elapsed. That makes the pair the right numerator
    // and denominator for an airtime-saving claim; per-call counts are not
    // comparable to anything.
    void note_suppressed(double now_s) {
        if (have_slot_ && now_s - last_slot_s_ < TX_MOVING_INTERVAL_S) return;
        have_slot_ = true;
        last_slot_s_ = now_s;
        suppressed_++;
    }

    // How long a receiver should hold the marker. Must cover the SLOWEST
    // report we might make, or a stationary tracker's marker expires between
    // heartbeats and flickers off the map.
    static uint32_t stale_s() { return (uint32_t)(TX_HEARTBEAT_S * 2.0); }

 private:
    bool have_last_;
    int32_t last_lat_e7_, last_lon_e7_;
    double last_sent_s_;
    bool moving_;
    double min_distance_m_;
    bool distance_counts_ = true;
    // MUTABLE so decide() can record it while staying const. decide() is
    // where the comparison actually happens every cycle; commit() only runs
    // when a position goes out, and skips the distance entirely for an
    // immature heartbeat, so tracking it there alone left this reading 0
    // after 18 cycles and justified nothing.
    //
    // Safe to touch from a method called thousands of times a second only
    // because a MAXIMUM is idempotent: the same fix recorded repeatedly gives
    // the same answer. A counter here would be the bug that made
    // `Positions Suppressed` read 24,823,552.
    mutable double max_move_m_;
    // The slot clock, shared by sends and suppressions so the two counts
    // partition the same timeline rather than drifting apart.
    bool have_slot_;
    double last_slot_s_;
    uint32_t sent_, suppressed_;
};

}  // namespace meshrelay
