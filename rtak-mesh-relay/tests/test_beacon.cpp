// The beacon layer: what a Phase 1 tracker sends so its peers can run the
// coverage test, and what it reads to learn theirs.
#include "vectors.h"
#include "../src/beacon.h"
#include "../src/digest.h"
#include "../src/mesh_frame.h"
#include "../src/relay_policy.h"
#include <cstdio>
#include <cstring>
#include <string>

using namespace meshrelay;

static int failures = 0, checks = 0;
static void ok(bool c, const char *what, const std::string &d = "") {
    checks++;
    if (!c) { failures++; printf("  FAIL  %s%s%s\n", what,
                                 d.empty() ? "" : " -- ", d.c_str()); }
}
static std::string hex(const uint8_t *b, size_t n) {
    static const char *h = "0123456789abcdef";
    std::string s;
    for (size_t i = 0; i < n; i++) { s += h[b[i] >> 4]; s += h[b[i] & 0xF]; }
    return s;
}
// Compare a zero-copy field against an expected C string (0 means absent).
static bool field_eq(const char *got, size_t got_len, const char *want) {
    if (!want) return got == 0 && got_len == 0;
    if (!got) return false;
    return got_len == strlen(want) && memcmp(got, want, got_len) == 0;
}

static void test_constants() {
    printf("beacon constants\n");
    ok(CTRL_BEACON == vec::PY_CTRL_BEACON, "CTRL_BEACON",
       "ours=0x" + hex(&CTRL_BEACON, 1));
    ok(HEARD_TAG_LEN == (size_t)vec::PY_HEARD_TAG_LEN, "HEARD_TAG_LEN");
    ok(BEACON_FIX_LEN == (size_t)vec::PY_BEACON_FIX_LEN, "BEACON_FIX_LEN");
    // A beacon's type nibble must be the one relay.py refuses to forward.
    ok((CTRL_BEACON & 0x0F) == T_BEACON, "beacon nibble is T_BEACON");
}

static void test_encode() {
    printf("encode_beacon, byte-exact (%zu cases)\n", vec::BEACONS_N);
    for (size_t i = 0; i < vec::BEACONS_N; i++) {
        const vec::BeaconCase &c = vec::BEACONS[i];
        uint8_t out[256]; size_t n = 0;
        bool e = encode_beacon(c.seq, c.callsign, c.name,
                               c.digest_len ? c.digest : 0, c.digest_len,
                               c.heard_len ? c.heard : 0, c.heard_len,
                               c.position_len ? c.position : 0, c.position_len,
                               c.fix_len ? c.fix : 0, c.fix_len,
                               0, 0, out, sizeof(out), &n);
        ok(e, "encodes", c.label);
        if (!e) continue;
        ok(n == c.frame_len && memcmp(out, c.frame, n) == 0, "bytes",
           std::string(c.label) + " got=" + hex(out, n) +
           " want=" + hex(c.frame, c.frame_len));
    }
}

static void test_decode() {
    printf("decode_beacon (%zu cases)\n", vec::BEACONS_N);
    for (size_t i = 0; i < vec::BEACONS_N; i++) {
        const vec::BeaconCase &c = vec::BEACONS[i];
        Beacon b;
        ok(decode_beacon(c.frame, c.frame_len, &b), "decodes", c.label);
        ok(b.seq == c.seq, "seq", c.label);
        ok(field_eq(b.callsign, b.callsign_len, c.d_callsign), "callsign",
           std::string(c.label) + " got='" +
           std::string(b.callsign ? b.callsign : "", b.callsign_len) + "'");
        ok(field_eq(b.name, b.name_len, c.d_name), "name",
           std::string(c.label) + " got='" +
           std::string(b.name ? b.name : "", b.name_len) + "'");
        ok(b.digest_len == c.d_digest_len, "digest_len", c.label);
        if (c.d_digest_len)
            ok(memcmp(b.digest, c.digest, c.d_digest_len) == 0, "digest bytes",
               c.label);
        ok(b.heard_len / HEARD_TAG_LEN == c.d_heard_count, "heard count",
           c.label);
        ok(b.position_len == c.d_position_len, "position_len", c.label);
        ok(b.has_fix == c.d_has_fix, "has_fix", c.label);
        if (c.d_has_fix) {
            ok(b.fix_lat_e7 == c.d_lat, "fix lat",
               std::string(c.label) + " " + std::to_string(b.fix_lat_e7) +
               " vs " + std::to_string(c.d_lat));
            ok(b.fix_lon_e7 == c.d_lon, "fix lon", c.label);
            ok(b.fix_time == c.d_time, "fix time", c.label);
        }
    }
}

static void test_truncation() {
    printf("tolerant decoding (%zu truncations of one full beacon)\n",
           vec::TRUNCS_N);
    for (size_t i = 0; i < vec::TRUNCS_N; i++) {
        const vec::TruncCase &t = vec::TRUNCS[i];
        Beacon b;
        bool got = decode_beacon(vec::BEACON_FULL, t.len, &b);
        std::string id = "len=" + std::to_string(t.len);
        ok(got == t.ok, "accept/reject matches python", id);
        if (!got || !t.ok) continue;
        ok(b.seq == t.seq, "seq", id);
        ok(field_eq(b.callsign, b.callsign_len, t.callsign), "callsign", id);
        ok(field_eq(b.name, b.name_len, t.name), "name", id);
        ok(b.digest_len == t.digest_len, "digest_len", id);
        ok(b.heard_len / HEARD_TAG_LEN == t.heard_count, "heard count", id);
        ok(b.position_len == t.position_len, "position_len", id);
        ok(b.has_fix == t.has_fix, "has_fix", id);
    }
}

// What Phase 1 actually does end to end: build our own beacon with our
// neighbour digest, mesh-wrap it, and on the far side read a peer's digest
// back out and feed it to the coverage test.
static void test_tracker_roundtrip() {
    printf("tracker beacon -> mesh -> peer reads the digest -> coverage\n");
    const char *our_neighbours[] = {"a1b2c3", "d4e5f6"};
    uint8_t dg[DIGEST_BYTES];
    digest_build(our_neighbours, 2, dg);

    uint8_t frame[128]; size_t flen = 0;
    ok(encode_beacon_simple(1234, "RTAK-TRACKER", dg, frame, sizeof(frame),
                            &flen), "tracker beacon built");
    ok(frame[0] == CTRL_BEACON, "it is a beacon");

    uint8_t origin[3] = {0x0b, 0xee, 0xf0};
    uint8_t wrapped[256]; size_t wlen = 0;
    ok(wrap(vec::VEC_KEY, origin, 0, 1234, HOPS_BEACON, frame, flen,
            wrapped, sizeof(wrapped), &wlen), "mesh-wrapped");
    ok(wlen == flen + OVERHEAD, "overhead is 12 bytes",
       std::to_string(wlen) + " vs " + std::to_string(flen + OVERHEAD));

    Inbound in;
    ok(unwrap(vec::VEC_KEY, wrapped, wlen, &in), "peer unwraps it");
    ok(in.kind == T_BEACON, "peer classifies it as a beacon");

    Beacon b;
    ok(decode_beacon(in.frame, in.frame_len, &b), "peer decodes it");
    ok(b.seq == 1234, "seq survived");
    ok(field_eq(b.name, b.name_len, "RTAK-TRACKER"), "name survived");
    ok(b.digest_len == DIGEST_BYTES, "digest survived");

    // The coverage test: the sender's digest covers a1b2c3, so a peer whose
    // only neighbour is a1b2c3 reaches nobody new and must not relay.
    ok(digest_contains(b.digest, b.digest_len, "a1b2c3"), "digest covers a1b2c3");
    ok(digest_contains(b.digest, b.digest_len, "d4e5f6"), "digest covers d4e5f6");
    ok(!digest_contains(b.digest, b.digest_len, "0f0f0f"),
       "digest does not cover an unknown node");

    // And a beacon is never relayed, whatever hop count it arrives with.
    RelayPolicy p(0, 0);
    // airtime is never called on the beacon path, so a null fn is safe here.
    p.start(1000.0);
    Decision d = p.decide(MAX_HOPS, in.kind, wlen, true, -10.0, false, 1000.0);
    ok(!d.relay, "beacon not relayed");
    ok(strcmp(d.reason, "beacon") == 0, "refused for being a beacon");
}

int main() {
    test_constants();
    test_encode();
    test_decode();
    test_truncation();
    test_tracker_roundtrip();
    printf("\n%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
