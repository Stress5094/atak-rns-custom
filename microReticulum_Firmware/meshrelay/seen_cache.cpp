#include "seen_cache.h"
#include <string.h>

namespace meshrelay {

bool frame_id_eq(const FrameId &a, const FrameId &b) {
    return a.epoch == b.epoch && a.seq == b.seq &&
           memcmp(a.origin, b.origin, 3) == 0;
}

size_t SeenCache::find(const FrameId &id) const {
    for (size_t i = 0; i < count_; i++) {
        const Entry &e = ring_[(head_ + i) % MAX_SEEN];
        if (frame_id_eq(e.id, id)) return (head_ + i) % MAX_SEEN;
    }
    return MAX_SEEN;
}

void SeenCache::prune(uint32_t now_ms) {
    while (count_) {
        const Entry &e = ring_[head_];
        // Unsigned subtraction, so a millisecond counter that wraps still
        // yields a correct elapsed time.
        if ((uint32_t)(now_ms - e.at_ms) < SEEN_TTL_MS) break;
        head_ = (head_ + 1) % MAX_SEEN;
        count_--;
    }
}

bool SeenCache::check(const FrameId &id, uint32_t now_ms) {
    prune(now_ms);
    if (find(id) != MAX_SEEN) return false;
    if (count_ == MAX_SEEN) {        // full: drop the oldest
        head_ = (head_ + 1) % MAX_SEEN;
        count_--;
    }
    size_t slot = (head_ + count_) % MAX_SEEN;
    ring_[slot].id = id;
    ring_[slot].at_ms = now_ms;
    count_++;
    return true;
}

void SeenCache::forget(const FrameId &id) {
    size_t at = find(id);
    if (at == MAX_SEEN) return;
    // Compact the ring so insertion order is preserved for pruning.
    size_t idx = (at + MAX_SEEN - head_) % MAX_SEEN;
    for (size_t i = idx; i + 1 < count_; i++) {
        ring_[(head_ + i) % MAX_SEEN] = ring_[(head_ + i + 1) % MAX_SEEN];
    }
    count_--;
}

}  // namespace meshrelay
