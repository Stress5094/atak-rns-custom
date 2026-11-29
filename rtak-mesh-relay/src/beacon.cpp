#include "beacon.h"
#include <string.h>

namespace meshrelay {
namespace {

bool put_l(uint8_t *out, size_t cap, size_t *off,
           const uint8_t *data, size_t n) {
    if (n > 255) return false;
    if (*off + 1 + n > cap) return false;
    out[(*off)++] = (uint8_t)n;
    if (n) memcpy(out + *off, data, n);
    *off += n;
    return true;
}

// Reads a length-prefixed field. False when the frame stops here -- which the
// caller treats as "nothing more to read", not as an error.
bool take_l(const uint8_t *f, size_t len, size_t *off,
            const uint8_t **data, size_t *n) {
    if (*off >= len) return false;
    size_t want = f[*off];
    if (*off + 1 + want > len) return false;
    *data = f + *off + 1;
    *n = want;
    *off += 1 + want;
    return true;
}

}  // namespace

bool encode_beacon(uint32_t seq,
                   const char *callsign, const char *name,
                   const uint8_t *digest, size_t digest_len,
                   const uint8_t *heard, size_t heard_len,
                   const uint8_t *position, size_t position_len,
                   const uint8_t *fix, size_t fix_len,
                   size_t pad_to, const uint8_t *pad_src,
                   uint8_t *out, size_t out_cap, size_t *out_len) {
    if (out_cap < 5) return false;
    size_t off = 0;
    out[off++] = CTRL_BEACON;
    out[off++] = (uint8_t)(seq >> 24);
    out[off++] = (uint8_t)(seq >> 16);
    out[off++] = (uint8_t)(seq >> 8);
    out[off++] = (uint8_t)(seq);

    const uint8_t *cs = (const uint8_t *)(callsign ? callsign : "");
    const uint8_t *nm = (const uint8_t *)(name ? name : "");
    if (!put_l(out, out_cap, &off, cs, callsign ? strlen(callsign) : 0)) return false;
    if (!put_l(out, out_cap, &off, nm, name ? strlen(name) : 0)) return false;
    if (!put_l(out, out_cap, &off, digest, digest ? digest_len : 0)) return false;

    // Appended in a fixed order, and a later field forces the earlier slots to
    // be written even when empty -- otherwise the decoder's fixed read order
    // would read position bytes as if they were heard tags.
    const bool want_heard = (heard && heard_len) || (position && position_len)
                            || (fix && fix_len);
    const bool want_pos = (position && position_len) || (fix && fix_len);
    const bool want_fix = (fix && fix_len);
    if (want_heard && !put_l(out, out_cap, &off, heard, heard ? heard_len : 0))
        return false;
    if (want_pos && !put_l(out, out_cap, &off, position,
                           position ? position_len : 0))
        return false;
    if (want_fix && !put_l(out, out_cap, &off, fix, fix_len)) return false;

    if (pad_to > off) {
        if (pad_to > out_cap || !pad_src) return false;
        memcpy(out + off, pad_src, pad_to - off);
        off = pad_to;
    }
    if (out_len) *out_len = off;
    return true;
}

bool encode_beacon_simple(uint32_t seq, const char *name,
                          const uint8_t digest[DIGEST_BYTES],
                          uint8_t *out, size_t out_cap, size_t *out_len) {
    return encode_beacon(seq, 0, name, digest, DIGEST_BYTES, 0, 0, 0, 0, 0, 0,
                         0, 0, out, out_cap, out_len);
}

bool decode_beacon(const uint8_t *frame, size_t len, Beacon *out) {
    memset(out, 0, sizeof(*out));
    if (!is_beacon(frame, len)) return false;
    if (len < 5) return false;          // truncated sequence: the one hard error
    out->seq = ((uint32_t)frame[1] << 24) | ((uint32_t)frame[2] << 16)
             | ((uint32_t)frame[3] << 8) | (uint32_t)frame[4];
    size_t off = 5;
    const uint8_t *d; size_t n;

    if (!take_l(frame, len, &off, &d, &n)) return true;
    if (n) { out->callsign = (const char *)d; out->callsign_len = n; }
    if (!take_l(frame, len, &off, &d, &n)) return true;
    if (n) { out->name = (const char *)d; out->name_len = n; }
    if (!take_l(frame, len, &off, &d, &n)) return true;
    if (n) { out->digest = d; out->digest_len = n; }
    if (!take_l(frame, len, &off, &d, &n)) return true;
    if (n) { out->heard = d; out->heard_len = n; }
    if (!take_l(frame, len, &off, &d, &n)) return true;
    if (n) { out->position = d; out->position_len = n; }
    if (!take_l(frame, len, &off, &d, &n)) return true;
    // Anything that is not exactly one fix -- padding read as a length, say --
    // decodes as no fix rather than a believable wrong coordinate.
    if (n == BEACON_FIX_LEN) {
        int32_t lat = (int32_t)(((uint32_t)d[0] << 24) | ((uint32_t)d[1] << 16)
                              | ((uint32_t)d[2] << 8) | (uint32_t)d[3]);
        int32_t lon = (int32_t)(((uint32_t)d[4] << 24) | ((uint32_t)d[5] << 16)
                              | ((uint32_t)d[6] << 8) | (uint32_t)d[7]);
        uint32_t t = ((uint32_t)d[8] << 24) | ((uint32_t)d[9] << 16)
                   | ((uint32_t)d[10] << 8) | (uint32_t)d[11];
        // Python's unpack_beacon_fix refuses anything outside real coordinates.
        if (lat >= -900000000 && lat <= 900000000 &&
            lon >= -1800000000 && lon <= 1800000000) {
            out->has_fix = true;
            out->fix_lat_e7 = lat;
            out->fix_lon_e7 = lon;
            out->fix_time = t;
        }
    }
    return true;
}

}  // namespace meshrelay
