#include "relay_policy.h"
#include <string.h>

namespace meshrelay {

RelayBudget::RelayBudget(double per_minute_s, double burst_s)
    : per_minute_s_(per_minute_s),
      capacity_(burst_s > 0 ? burst_s : per_minute_s),
      tokens_(burst_s > 0 ? burst_s : per_minute_s),
      last_s_(0.0), spent_(0.0), refused_(0) {}

void RelayBudget::start(double now_s) {
    last_s_ = now_s;
    tokens_ = capacity_;
    spent_ = 0.0;
    refused_ = 0;
}

void RelayBudget::refill(double now_s) {
    double elapsed = now_s - last_s_;
    if (elapsed < 0.0) elapsed = 0.0;
    last_s_ = now_s;
    tokens_ += elapsed * per_minute_s_ / 60.0;
    if (tokens_ > capacity_) tokens_ = capacity_;
}

bool RelayBudget::charge(double airtime_s, double now_s) {
    refill(now_s);
    if (airtime_s > tokens_) { refused_++; return false; }
    tokens_ -= airtime_s;
    spent_ += airtime_s;
    return true;
}

double RelayBudget::refund(double airtime_s, double now_s) {
    refill(now_s);
    double given = capacity_ - tokens_;
    if (airtime_s < given) given = airtime_s;
    if (given <= 0.0) return 0.0;
    tokens_ += given;
    spent_ -= given;
    return given;
}

double RelayBudget::tokens(double now_s) { refill(now_s); return tokens_; }

RelayPolicy::RelayPolicy(AirtimeFn airtime, JitterFn jitter, double window_s)
    : airtime_(airtime), jitter_(jitter), window_s_(window_s),
      budget_(), msg_next_(0) {
    memset(msgs_, 0, sizeof(msgs_));
}

// Weakest signal goes first, because that node is furthest from the sender and
// its relay reaches the most ground the original did not.
double RelayPolicy::delay_for(bool has_snr, double snr) const {
    double fraction;
    if (!has_snr) {
        fraction = 0.5;
    } else {
        const double span = SNR_CEILING - SNR_FLOOR;
        fraction = (snr - SNR_FLOOR) / span;
        if (fraction < 0.0) fraction = 0.0;
        if (fraction > 1.0) fraction = 1.0;
    }
    double d = fraction * window_s_ + (jitter_ ? jitter_() : 0.0);
    return d < 0.0 ? 0.0 : d;
}

int RelayPolicy::recall(int32_t msg_id, double now_s) {
    if (msg_id < 0) return -1;
    for (size_t i = 0; i < DEFAULT_MAX_MSGS; i++) {
        if (!msgs_[i].used || msgs_[i].id != msg_id) continue;
        if (now_s - msgs_[i].at_s > DEFAULT_MSG_TTL_S) {
            msgs_[i].used = false;
            return -1;
        }
        return msgs_[i].verdict ? 1 : 0;
    }
    return -1;
}

void RelayPolicy::remember(int32_t msg_id, bool verdict, double now_s) {
    if (msg_id < 0) return;
    for (size_t i = 0; i < DEFAULT_MAX_MSGS; i++) {
        if (msgs_[i].used && msgs_[i].id == msg_id) {
            msgs_[i].verdict = verdict;
            msgs_[i].at_s = now_s;
            return;
        }
    }
    Msg &m = msgs_[msg_next_ % DEFAULT_MAX_MSGS];
    msg_next_++;
    m.id = msg_id; m.at_s = now_s; m.verdict = verdict; m.used = true;
}

Decision RelayPolicy::decide(uint8_t hops, uint8_t kind, size_t packet_len,
                             bool has_snr, double snr, bool covered,
                             double now_s, int32_t msg_id, uint32_t fragments) {
    Decision no = {false, 0.0, ""};

    if (kind == T_BEACON) {
        // Enforced here and not only at the sender: a hop count is not covered
        // by the authentication tag, so a beacon arriving with hops set is
        // either a bug or somebody probing for exactly this. Flooding beacons
        // would make every node look adjacent to every other and destroy the
        // coverage test the entire budget depends on.
        no.reason = "beacon";
        return no;
    }
    if (hops == 0) { no.reason = "hop limit"; return no; }
    if (covered) {
        // The common case, and the one the whole budget rests on: in a single
        // cell no node can extend coverage, so nothing relays.
        no.reason = "no new coverage";
        return no;
    }

    int decided = recall(msg_id, now_s);
    if (decided == 0) { no.reason = "message already refused"; return no; }
    if (decided == 1) {
        // Charged as a whole when its first fragment was decided.
        Decision yes = {true, delay_for(has_snr, snr), "relaying fragment"};
        return yes;
    }

    uint32_t frags = fragments < 1 ? 1 : fragments;
    double cost = airtime_(packet_len) * (double)frags;
    if (!budget_.charge(cost, now_s)) {
        remember(msg_id, false, now_s);
        no.reason = "over budget";
        return no;
    }
    remember(msg_id, true, now_s);
    Decision yes = {true, delay_for(has_snr, snr), "extends coverage"};
    return yes;
}

}  // namespace meshrelay
