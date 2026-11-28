// The link beacon -- cot_codec.encode_beacon / decode_beacon.
//
//   [ctrl 1][seq 4][L callsign][L name][L digest]
//   then, only when present and in THIS fixed order:
//   [L heard][L position][L fix]
//   then optional random padding (diagnostic size ladder only)
//
// Every length is a single byte. `node_id` is deliberately NOT on the wire:
// the mesh envelope already carries an authenticated sender, and a copy here
// could only ever be checked against it -- 7 bytes saved on the frame every
// node sends most often.
//
// WHY A TRACKER NEEDS THIS AT ALL: the beacon is where a node advertises its
// neighbour digest. Without it, peers cannot run the coverage test and will
// relay on this node's behalf far more eagerly than the channel affords.
//
// Decoding is deliberately TOLERANT. An older sender's beacon simply stops
// early, and a padded one has random bytes where later fields would be, so a
// failure to read a trailing field is the ordinary case, not an error. Only a
// truncated sequence number is fatal.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "digest.h"

namespace meshrelay {

static const uint8_t T_BEACON_NIBBLE = 0x3;
static const uint8_t CTRL_BEACON = (uint8_t)((15 << 4) | T_BEACON_NIBBLE);
static const size_t HEARD_TAG_LEN = 2;
static const size_t BEACON_FIX_LEN = 12;

inline bool is_beacon(const uint8_t *f, size_t n) {
    return n > 0 && f[0] == CTRL_BEACON;
}

// Variable fields point INTO the caller's frame -- nothing is copied, and the
// frame must outlive the Beacon.
struct Beacon {
    uint32_t seq;
    const char *callsign; size_t callsign_len;   // null when absent or empty
    const char *name;     size_t name_len;
    const uint8_t *digest; size_t digest_len;
    const uint8_t *heard;  size_t heard_len;     // heard_len / 2 tags
    const uint8_t *position; size_t position_len;
    bool has_fix;
    int32_t fix_lat_e7, fix_lon_e7;              // 1e-7 degrees
    uint32_t fix_time;                           // epoch seconds
};

// Build a beacon. `callsign`/`name` may be null. `digest` may be null.
// `pad_to` > the natural length appends that many bytes from `pad_src` (the
// diagnostic size ladder; pass 0 for a normal beacon). Returns false if it
// will not fit.
bool encode_beacon(uint32_t seq,
                   const char *callsign, const char *name,
                   const uint8_t *digest, size_t digest_len,
                   const uint8_t *heard, size_t heard_len,
                   const uint8_t *position, size_t position_len,
                   const uint8_t *fix, size_t fix_len,
                   size_t pad_to, const uint8_t *pad_src,
                   uint8_t *out, size_t out_cap, size_t *out_len);

// Convenience: what a Phase 1 tracker actually sends.
bool encode_beacon_simple(uint32_t seq, const char *name,
                          const uint8_t digest[DIGEST_BYTES],
                          uint8_t *out, size_t out_cap, size_t *out_len);

// False only when this is not a beacon, or its sequence number is truncated.
bool decode_beacon(const uint8_t *frame, size_t len, Beacon *out);

}  // namespace meshrelay
