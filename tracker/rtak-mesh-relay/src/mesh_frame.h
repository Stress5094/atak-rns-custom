// The mesh envelope: mesh.py's wire format, byte for byte.
//
//   [ctrl 1][origin 3][epoch 1][seq 2][hops 1]   header, in clear
//   [ ciphertext, same length as the plaintext frame          ]
//   [ tag 4                                                   ]
//
// AAD is the first 7 header bytes -- everything except `hops`, which a relay
// must be able to decrement. The nonce is derived, never transmitted:
//   origin(3) || epoch(1) || seq(2) || six zero bytes
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "aes_ccm.h"

namespace meshrelay {

static const size_t HEADER_LEN = 8;
static const size_t AAD_LEN = 7;     // ctrl..seq; excludes hops
static const size_t TAG_LEN = CCM_TAG_LEN;
static const size_t OVERHEAD = HEADER_LEN + TAG_LEN;   // 12
static const size_t ORIGIN_LEN = 3;
static const uint8_t MAX_HOPS = 7;
static const size_t HOPS_OFFSET = HEADER_LEN - 1;

// cot_codec.CTRL_MESH == (PROTOCOL_VERSION << 4) | T_MESH.
// The version occupies the HIGH NIBBLE of one byte and is already at 15, the
// most a nibble holds, so the next bump cannot be a plain increment.
static const uint8_t PROTOCOL_VERSION = 15;
static const uint8_t T_MESH = 0x6;
static const uint8_t CTRL_MESH = (uint8_t)((PROTOCOL_VERSION << 4) | T_MESH);

static const size_t MAX_FRAME = 512;

struct Inbound {
    uint8_t origin[ORIGIN_LEN];
    uint8_t epoch;
    uint16_t seq;
    uint8_t hops;
    uint8_t frame[MAX_FRAME];   // the decrypted inner frame
    size_t frame_len;
    uint8_t kind;               // frame[0] & 0x0F -- all the relay needs
};

inline bool is_mesh(const uint8_t *p, size_t n) {
    return n > 0 && p[0] == CTRL_MESH;
}
// The version a non-matching peer is running, for a status line.
inline uint8_t peer_version(const uint8_t *p, size_t n) {
    return n > 0 ? (uint8_t)(p[0] >> 4) : 0;
}

void derive_nonce(const uint8_t *header, uint8_t out[CCM_NONCE_LEN]);

// Build a frame. out needs plain_len + OVERHEAD bytes.
bool wrap(const uint8_t key[32], const uint8_t origin[ORIGIN_LEN],
          uint8_t epoch, uint16_t seq, uint8_t hops,
          const uint8_t *plain, size_t plain_len,
          uint8_t *out, size_t out_cap, size_t *out_len);

// Authenticate and decrypt. False for noise, foreign networks and forgeries
// alike -- the caller cannot tell them apart and must not act on any of them.
bool unwrap(const uint8_t key[32], const uint8_t *packet, size_t packet_len,
            Inbound *out);

// The same packet with one hop spent. Never re-wraps: re-encrypting under a
// relay's own origin would erase the sender and break the (origin, epoch, seq)
// identity every node's duplicate suppression is keyed on. False when there is
// nothing left to spend.
bool forward(const uint8_t *packet, size_t packet_len,
             uint8_t *out, size_t out_cap, size_t *out_len);

}  // namespace meshrelay
