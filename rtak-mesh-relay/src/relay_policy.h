// Should this authenticated frame be forwarded, and when? -- relay.py.
//
// The default is NO. relay.py measures 16 nodes in one cell at 5.8% duty with
// no relaying, 11.0% with one relay per frame, and 83.8% if every node relays
// everything. Flooding misses the channel by a factor of fourteen, so each
// relay has to earn its airtime. Four mechanisms, in the order they matter:
//
//   1. duplicate suppression   (SeenCache, keyed on origin/epoch/seq)
//   2. coverage                (relay only if we reach somebody the sender
//                               cannot -- MPR selection, as OLSR does it)
//   3. delay with passive cancellation, weighted by signal strength
//   4. a token bucket          (a hard ceiling on relay airtime per node)
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace meshrelay {

// Hop caps by traffic class, enforced ON RECEIPT and not only at the sender,
// because `hops` is outside the authentication tag and therefore
// attacker-controlled.
static const uint8_t HOPS_BEACON = 0;    // never relayed, whatever it claims
static const uint8_t HOPS_POSITION = 2;  // replaced within the minute
static const uint8_t HOPS_ONESHOT = 3;   // chat/marker/ack: nothing supersedes

// Inner frame type nibbles the policy must recognise. The relay reads only
// frame[0] & 0x0F -- it never decodes a frame's contents.
static const uint8_t T_COMPACT = 0x0;
static const uint8_t T_BEACON = 0x3;
static const uint8_t T_FRAG = 0x2;

static const double DEFAULT_WINDOW_S = 2.0;
static const double SNR_FLOOR = -10.0;
static const double SNR_CEILING = 10.0;
static const double TIE_JITTER_S = 0.25;
static const double DEFAULT_BUDGET_S_PER_MIN = 1.5;
static const double DEFAULT_RELAY_BURST_S = 2.0;
static const double DEFAULT_MSG_TTL_S = 60.0;
static const size_t DEFAULT_MAX_MSGS = 128;

// A token bucket in seconds of airtime per minute, refilled CONTINUOUSLY --
// a bucket that resets on the minute lets a node spend its whole allowance in
// one burst at the top of every minute, the correlated key-up that beacon
// jitter exists to prevent.
class RelayBudget {
 public:
    RelayBudget(double per_minute_s = DEFAULT_BUDGET_S_PER_MIN,
                double burst_s = DEFAULT_RELAY_BURST_S);
    void start(double now_s);
    bool charge(double airtime_s, double now_s);
    // Give back airtime charged for a transmission never made. Capped at
    // capacity: a refund that overfilled the bucket would hand back airtime
    // the minute never contained.
    double refund(double airtime_s, double now_s);
    double tokens(double now_s);
    double capacity() const { return capacity_; }
    double spent() const { return spent_; }
    uint32_t refused() const { return refused_; }

 private:
    void refill(double now_s);
    double per_minute_s_, capacity_, tokens_, last_s_, spent_;
    uint32_t refused_;
};

struct Decision {
    bool relay;
    double delay_s;
    const char *reason;
};

typedef double (*AirtimeFn)(size_t packet_len);
typedef double (*JitterFn)(void);     // [0, TIE_JITTER_S)

class RelayPolicy {
 public:
    RelayPolicy(AirtimeFn airtime, JitterFn jitter = 0,
                double window_s = DEFAULT_WINDOW_S);
    RelayBudget &budget() { return budget_; }
    void start(double now_s) { budget_.start(now_s); }

    // `covered` is the coverage test's answer: true when the sender's own
    // neighbour digest already accounts for every neighbour we know, i.e. we
    // would reach nobody new. `kind` is the inner frame's type nibble.
    // msg_id < 0 means "not a fragment".
    Decision decide(uint8_t hops, uint8_t kind, size_t packet_len,
                    bool has_snr, double snr, bool covered,
                    double now_s, int32_t msg_id = -1, uint32_t fragments = 1);

 private:
    double delay_for(bool has_snr, double snr) const;
    // msg_id -> verdict, so every fragment of one message gets the same
    // answer. Half a relayed drawing is pure waste: the receiver cannot
    // reassemble it and the airtime is spent regardless.
    struct Msg { int32_t id; double at_s; bool verdict; bool used; };
    int recall(int32_t msg_id, double now_s);   // -1 unknown, 0 no, 1 yes
    void remember(int32_t msg_id, bool verdict, double now_s);

    AirtimeFn airtime_;
    JitterFn jitter_;
    double window_s_;
    RelayBudget budget_;
    Msg msgs_[DEFAULT_MAX_MSGS];
    size_t msg_next_;
};

}  // namespace meshrelay
