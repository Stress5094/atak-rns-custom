#include "mesh_relay.h"
#include "clock64.h"
#include <string.h>

namespace meshrelay {

static const uint8_t CTRL_FRAG = (uint8_t)((PROTOCOL_VERSION << 4) | T_FRAG);
static const uint8_t CTRL_BUNDLE = (uint8_t)((PROTOCOL_VERSION << 4) | T_BUNDLE);

static bool is_compact_kind(uint8_t kind) {
    // Every spelling of a compact frame counts: whether it was squeezed
    // against the dictionary, or carries generic elements, says nothing about
    // what it carries.
    return kind == T_COMPACT || kind == T_ZCOMPACT ||
           kind == T_COMPACT_X || kind == T_ZCOMPACT_X;
}

static uint8_t hops_for_depth(const uint8_t *frame, size_t len, int depth) {
    if (!frame || len == 0) return 0;
    const uint8_t kind = (uint8_t)(frame[0] & 0x0F);
    if (frame[0] == CTRL_BUNDLE) {
        // A bundle travels as far as the frames inside it, which bundle()
        // guarantees all want the same reach. One level only: bundle() refuses
        // to nest, but nothing stops a crafted frame from doing so, and
        // "recurse until the bytes run out" is not a thing to offer anyone
        // holding the group key.
        if (depth) return 0;
        if (len < 2) return 0;
        const size_t first_len = frame[1];
        if (first_len == 0 || 2 + first_len > len) return 0;
        return hops_for_depth(frame + 2, first_len, depth + 1);
    }
    if (kind == T_BEACON) return HOPS_BEACON;
    // An ack must be able to retrace any path its message could have taken.
    // This was HOPS_BEACON once, and the 2026-08-12 bench measured the cost:
    // multi-hop chats delivered, acknowledged, and still reported UNDELIVERED.
    if (kind == T_ACK || kind == T_PARTIAL) return HOPS_ONESHOT;
    if (is_compact_kind(kind)) return HOPS_POSITION;
    return HOPS_ONESHOT;   // chat, markers, drawings, routes, and fragments
}

uint8_t hops_for(const uint8_t *frame, size_t len) {
    return hops_for_depth(frame, len, 0);
}

void message_shape(const uint8_t *frame, size_t len,
                   int32_t *msg_id, uint32_t *fragments) {
    *msg_id = -1;
    *fragments = 1;
    if (len >= 5 && frame[0] == CTRL_FRAG) {
        *msg_id = (int32_t)(((uint32_t)frame[1] << 8) | frame[2]);
        uint8_t count = frame[4];
        *fragments = count < 1 ? 1 : count;
    }
}

MeshRelay::MeshRelay()
    : epoch_(0), tx_stopped_(false), tx_blocked_(false), persist_epoch_(0), seq_(0),
      beacon_seq_(0), ready_(false), policy_(0, 0),
      last_beacon_s_(0.0), airtime_(0), jitter_(0) {
    memset(key_, 0, sizeof(key_));
    memset(origin_, 0, sizeof(origin_));
    memset(name_, 0, sizeof(name_));
    memset(&stats_, 0, sizeof(stats_));
}

void MeshRelay::begin(const uint8_t key[KEY_BYTES],
                      const uint8_t origin[ORIGIN_LEN],
                      const char *name, double now_s, uint32_t epoch) {
    memcpy(key_, key, KEY_BYTES);
    epoch_ = epoch;
    seq_ = 0;
    tx_stopped_ = epoch_ >= EPOCH_SPACE;
    memcpy(origin_, origin, ORIGIN_LEN);
    if (name) {
        strncpy(name_, name, sizeof(name_) - 1);
        name_[sizeof(name_) - 1] = '\0';
    }
    policy_ = RelayPolicy(airtime_, jitter_);
    policy_.start(now_s);
    // Beacon the first time poll() runs rather than a full interval later: a
    // node nobody has heard a beacon from is a node nobody will relay for.
    last_beacon_s_ = now_s - BEACON_INTERVAL_S;
    ready_ = true;
}

bool MeshRelay::on_frame(const uint8_t *payload, size_t len,
                         bool has_snr, double snr, double now_s,
                         Inbound *inbound) {
    if (!ready_) return false;
    if (is_legacy_mesh(payload, len)) {
        // A peer on frame format 1. Not noise: it needs updating, and saying
        // so beats letting it look like a wrong passphrase.
        stats_.legacy_frames++;
        return false;
    }
    if (!unwrap(key_, payload, len, inbound)) {
        // Noise, a foreign network and a forgery are indistinguishable here,
        // and the caller must not act on any of them.
        stats_.unauthenticated++;
        return false;
    }

    FrameId id;
    memcpy(id.origin, inbound->origin, ORIGIN_LEN);
    id.epoch = inbound->epoch;
    id.seq = inbound->seq;

    if (memcmp(inbound->origin, origin_, ORIGIN_LEN) == 0) {
        // Our own transmission, heard back. Since relaying exists this is also
        // free passive acknowledgement: hearing our own frame return means a
        // neighbour relayed it, which is proof the hop happened without a
        // single byte spent asking.
        queue_.cancel(id);
        stats_.own_frames++;
        return false;
    }

    // The replay window first, and only now that the tag verified. Behind the
    // window or from an older epoch: dropped outright. Heard before: the
    // same as a duplicate below.
    const ReplayVerdict rv = replay_.check(inbound->origin, inbound->epoch,
                                           inbound->seq);
    if (rv == REPLAY_REJECT) {
        stats_.replayed++;
        return false;
    }

    const uint32_t now_ms = ms32(now_s);
    if (!seen_.check(id, now_ms) || rv == REPLAY_DUPLICATE) {
        // Heard twice means it is already circulating, so a relay of ours
        // would add nothing.
        queue_.cancel(id);
        stats_.duplicates++;
        return false;
    }

    // Only a DIRECT sighting may enter the neighbour table -- that is what
    // separates "I can reach that radio" from "somebody is reaching it for
    // me", which the whole coverage test depends on being told apart.
    if (heard_directly(*inbound))
        neighbours_.note_direct(inbound->origin, now_s);

    if (inbound->kind == T_BEACON) {
        Beacon b;
        if (decode_beacon(inbound->frame, inbound->frame_len, &b))
            neighbours_.note_digest(inbound->origin, b.digest, b.digest_len,
                                    now_s);
    }

    const bool covered =
        neighbours_.sender_covers_our_neighbours(inbound->origin, now_s);

    int32_t msg_id; uint32_t fragments;
    message_shape(inbound->frame, inbound->frame_len, &msg_id, &fragments);

    Decision d = policy_.decide(inbound->hops, inbound->kind, len,
                                has_snr, snr, covered, now_s,
                                msg_id, fragments);
    if (d.relay && !tx_blocked_) {
        uint8_t fwd[MAX_FRAME + OVERHEAD];
        size_t fwd_len = 0;
        if (forward(key_, payload, len, fwd, sizeof(fwd), &fwd_len)) {
            // Scheduled, not sent: a nearer node's transmission arriving first
            // cancels this one, which is what stops a single radio cell
            // relaying the same frame once per node.
            if (queue_.schedule(id, fwd, fwd_len, now_s + d.delay_s))
                stats_.relays_scheduled++;
        }
    }

    stats_.delivered++;
    return true;
}

bool MeshRelay::build_beacon(double now_s, uint8_t *out, size_t cap,
                             size_t *len) {
    uint8_t digest[DIGEST_BYTES];
    neighbours_.build_own_digest(digest, now_s);
    uint8_t inner[128];
    size_t inner_len = 0;
    if (!encode_beacon_simple(beacon_seq_++, name_, digest,
                              inner, sizeof(inner), &inner_len))
        return false;
    // HOPS_BEACON, and it is a floor the receiver re-enforces: flooding
    // beacons would make every node look adjacent to every other and destroy
    // the coverage test the entire budget depends on.
    uint16_t epoch, seq;
    if (!next_frame_id(&epoch, &seq)) return false;
    return wrap(key_, origin_, epoch, seq, HOPS_BEACON, inner,
                inner_len, out, cap, len);
}

bool MeshRelay::poll(double now_s, uint8_t *out, size_t out_cap,
                     size_t *out_len) {
    if (!ready_) return false;
    neighbours_.expire(now_s);
    if (tx_blocked_) return false;

    // A relay first: its cancellation window has already been waited out, and
    // somebody else's traffic that is due should not queue behind our beacon.
    if (queue_.due(now_s, out, out_cap, out_len)) {
        stats_.relays_sent++;
        return true;
    }
    if (now_s - last_beacon_s_ >= BEACON_INTERVAL_S) {
        // Jittered, so a group of nodes that started together does not key up
        // together for ever.
        last_beacon_s_ = now_s + (jitter_ ? jitter_() : 0.0);
        if (build_beacon(now_s, out, out_cap, out_len)) {
            stats_.beacons_sent++;
            return true;
        }
    }
    return false;
}

bool MeshRelay::originate(const uint8_t *frame, size_t frame_len, double now_s,
                          uint8_t *out, size_t out_cap, size_t *out_len) {
    (void)now_s;
    if (!ready_ || !frame || !frame_len) return false;
    const uint8_t hops = hops_for(frame, frame_len);
    uint16_t epoch, seq;
    if (!next_frame_id(&epoch, &seq)) return false;
    return wrap(key_, origin_, epoch, seq, hops, frame, frame_len,
                out, out_cap, out_len);
}

}  // namespace meshrelay
