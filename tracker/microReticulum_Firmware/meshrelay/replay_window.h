// Per-origin anti-replay window -- mesh.ReplayWindow, ported.
//
// SeenCache forgets after 300 s, so on its own a frame recorded and played
// back later than that is accepted as new: an old position re-posted, a stale
// beacon re-advertising a neighbour, and the copy relayed onward. This keeps,
// per origin, the newest epoch heard, the highest seq in it, and a bitmap of
// which of the REPLAY_WINDOW seqs below that have been heard (the IPsec/DTLS
// scheme). Called only for frames whose tag verified.
//
// Epochs are sixteen bits and never wrap under one key (the sender takes a new
// origin first), so an older epoch from a known origin has no honest cause.
//
// PeerFloors carries each origin's newest epoch across a reboot of THIS node,
// so a restart does not reopen replay of a peer's earlier boots. What remains
// open, stated rather than hidden: right after a restart, a recording from a
// peer's CURRENT epoch can be accepted once, until that peer's next genuine
// frame moves the window past it.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace meshrelay {

static const uint16_t REPLAY_WINDOW = 128;     // mesh.REPLAY_WINDOW
static const size_t REPLAY_ORIGINS = 32;       // phone keeps 256; RAM is dearer here

enum ReplayVerdict {
    REPLAY_ACCEPT = 0,
    REPLAY_DUPLICATE,    // heard before, inside the window
    REPLAY_REJECT,       // behind the window, or an older epoch
};

// Each origin's newest epoch under one key, as a record for flash.
//
//   0  4      magic "PFL2"
//   4  2      key tag: which key these epochs belong to
//   6  1      n, entries that follow (<= PEER_FLOORS_MAX)
//   7  5n     origin(3) || epoch(2, big-endian), least recently advanced first
//   .. 4      check, first 4 bytes of SHA-256 over a prefix and everything above
//
// A record under another key, or one that fails its check, loads as empty:
// no floors, which is how every origin was treated before this existed --
// never a lockout.
static const size_t PEER_FLOORS_MAX = 32;
static const size_t PEER_FLOORS_RECORD_MAX = 7 + 5 * PEER_FLOORS_MAX + 4;

class PeerFloors {
 public:
    PeerFloors() : n_(0), dirty_(false) { key_tag_[0] = key_tag_[1] = 0; }
    // Start empty under `key_tag`, then adopt `rec` if it is valid and was
    // written under the same key.
    void load(const uint8_t *rec, size_t len, const uint8_t key_tag[2]);
    bool get(const uint8_t origin[3], uint16_t *epoch) const;
    // Raise origin's floor to `epoch` (never lowers it) and mark it most
    // recently advanced. Sets dirty() when anything changed.
    void record(const uint8_t origin[3], uint16_t epoch);
    size_t serialize(uint8_t *out, size_t cap) const;
    bool dirty() const { return dirty_; }
    void clear_dirty() { dirty_ = false; }
    size_t size() const { return n_; }
 private:
    struct Entry { uint8_t origin[3]; uint16_t epoch; };
    Entry e_[PEER_FLOORS_MAX];
    size_t n_;
    uint8_t key_tag_[2];
    bool dirty_;
};

class ReplayWindow {
 public:
    explicit ReplayWindow(PeerFloors *floors = 0);
    void set_floors(PeerFloors *floors) { floors_ = floors; }
    ReplayVerdict check(const uint8_t origin[3], uint16_t epoch, uint16_t seq);
    // Clear the bit for one frame so its next copy reads as new: the bench's
    // simulated deafness, the same as SeenCache::forget.
    void forget(const uint8_t origin[3], uint16_t epoch, uint16_t seq);
    size_t size() const;
 private:
    struct Slot {
        uint8_t origin[3];
        uint16_t epoch;
        uint16_t high;
        uint64_t bits[2];     // bit i: seq (high - i) heard
        uint32_t used_at;     // LRU stamp; 0 = free
    };
    Slot s_[REPLAY_ORIGINS];
    uint32_t clock_;
    PeerFloors *floors_;
    Slot *find(const uint8_t origin[3]);
    Slot *claim(const uint8_t origin[3]);
};

}  // namespace meshrelay
