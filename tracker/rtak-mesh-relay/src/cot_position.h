// The one CoT frame a tracker ever needs to build: its own position.
//
// cot_codec.py encodes arbitrary CoT; this encodes exactly one shape of event
// and nothing else. Layout, read off decode_compact() which is the
// authoritative spec:
//
//   [ctrl][flags u16 BE][type idx][time 3B BE][stale_d svarint]
//   [lat i32 BE][lon i32 BE][uid len+bytes][how idx]
//   [hae svarint?][ce uvarint?][le uvarint?][callsign len+bytes?]
//
// Optional fields appear only when their flag bit is set, in that order.
//
// NOT implemented: session compression (keyframe/delta binding), markers,
// chat, shapes, routes, the zlib path. A tracker needs none of them -- it
// sends full keyframes, which cost ~20 bytes more than a delta and need no
// shared state with the receiver.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace meshrelay {

// cot_codec flag bits, for the fields a position uses.
static const uint16_t F_START        = 0x0001;
static const uint16_t F_HAE          = 0x0002;
static const uint16_t F_CE           = 0x0004;
static const uint16_t F_LE           = 0x0008;
static const uint16_t F_CALLSIGN     = 0x0010;
static const uint16_t F_BATTERY      = 0x0040;

static const uint8_t CTRL_COMPACT_POS = (uint8_t)((15 << 4) | 0x0);

// Error bounds the encoder will write. cot_codec drops ce/le outside this,
// so a wild HDOP during acquisition would silently lose the field.
static const uint32_t MAX_ERROR_M = 1000000;

struct PositionIn {
    uint8_t type_index;    // index into cot_codec's TYPE_TABLE
    uint8_t how_index;     // index into HOW_TABLE ("m-g" = machine GPS)
    const char *uid;       // stable per tracker, never regenerated
    const char *callsign;  // may be null
    uint32_t epoch;        // seconds; MUST come from the GNSS, not the MCU
    uint32_t stale_s;      // how long the receiver should hold the marker
    int32_t lat_e7;
    int32_t lon_e7;
    bool have_hae; int32_t hae_m;
    bool have_ce;  uint32_t ce_m;
    bool have_battery; uint8_t battery_pct;
};

// Returns the frame length, or 0 if it will not fit / the input is refused.
// Refuses a position outside real coordinates rather than writing one the far
// end would believe -- cot_codec's rule: "a marker at null island is far
// worse than a slightly larger packet".
size_t encode_position(const PositionIn &in, uint8_t *out, size_t out_cap);

// Exposed for tests.
size_t put_uvarint(uint64_t v, uint8_t *out, size_t cap);
size_t put_svarint(int64_t v, uint8_t *out, size_t cap);

}  // namespace meshrelay
