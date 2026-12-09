// Duplicate suppression, keyed on (origin, epoch, seq) -- mesh.SeenCache.
//
// Two jobs in one structure: flood identity (a frame seen before is never
// relayed) and replay defence (a recording played back inside the TTL is
// dropped). Outside the TTL it is not, which is why the caller additionally
// checks a decoded event's timestamp against the clock.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace meshrelay {

static const uint32_t SEEN_TTL_MS = 300000;   // mesh.DEFAULT_SEEN_TTL_S 300.0
static const size_t MAX_SEEN = 512;           // mesh.DEFAULT_MAX_SEEN

struct FrameId {
    uint8_t origin[3];
    uint16_t epoch;
    uint16_t seq;
};
bool frame_id_eq(const FrameId &a, const FrameId &b);

class SeenCache {
 public:
    SeenCache() : head_(0), count_(0) {}

    // True the FIRST time a frame id is offered, false afterwards.
    // Never fails: failing open costs a duplicate, failing closed drops a
    // real message.
    bool check(const FrameId &id, uint32_t now_ms);

    // Drop an id so the next copy reads as new again. Needed only when a
    // receiver decides after unwrapping that it should never have heard the
    // frame -- on real hardware, only the bench's simulated deafness. Leaving
    // the id recorded would make the RELAYED copy look like a replay and be
    // dropped, which is exactly what a multi-hop test needs to see arrive.
    void forget(const FrameId &id);

    size_t size() const { return count_; }

 private:
    // A fixed ring in insertion order, so expiry walks from the oldest and
    // stops at the first live entry, as the Python does. Lookup is a linear
    // scan rather than a hash: at LoRa frame rates (a few a second at most)
    // scanning 512 six-byte keys is far below the cost of the AES-CCM
    // decrypt that precedes it, and it needs no allocator.
    struct Entry { FrameId id; uint32_t at_ms; };
    Entry ring_[MAX_SEEN];
    size_t head_;    // index of the oldest entry
    size_t count_;

    void prune(uint32_t now_ms);
    size_t find(const FrameId &id) const;   // MAX_SEEN when absent
};

}  // namespace meshrelay
