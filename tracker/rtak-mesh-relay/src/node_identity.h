// This node's mesh identity and transmit counter, persisted TOGETHER.
//
// Nonce uniqueness is "one origin never reuses an (epoch, seq) pair". Sequence
// numbers restart every boot, so the epoch has to move forward every boot and
// survive a power cut -- which means flash. Before frame format 2 nothing was
// saved: every boot started at epoch 0, and the first frames after each boot
// reused the previous boot's nonces under the same key.
//
// THE ORIGIN LIVES IN THE SAME RECORD AS THE COUNTER, and that is the point.
// A record that is missing, corrupt or wiped gives a NEW random origin with
// the counter at 0. A fresh origin is a fresh nonce space, so losing the
// counter can never mean reusing one -- the same move the phone makes when its
// counter file is lost (rns_bridge._build_mesh regenerates the node id). The
// cost is that peers see a new node after a wipe; its old marker ages out.
//
// The counter is NOT per key. It only ever goes up, across passphrases too,
// so switching A -> B -> A cannot rewind A's nonces. When it reaches
// EPOCH_SPACE the node takes a new origin rather than stopping: a tracker has
// no operator standing by to type a new passphrase.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace meshrelay {

//   offset  size  field
//   0       4     magic "MID2"
//   4       3     origin
//   7       1     zero; a non-zero byte here is a corrupt record
//   8       4     counter, big-endian
//   12      4     check, first 4 bytes of SHA-256 over a prefix and bytes 0..11
static const size_t IDENTITY_BYTES = 16;

void identity_build(const uint8_t origin[3], uint32_t counter,
                    uint8_t out[IDENTITY_BYTES]);

// True only for an exact, well-formed record whose check passes.
bool identity_load(const uint8_t *rec, size_t len, uint8_t origin_out[3],
                   uint32_t *counter_out);

enum IdentityReason {
    IDENTITY_CONTINUED = 0,   // same origin, counter advanced
    IDENTITY_NEW_NO_RECORD,   // first boot, or the record was lost or corrupt
    IDENTITY_NEW_EXHAUSTED,   // the counter space was used up
};

struct BootClaim {
    uint8_t origin[3];
    uint32_t counter;          // this boot's epoch
    IdentityReason reason;
    uint8_t record[IDENTITY_BYTES];   // what the caller must persist
};

// Claim this boot's (origin, epoch). `fresh_origin` is three random bytes from
// the hardware RNG, used only when a new identity is needed. The caller MUST
// persist out->record before transmitting anything, and must not transmit if
// that fails: otherwise the next boot claims the same epoch again.
void identity_claim_boot(const uint8_t *rec, size_t len,
                         const uint8_t fresh_origin[3], BootClaim *out);

}  // namespace meshrelay
