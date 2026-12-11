#include "node_identity.h"
#include "mesh_frame.h"
#include "SHA256.h"
#include <string.h>

namespace meshrelay {

static const char MAGIC[4] = {'M', 'I', 'D', '2'};
static const char PREFIX[] = "atakrns-identity-v2";
static const size_t OFF_ORIGIN = 4;
static const size_t OFF_PAD = 7;
static const size_t OFF_COUNTER = 8;
static const size_t OFF_CHECK = 12;

static void check_for(const uint8_t *rec, uint8_t out[4]) {
    SHA256 h;
    uint8_t d[32];
    h.reset();
    h.update(PREFIX, sizeof(PREFIX) - 1);
    h.update(rec, OFF_CHECK);
    h.finalize(d, sizeof(d));
    memcpy(out, d, 4);
}

void identity_build(const uint8_t origin[3], uint32_t counter,
                    uint8_t out[IDENTITY_BYTES]) {
    memcpy(out, MAGIC, 4);
    memcpy(out + OFF_ORIGIN, origin, 3);
    out[OFF_PAD] = 0;
    out[OFF_COUNTER + 0] = (uint8_t)(counter >> 24);
    out[OFF_COUNTER + 1] = (uint8_t)(counter >> 16);
    out[OFF_COUNTER + 2] = (uint8_t)(counter >> 8);
    out[OFF_COUNTER + 3] = (uint8_t)(counter);
    check_for(out, out + OFF_CHECK);
}

bool identity_load(const uint8_t *rec, size_t len, uint8_t origin_out[3],
                   uint32_t *counter_out) {
    if (!rec || len != IDENTITY_BYTES) return false;
    if (memcmp(rec, MAGIC, 4) != 0 || rec[OFF_PAD] != 0) return false;
    uint8_t c[4];
    check_for(rec, c);
    if (memcmp(c, rec + OFF_CHECK, 4) != 0) return false;
    memcpy(origin_out, rec + OFF_ORIGIN, 3);
    *counter_out = ((uint32_t)rec[OFF_COUNTER] << 24) |
                   ((uint32_t)rec[OFF_COUNTER + 1] << 16) |
                   ((uint32_t)rec[OFF_COUNTER + 2] << 8) |
                   (uint32_t)rec[OFF_COUNTER + 3];
    return true;
}

void identity_claim_boot(const uint8_t *rec, size_t len,
                         const uint8_t fresh_origin[3], BootClaim *out) {
    uint8_t origin[3];
    uint32_t stored = 0;
    if (identity_load(rec, len, origin, &stored) && stored + 1 < EPOCH_SPACE) {
        memcpy(out->origin, origin, 3);
        out->counter = stored + 1;
        out->reason = IDENTITY_CONTINUED;
    } else {
        const bool had = identity_load(rec, len, origin, &stored);
        memcpy(out->origin, fresh_origin, 3);
        // A new origin that happens to equal the old one would restart its
        // nonce space from 0; nudge it.
        if (had && memcmp(out->origin, origin, 3) == 0) out->origin[2] ^= 0x01;
        // 000000 reads as "no id" in places; never hand it out. Both 000001
        // and 000002 cannot equal the old origin, so one of them is safe.
        if (!out->origin[0] && !out->origin[1] && !out->origin[2]) {
            out->origin[2] = 1;
            if (had && memcmp(out->origin, origin, 3) == 0) out->origin[2] = 2;
        }
        out->counter = 0;
        out->reason = had ? IDENTITY_NEW_EXHAUSTED : IDENTITY_NEW_NO_RECORD;
    }
    identity_build(out->origin, out->counter, out->record);
}

}  // namespace meshrelay
