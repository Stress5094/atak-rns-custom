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
#include "replay_window.h"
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
    uint32_t replayed;        // verified, but behind the replay window
    uint32_t legacy_frames;   // frame format 1: a peer that needs updating
};

class MeshRelay {
 public:
    MeshRelay();

    // `name` is the DEVICE identity, available whether or not anything else is
    // running -- which is the point: when the app is what is broken you still
    // need to know which physical radio you are talking to.
    // `epoch` is this boot's claimed counter (node_identity.h), already
    // persisted by the caller. Nonces stay unique only if every boot passes a
    // value no earlier boot used.
    void begin(const uint8_t key[KEY_BYTES], const uint8_t origin[ORIGIN_LEN],
               const char *name, double now_s, uint32_t epoch = 0);
    // Called when a seq wrap moves to a new epoch mid-run, with the new value.
    // It must persist it (a later boot has to start above it) and return
    // whether that stuck; false stops transmission, as on the phone.
    typedef bool (*EpochPersistFn)(uint32_t epoch);
    void set_epoch_persist_fn(EpochPersistFn fn) { persist_epoch_ = fn; }
    // Where each peer's newest epoch is remembered across a reboot. Optional;
    // without it the replay window starts empty at every boot.
    void set_peer_floors(PeerFloors *floors) { replay_.set_floors(floors); }
    // True once this node must not transmit: the epoch space is used up (the
    // next boot takes a new origin) or a mid-run epoch could not be saved.
    bool tx_stopped() const { return tx_stopped_; }
    // Receive only: no beacons, positions or relays. For a node still on the
    // built-in placeholder passphrase, whose key anyone with the source can
    // derive, so anything it sent would be readable by anyone.
    void set_tx_blocked(bool blocked) { tx_blocked_ = blocked; }
    bool tx_blocked() const { return tx_blocked_; }
    uint32_t epoch() const { return epoch_; }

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
    // Allocate the next (epoch, seq). False when transmission must stop.
    bool next_frame_id(uint16_t *epoch, uint16_t *seq) {
        if (tx_stopped_ || tx_blocked_) return false;
        *epoch = (uint16_t)epoch_;
        *seq = seq_++;
        // The sequence is 16 bits. A wrap moves to the next epoch, exactly as
        // a reboot does, and has to be persisted the same way or the next
        // boot would claim this epoch again.
        if (seq_ == 0) {
            epoch_++;
            if (epoch_ >= EPOCH_SPACE ||
                (persist_epoch_ && !persist_epoch_(epoch_)))
                tx_stopped_ = true;
        }
        return true;
    }
    bool build_beacon(double now_s, uint8_t *out, size_t cap, size_t *len);

    uint8_t key_[KEY_BYTES];
    uint8_t origin_[ORIGIN_LEN];
    char name_[32];
    uint32_t epoch_;      // < EPOCH_SPACE while transmitting
    bool tx_stopped_;
    bool tx_blocked_;
    EpochPersistFn persist_epoch_;
    uint16_t seq_;
    uint32_t beacon_seq_;   // the beacon's OWN counter, separate from the
                            // envelope's -- they are different numbers and
                            // conflating them is what caused the collision
    bool ready_;

    SeenCache seen_;
    ReplayWindow replay_;
    NeighbourTable neighbours_;
    RelayPolicy policy_;
    RelayQueue queue_;
    Stats stats_;
    double last_beacon_s_;
    AirtimeFn airtime_;
    JitterFn jitter_;
};

}  // namespace meshrelay
