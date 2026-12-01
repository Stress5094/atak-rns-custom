// Mechanism 3: a relay is SCHEDULED, not sent, and cancelled if the same
// frame is heard from anyone else first. That passive cancellation is what
// keeps a single radio cell from relaying the same frame once per node.
//
// A relay goes back out on the link it was HEARD on, not this node's own
// preferred link -- it is somebody else's traffic being put back on the same
// channel it arrived on, not a message this node originated.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "mesh_frame.h"
#include "seen_cache.h"

namespace meshrelay {

static const size_t MAX_RELAY_PENDING = 32;   // rns_bridge._MAX_RELAY_PENDING

class RelayQueue {
 public:
    RelayQueue() : count_(0), cancelled_(0), dropped_(0) {}

    // Schedule `packet` (already hop-decremented by forward()) to go out at
    // now_s + delay_s. Oldest is dropped when full, as the Python's
    // OrderedDict does.
    bool schedule(const FrameId &id, const uint8_t *packet, size_t len,
                  double send_after_s);

    // Someone else already put this frame back on the air, so ours would be
    // pure duplication.
    bool cancel(const FrameId &id);

    // The next relay whose moment has come, or false. Removes it.
    bool due(double now_s, uint8_t *out, size_t out_cap, size_t *out_len);

    size_t pending() const { return count_; }
    uint32_t cancelled() const { return cancelled_; }
    uint32_t dropped() const { return dropped_; }

 private:
    struct Pending {
        FrameId id;
        double send_after_s;
        size_t len;
        uint8_t packet[MAX_FRAME + OVERHEAD];
    };
    Pending q_[MAX_RELAY_PENDING];
    size_t count_;
    uint32_t cancelled_, dropped_;
    size_t find(const FrameId &id) const;
    void erase(size_t i);
};

}  // namespace meshrelay
