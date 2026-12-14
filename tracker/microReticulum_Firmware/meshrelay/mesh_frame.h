// The mesh envelope: mesh.py's wire format (frame format 2), byte for byte.
//
//   [ctrl 1][origin 3][epoch 2][seq 2][hops 1]   header, in clear
//   [ ciphertext, same length as the plaintext frame          ]
//   [ tag 4                                                   ]
//
// AAD is the WHOLE header, hops included, so nobody without the key can
// rewrite the hop count; a relay re-seals instead (forward()). The nonce is
// derived, never transmitted:
//   origin(3) || epoch(2) || seq(2) || hops(1) || 00 00 00 || FRAME_FORMAT
// `hops` in the nonce makes each re-seal of one frame a distinct nonce; the
// trailing format byte keeps format-2 nonces apart from format 1's, whose
// last byte was always zero.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "aes_ccm.h"

namespace meshrelay {

static const size_t HEADER_LEN = 9;
static const size_t AAD_LEN = HEADER_LEN;   // all of it, hops included
static const size_t TAG_LEN = CCM_TAG_LEN;
static const size_t OVERHEAD = HEADER_LEN + TAG_LEN;   // 13
static const uint8_t FRAME_FORMAT = 2;
// Under one key an origin has this many epochs; mesh.EPOCH_SPACE.
static const uint32_t EPOCH_SPACE = 65536;
static const size_t ORIGIN_LEN = 3;
static const uint8_t MAX_HOPS = 7;
static const size_t HOPS_OFFSET = HEADER_LEN - 1;

// cot_codec.CTRL_MESH == (PROTOCOL_VERSION << 4) | T_MESH.
// The version occupies the HIGH NIBBLE of one byte and is already at 15, the
// most a nibble holds, so the next bump cannot be a plain increment. Frame
// format 2 moved the envelope's TYPE instead (0x6 -> 0xE; the inner frames
// did not change).
static const uint8_t PROTOCOL_VERSION = 15;
static const uint8_t T_MESH = 0xE;
static const uint8_t CTRL_MESH = (uint8_t)((PROTOCOL_VERSION << 4) | T_MESH);
// Format 1's envelope types (sealed and clear). Never sent; recognised only so
// a status line can say a peer needs updating.
static const uint8_t LEGACY_CTRL_MESH = (uint8_t)((PROTOCOL_VERSION << 4) | 0x6);
static const uint8_t LEGACY_CTRL_CLEAR = (uint8_t)((PROTOCOL_VERSION << 4) | 0xD);

static const size_t MAX_FRAME = 512;

struct Inbound {
    uint8_t origin[ORIGIN_LEN];
    uint16_t epoch;
    uint16_t seq;
    uint8_t hops;
    uint8_t frame[MAX_FRAME];   // the decrypted inner frame
    size_t frame_len;
    uint8_t kind;               // frame[0] & 0x0F -- all the relay needs
};

inline bool is_mesh(const uint8_t *p, size_t n) {
    return n > 0 && p[0] == CTRL_MESH;
}

// cot_codec.CTRL_CLEAR: the unkeyed envelope FM peers may send. Never sent by
// this firmware; named so the raw-frame test below matches the app's.
static const uint8_t CTRL_CLEAR = (uint8_t)((PROTOCOL_VERSION << 4) | 0xF);

// mesh.is_raw_frame: is this LoRa arrival a bare mesh frame rather than an
// RNS packet? Our RNS-wrapped frames start with the RNS flags byte 0x08
// (HEADER_1, broadcast, PLAIN, DATA), so the first byte alone decides.
inline bool is_raw_frame(const uint8_t *p, size_t n) {
    return n > 0 && (p[0] == CTRL_MESH || p[0] == CTRL_CLEAR);
}

// A frame in the format-1 envelope: a peer running old firmware or app.
inline bool is_legacy_mesh(const uint8_t *p, size_t n) {
    return n > 0 && (p[0] == LEGACY_CTRL_MESH || p[0] == LEGACY_CTRL_CLEAR);
}
// The version a non-matching peer is running, for a status line.
inline uint8_t peer_version(const uint8_t *p, size_t n) {
    return n > 0 ? (uint8_t)(p[0] >> 4) : 0;
}

void derive_nonce(const uint8_t *header, uint8_t out[CCM_NONCE_LEN]);

// Build a frame. out needs plain_len + OVERHEAD bytes.
bool wrap(const uint8_t key[32], const uint8_t origin[ORIGIN_LEN],
          uint16_t epoch, uint16_t seq, uint8_t hops,
          const uint8_t *plain, size_t plain_len,
          uint8_t *out, size_t out_cap, size_t *out_len);

// Authenticate and decrypt. False for noise, foreign networks and forgeries
// alike -- the caller cannot tell them apart and must not act on any of them.
bool unwrap(const uint8_t key[32], const uint8_t *packet, size_t packet_len,
            Inbound *out);

// The same frame with one hop spent, RE-SEALED under the sender's own origin,
// epoch and seq. Never re-wraps under the relay's identity: that would erase
// the sender and break the (origin, epoch, seq) identity every node's
// duplicate suppression is keyed on. Because hops is in both the nonce and the
// AAD, the result is a fresh nonce and a tag only a key holder could make.
// False when there is nothing left to spend or the packet does not verify.
bool forward(const uint8_t key[32], const uint8_t *packet, size_t packet_len,
             uint8_t *out, size_t out_cap, size_t *out_len);

}  // namespace meshrelay
