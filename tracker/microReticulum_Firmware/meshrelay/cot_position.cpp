#include "cot_position.h"
#include <string.h>

namespace meshrelay {

size_t put_uvarint(uint64_t v, uint8_t *out, size_t cap) {
    size_t n = 0;
    for (;;) {
        if (n >= cap) return 0;
        uint8_t b = (uint8_t)(v & 0x7F);
        v >>= 7;
        out[n++] = v ? (uint8_t)(b | 0x80) : b;
        if (!v) return n;
    }
}

size_t put_svarint(int64_t v, uint8_t *out, size_t cap) {
    // zigzag: small magnitudes stay short whichever sign they have
    // Shift as unsigned: left-shifting a negative int64_t is undefined.
    const uint64_t z = ((uint64_t)v << 1) ^ (uint64_t)(v >> 63);
    return put_uvarint(z, out, cap);
}

static bool put(uint8_t *out, size_t cap, size_t *off, uint8_t b) {
    if (*off >= cap) return false;
    out[(*off)++] = b;
    return true;
}

static bool put_lstr(uint8_t *out, size_t cap, size_t *off, const char *s) {
    const size_t n = s ? strlen(s) : 0;
    if (n > 255) return false;
    if (*off + 1 + n > cap) return false;
    out[(*off)++] = (uint8_t)n;
    if (n) memcpy(out + *off, s, n);
    *off += n;
    return true;
}

size_t encode_position(const PositionIn &in, uint8_t *out, size_t out_cap) {
    // Never substitute 0,0. A marker at null island is worse than no marker.
    if (in.lat_e7 < -900000000 || in.lat_e7 > 900000000) return 0;
    if (in.lon_e7 < -1800000000 || in.lon_e7 > 1800000000) return 0;
    if (!in.uid || !*in.uid) return 0;
    if (!in.epoch) return 0;          // no GNSS time yet: do not transmit

    uint16_t flags = 0;
    if (in.have_hae) flags |= F_HAE;
    if (in.have_ce && in.ce_m < MAX_ERROR_M) flags |= F_CE;
    if (in.callsign && *in.callsign) flags |= F_CALLSIGN;
    if (in.have_battery) flags |= F_BATTERY;

    size_t off = 0;
    if (!put(out, out_cap, &off, CTRL_COMPACT_POS)) return 0;
    if (!put(out, out_cap, &off, (uint8_t)(flags >> 8))) return 0;
    if (!put(out, out_cap, &off, (uint8_t)(flags & 0xFF))) return 0;
    if (!put(out, out_cap, &off, in.type_index)) return 0;

    // Time is carried as the low 24 bits of the epoch; the receiver rebuilds
    // the high bits from its own clock, which is why a tracker must not
    // transmit before the GNSS has given it a real time.
    const uint32_t low = in.epoch & 0xFFFFFFu;
    if (!put(out, out_cap, &off, (uint8_t)(low >> 16))) return 0;
    if (!put(out, out_cap, &off, (uint8_t)(low >> 8))) return 0;
    if (!put(out, out_cap, &off, (uint8_t)(low))) return 0;

    size_t n = put_svarint((int64_t)in.stale_s, out + off, out_cap - off);
    if (!n) return 0;
    off += n;

    if (off + 8 > out_cap) return 0;
    const uint32_t la = (uint32_t)in.lat_e7, lo = (uint32_t)in.lon_e7;
    out[off++] = (uint8_t)(la >> 24); out[off++] = (uint8_t)(la >> 16);
    out[off++] = (uint8_t)(la >> 8);  out[off++] = (uint8_t)(la);
    out[off++] = (uint8_t)(lo >> 24); out[off++] = (uint8_t)(lo >> 16);
    out[off++] = (uint8_t)(lo >> 8);  out[off++] = (uint8_t)(lo);

    if (!put_lstr(out, out_cap, &off, in.uid)) return 0;
    if (!put(out, out_cap, &off, in.how_index)) return 0;

    if (flags & F_HAE) {
        n = put_svarint((int64_t)in.hae_m, out + off, out_cap - off);
        if (!n) return 0;
        off += n;
    }
    if (flags & F_CE) {
        n = put_uvarint(in.ce_m, out + off, out_cap - off);
        if (!n) return 0;
        off += n;
    }
    if (flags & F_CALLSIGN) {
        if (!put_lstr(out, out_cap, &off, in.callsign)) return 0;
    }
    if (flags & F_BATTERY) {
        if (!put(out, out_cap, &off, in.battery_pct)) return 0;
    }
    return off;
}

}  // namespace meshrelay
