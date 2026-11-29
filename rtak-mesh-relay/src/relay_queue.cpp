#include "relay_queue.h"
#include <string.h>

namespace meshrelay {

size_t RelayQueue::find(const FrameId &id) const {
    for (size_t i = 0; i < count_; i++)
        if (frame_id_eq(q_[i].id, id)) return i;
    return MAX_RELAY_PENDING;
}

void RelayQueue::erase(size_t i) {
    for (size_t j = i; j + 1 < count_; j++) q_[j] = q_[j + 1];
    count_--;
}

bool RelayQueue::schedule(const FrameId &id, const uint8_t *packet, size_t len,
                          double send_after_s) {
    if (len > sizeof(q_[0].packet)) return false;
    size_t at = find(id);
    if (at != MAX_RELAY_PENDING) {       // re-scheduling the same frame
        q_[at].send_after_s = send_after_s;
        q_[at].len = len;
        memcpy(q_[at].packet, packet, len);
        return true;
    }
    if (count_ == MAX_RELAY_PENDING) {   // drop the oldest
        erase(0);
        dropped_++;
    }
    Pending &p = q_[count_++];
    p.id = id;
    p.send_after_s = send_after_s;
    p.len = len;
    memcpy(p.packet, packet, len);
    return true;
}

bool RelayQueue::cancel(const FrameId &id) {
    size_t at = find(id);
    if (at == MAX_RELAY_PENDING) return false;
    erase(at);
    cancelled_++;
    return true;
}

bool RelayQueue::due(double now_s, uint8_t *out, size_t out_cap,
                     size_t *out_len) {
    for (size_t i = 0; i < count_; i++) {
        if (now_s < q_[i].send_after_s) continue;
        if (q_[i].len > out_cap) { erase(i); return false; }
        memcpy(out, q_[i].packet, q_[i].len);
        if (out_len) *out_len = q_[i].len;
        erase(i);
        return true;
    }
    return false;
}

}  // namespace meshrelay
