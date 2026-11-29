// The coordinator: one object the firmware hands every received mesh frame to,
// and polls for anything to transmit.
//
// Deliberately free of RNS and Arduino types, with the clock passed in, so the
// whole thing runs under the host test suite -- the same property that makes
// rtak's mesh.py / relay.py testable on a desktop. The firmware adapter is a
// thin shim over this.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "beacon.h"
#include "kdf.h"
#include "mesh_frame.h"
#include "neighbour_table.h"
#include "relay_policy.h"
#include "relay_queue.h"
#include "seen_cache.h"

namespace meshrelay {

// Inner frame type nibbles, beyond the ones relay_policy.h already names.
static const uint8_t T_ZXML = 0x1;
static const uint8_t T_ZCOMPACT = 0x7;
static const uint8_t T_PARTIAL = 0x8;
static const uint8_t T_BUNDLE = 0xA;
static const uint8_t T_ACK = 0x5;
static const uint8_t T_COMPACT_X = 0xB;
static const uint8_t T_ZCOMPACT_X = 0xC;

// What a SENDER stamps on a frame of this class, and therefore what a receiver
// compares against to tell "I can reach that radio" from "somebody is reaching
// it for me". A fixed cap per class is load-bearing: a per-frame cap would
// make that inference unknowable and let a two-hop node into the neighbour
// digest.
uint8_t hops_for(const uint8_t *frame, size_t len);

// A frame still carrying its full cap has been through nobody.
inline bool heard_directly(const Inbound &in) {
    return in.hops >= hops_for(in.frame, in.frame_len);
}

// (msg_id, fragment count) for a fragment; (-1, 1) for anything else. A relay
// never reassembles -- it forwards fragments blind -- but it decides for the
// whole message at once, because half a relayed drawing cannot be reassembled
// by anyone and the airtime is spent regardless.
void message_shape(const uint8_t *frame, size_t len,
                   int32_t *msg_id, uint32_t *fragments);

struct Stats {
    uint32_t unauthenticated;
    uint32_t own_frames;
    uint32_t duplicates;
    uint32_t delivered;
    uint32_t relays_scheduled;
    uint32_t relays_sent;
    uint32_t beacons_sent;
};

class MeshRelay {
 public:
    MeshRelay();

    // `name` is the DEVICE identity, available whether or not anything else is
    // running -- which is the point: when the app is what is broken you still
    // need to know which physical radio you are talking to.
    void begin(const uint8_t key[KEY_BYTES], const uint8_t origin[ORIGIN_LEN],
               const char *name, double now_s);

    void set_airtime_fn(AirtimeFn fn) { airtime_ = fn; }
    void set_jitter_fn(JitterFn fn) { jitter_ = fn; }

    // One received mesh frame (the RNS packet's PAYLOAD, not the raw radio
    // frame). Returns true when it authenticated and is new, i.e. the inner
    // frame in `*inbound` should be delivered upward. Relay scheduling,
    // duplicate suppression and neighbour bookkeeping all happen here, in the
    // order rns_bridge._on_rns_packet_received uses.
    bool on_frame(const uint8_t *payload, size_t len,
                  bool has_snr, double snr, double now_s, Inbound *inbound);

    // Anything due to go on the air: a scheduled relay first, then our own
    // beacon when its interval is up. Call often.
    bool poll(double now_s, uint8_t *out, size_t out_cap, size_t *out_len);

    // Wrap one of our own frames for transmission, stamping the hop cap its
    // class gets.
    bool originate(const uint8_t *frame, size_t frame_len, double now_s,
                   uint8_t *out, size_t out_cap, size_t *out_len);

    const Stats &stats() const { return stats_; }
    NeighbourTable &neighbours() { return neighbours_; }
    RelayPolicy &policy() { return policy_; }
    bool ready() const { return ready_; }

    // Bench hook (MESHRELAY_PAIR_TEST). Builds a beacon on demand, bypassing
    // the interval, so an instrument can own the timing of both frames in a
    // pair. Production must NOT call this: last_beacon_s_ is left untouched,
    // so a caller that used it as the real beacon would keep the scheduled one
    // due as well and double the beacon rate.
    bool build_beacon_now(double now_s, uint8_t *out, size_t cap, size_t *len) {
        return build_beacon(now_s, out, cap, len);
    }

 private:
    // ONE source of envelope sequence numbers, consumed exactly once per
    // wrapped frame. Every wrap must take its seq from here and nowhere else:
    // two frames sharing an (origin, epoch, seq) are indistinguishable from a
    // replay at the receiver, which drops the second silently.
    uint16_t next_seq() {
        const uint16_t s = seq_++;
        // The sequence is 16 bits. Bumping the epoch on wrap keeps the frame
        // identity unique past 65536 frames, instead of colliding with what
        // is still in a receiver's duplicate cache.
        if (seq_ == 0) epoch_++;
        return s;
    }
    bool build_beacon(double now_s, uint8_t *out, size_t cap, size_t *len);

    uint8_t key_[KEY_BYTES];
    uint8_t origin_[ORIGIN_LEN];
    char name_[32];
    uint8_t epoch_;
    uint16_t seq_;
    uint32_t beacon_seq_;   // the beacon's OWN counter, separate from the
                            // envelope's -- they are different numbers and
                            // conflating them is what caused the collision
    bool ready_;

    SeenCache seen_;
    NeighbourTable neighbours_;
    RelayPolicy policy_;
    RelayQueue queue_;
    Stats stats_;
    double last_beacon_s_;
    AirtimeFn airtime_;
    JitterFn jitter_;
};

}  // namespace meshrelay
