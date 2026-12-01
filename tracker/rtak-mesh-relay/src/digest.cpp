#include "digest.h"
#include "SHA256.h"
#include <string.h>

namespace meshrelay {
namespace {

static const char PREFIX[] = "atakrns-neighbour";

// Bit positions one node id sets. One SHA-256, then disjoint 16-bit slices --
// relay.py's reasoning: the digest is rebuilt on every beacon, so one hash
// beats k independent ones.
void digest_bits(const char *node_id, uint16_t bits[DIGEST_HASHES]) {
    SHA256 h;
    uint8_t out[32];
    h.reset();
    h.update(PREFIX, sizeof(PREFIX) - 1);
    h.update(node_id, strlen(node_id));
    h.finalize(out, 32);
    const uint16_t total = (uint16_t)(DIGEST_BYTES * 8);
    for (size_t i = 0; i < DIGEST_HASHES; i++) {
        uint16_t v = (uint16_t)((out[i * 2] << 8) | out[i * 2 + 1]);
        bits[i] = (uint16_t)(v % total);
    }
}

}  // namespace

void digest_build(const char *const *ids, size_t n_ids,
                  uint8_t out[DIGEST_BYTES]) {
    memset(out, 0, DIGEST_BYTES);
    for (size_t i = 0; i < n_ids; i++) {
        if (!ids[i]) continue;
        uint16_t bits[DIGEST_HASHES];
        digest_bits(ids[i], bits);
        for (size_t k = 0; k < DIGEST_HASHES; k++)
            out[bits[k] / 8] |= (uint8_t)(1 << (bits[k] % 8));
    }
}

bool digest_contains(const uint8_t *digest, size_t digest_len,
                     const char *node_id) {
    if (!digest || digest_len != DIGEST_BYTES) return false;
    uint16_t bits[DIGEST_HASHES];
    digest_bits(node_id, bits);
    for (size_t k = 0; k < DIGEST_HASHES; k++)
        if (!(digest[bits[k] / 8] & (1 << (bits[k] % 8)))) return false;
    return true;
}

}  // namespace meshrelay
