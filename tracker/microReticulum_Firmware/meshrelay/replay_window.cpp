#include "replay_window.h"
#include "SHA256.h"
#include <string.h>

namespace meshrelay {

static const char FLOORS_MAGIC[4] = {'P', 'F', 'L', '2'};
static const char FLOORS_PREFIX[] = "atakrns-peer-floors-v2";

static void floors_check(const uint8_t *rec, size_t n, uint8_t out[4]) {
    SHA256 h;
    uint8_t d[32];
    h.reset();
    h.update(FLOORS_PREFIX, sizeof(FLOORS_PREFIX) - 1);
    h.update(rec, n);
    h.finalize(d, sizeof(d));
    memcpy(out, d, 4);
}

void PeerFloors::load(const uint8_t *rec, size_t len, const uint8_t key_tag[2]) {
    n_ = 0;
    dirty_ = false;
    key_tag_[0] = key_tag[0];
    key_tag_[1] = key_tag[1];
    if (!rec || len < 11) return;
    if (memcmp(rec, FLOORS_MAGIC, 4) != 0) return;
    if (rec[4] != key_tag[0] || rec[5] != key_tag[1]) return;
    const size_t n = rec[6];
    if (n > PEER_FLOORS_MAX || len != 7 + 5 * n + 4) return;
    uint8_t c[4];
    floors_check(rec, 7 + 5 * n, c);
    if (memcmp(c, rec + 7 + 5 * n, 4) != 0) return;
    for (size_t i = 0; i < n; i++) {
        const uint8_t *p = rec + 7 + 5 * i;
        memcpy(e_[i].origin, p, 3);
        e_[i].epoch = (uint16_t)((p[3] << 8) | p[4]);
    }
    n_ = n;
}

bool PeerFloors::get(const uint8_t origin[3], uint16_t *epoch) const {
    for (size_t i = 0; i < n_; i++) {
        if (memcmp(e_[i].origin, origin, 3) == 0) {
            *epoch = e_[i].epoch;
            return true;
        }
    }
    return false;
}

void PeerFloors::record(const uint8_t origin[3], uint16_t epoch) {
    size_t i = 0;
    while (i < n_ && memcmp(e_[i].origin, origin, 3) != 0) i++;
    Entry e;
    memcpy(e.origin, origin, 3);
    e.epoch = epoch;
    if (i < n_) {
        if (e_[i].epoch >= epoch) return;          // never lowers, no write
        memmove(&e_[i], &e_[i + 1], (n_ - i - 1) * sizeof(Entry));
        n_--;
    } else if (n_ == PEER_FLOORS_MAX) {
        memmove(&e_[0], &e_[1], (n_ - 1) * sizeof(Entry));   // evict oldest
        n_--;
    }
    e_[n_++] = e;
    dirty_ = true;
}

size_t PeerFloors::serialize(uint8_t *out, size_t cap) const {
    const size_t len = 7 + 5 * n_ + 4;
    if (cap < len) return 0;
    memcpy(out, FLOORS_MAGIC, 4);
    out[4] = key_tag_[0];
    out[5] = key_tag_[1];
    out[6] = (uint8_t)n_;
    for (size_t i = 0; i < n_; i++) {
        uint8_t *p = out + 7 + 5 * i;
        memcpy(p, e_[i].origin, 3);
        p[3] = (uint8_t)(e_[i].epoch >> 8);
        p[4] = (uint8_t)(e_[i].epoch & 0xFF);
    }
    floors_check(out, 7 + 5 * n_, out + 7 + 5 * n_);
    return len;
}

// -- 128-bit window helpers -------------------------------------------------

static void shift_in(uint64_t b[2], uint32_t shift) {
    // Move every recorded seq `shift` places further from `high`, then mark
    // the new high itself.
    if (shift >= 128) {
        b[0] = b[1] = 0;
    } else if (shift >= 64) {
        b[1] = b[0] << (shift - 64);
        b[0] = 0;
    } else if (shift > 0) {
        b[1] = (b[1] << shift) | (b[0] >> (64 - shift));
        b[0] <<= shift;
    }
    b[0] |= 1;
}

static bool test_bit(const uint64_t b[2], uint32_t i) {
    return (b[i >> 6] >> (i & 63)) & 1;
}

static void set_bit(uint64_t b[2], uint32_t i) { b[i >> 6] |= (uint64_t)1 << (i & 63); }
static void clear_bit(uint64_t b[2], uint32_t i) { b[i >> 6] &= ~((uint64_t)1 << (i & 63)); }

ReplayWindow::ReplayWindow(PeerFloors *floors) : clock_(0), floors_(floors) {
    memset(s_, 0, sizeof(s_));
}

ReplayWindow::Slot *ReplayWindow::find(const uint8_t origin[3]) {
    for (size_t i = 0; i < REPLAY_ORIGINS; i++)
        if (s_[i].used_at && memcmp(s_[i].origin, origin, 3) == 0) return &s_[i];
    return 0;
}

ReplayWindow::Slot *ReplayWindow::claim(const uint8_t origin[3]) {
    Slot *victim = &s_[0];
    for (size_t i = 0; i < REPLAY_ORIGINS; i++) {
        if (!s_[i].used_at) { victim = &s_[i]; break; }
        if (s_[i].used_at < victim->used_at) victim = &s_[i];
    }
    // An evicted origin is simply re-learned, against its floor if it has one.
    memset(victim, 0, sizeof(*victim));
    memcpy(victim->origin, origin, 3);
    return victim;
}

size_t ReplayWindow::size() const {
    size_t n = 0;
    for (size_t i = 0; i < REPLAY_ORIGINS; i++) if (s_[i].used_at) n++;
    return n;
}

ReplayVerdict ReplayWindow::check(const uint8_t origin[3], uint16_t epoch,
                                  uint16_t seq) {
    if (++clock_ == 0) clock_ = 1;   // 0 marks a free slot
    Slot *st = find(origin);
    if (!st) {
        uint16_t floor = 0;
        const bool has_floor = floors_ && floors_->get(origin, &floor);
        if (has_floor && epoch < floor) return REPLAY_REJECT;
        st = claim(origin);
        st->epoch = epoch;
        st->high = seq;
        st->bits[0] = 1;
        st->used_at = clock_;
        if (floors_ && (!has_floor || epoch > floor)) floors_->record(origin, epoch);
        return REPLAY_ACCEPT;
    }
    st->used_at = clock_;
    if (epoch == st->epoch) {
        if (seq > st->high) {
            shift_in(st->bits, (uint32_t)(seq - st->high));
            st->high = seq;
            return REPLAY_ACCEPT;
        }
        const uint32_t back = (uint32_t)(st->high - seq);
        if (back >= REPLAY_WINDOW) return REPLAY_REJECT;
        if (test_bit(st->bits, back)) return REPLAY_DUPLICATE;
        set_bit(st->bits, back);
        return REPLAY_ACCEPT;
    }
    if (epoch > st->epoch) {
        // The peer restarted: start a fresh window in its new epoch.
        st->epoch = epoch;
        st->high = seq;
        st->bits[0] = 1;
        st->bits[1] = 0;
        if (floors_) floors_->record(origin, epoch);
        return REPLAY_ACCEPT;
    }
    return REPLAY_REJECT;
}

void ReplayWindow::forget(const uint8_t origin[3], uint16_t epoch,
                          uint16_t seq) {
    Slot *st = find(origin);
    if (!st || st->epoch != epoch || seq > st->high) return;
    const uint32_t back = (uint32_t)(st->high - seq);
    if (back < REPLAY_WINDOW) clear_bit(st->bits, back);
}

}  // namespace meshrelay
