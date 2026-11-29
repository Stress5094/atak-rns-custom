// The neighbour Bloom filter from relay.py.
//
// This is the gate the whole relay budget rests on: a node relays only when it
// reaches somebody the sender could not. In a single radio cell nobody extends
// coverage, so nothing relays -- which is what keeps flooding free until the
// group actually splits. Without this test every node relays everything, which
// relay.py measures at 83.8% duty for 16 nodes against 5.8% for no relaying.
//
// 8 bytes and two hashes puts the false-positive rate near 15% at 16
// neighbours. A false positive reads as "you already cover that node", i.e. a
// MISSED relay, which the next position report repairs -- the safe direction.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace meshrelay {

static const size_t DIGEST_BYTES = 8;
static const size_t DIGEST_HASHES = 2;

// `ids` are node ids as lowercase hex strings ("a1b2c3") -- relay.py hashes
// the STRING, not the three raw bytes.
void digest_build(const char *const *ids, size_t n_ids,
                  uint8_t out[DIGEST_BYTES]);

// True means `node_id` MAY be in the filter; false is certain.
// A digest of the wrong size, or none at all, reads as "covers nothing" so an
// unusable digest cannot silence relaying altogether -- the coverage test then
// falls back to the delay and the token bucket.
bool digest_contains(const uint8_t *digest, size_t digest_len,
                     const char *node_id);

}  // namespace meshrelay
