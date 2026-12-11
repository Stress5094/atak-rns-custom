// The coordinator: hop caps, direct-sighting, fragment shape, the coverage
// asymmetry, and a three-node scenario end to end.
#include "vectors.h"
#include "../src/mesh_relay.h"
#include "../src/neighbour_table.h"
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
static double airtime(size_t n) { return ((double)n + 19.0) * 8.0 / 3125.0; }

static void test_windows() {
    printf("windows\n");
    ok(BEACON_INTERVAL_S == vec::PY_BEACON_INTERVAL_S, "beacon interval");
    ok(PEER_CONNECTED_S == vec::PY_PEER_CONNECTED_S, "connected window");
    ok(PEER_FORGET_S == vec::PY_PEER_FORGET_S, "forget window");
}

static void test_hops_for() {
    printf("hops_for (%zu cases, incl. bundles and a crafted nested one)\n",
           vec::HOPS_N);
    for (size_t i = 0; i < vec::HOPS_N; i++) {
        const vec::HopCase &c = vec::HOPS[i];
        uint8_t got = hops_for(c.frame_len ? c.frame : 0, c.frame_len);
        ok(got == (uint8_t)c.cap, "cap",
           std::string(c.label) + " got=" + std::to_string(got) +
           " want=" + std::to_string(c.cap));
    }
}

static void test_heard_directly() {
    printf("heard_directly (%zu cases)\n", vec::DIRECTS_N);
    for (size_t i = 0; i < vec::DIRECTS_N; i++) {
        const vec::DirectCase &c = vec::DIRECTS[i];
        Inbound in;
        memset(&in, 0, sizeof(in));
        memcpy(in.frame, c.frame, c.frame_len);
        in.frame_len = c.frame_len;
        in.hops = (uint8_t)c.hops;
        ok(heard_directly(in) == c.direct, "direct",
           std::string(c.label) + " hops=" + std::to_string(c.hops));
    }
}

static void test_message_shape() {
    printf("message_shape (%zu cases)\n", vec::SHAPES_N);
    for (size_t i = 0; i < vec::SHAPES_N; i++) {
        const vec::ShapeCase &c = vec::SHAPES[i];
        int32_t mid; uint32_t n;
        message_shape(c.frame, c.frame_len, &mid, &n);
        ok(mid == c.msg_id, "msg_id",
           std::string(c.label) + " got=" + std::to_string(mid) +
           " want=" + std::to_string(c.msg_id));
        ok(n == c.fragments, "fragments", c.label);
    }
}

static void test_covers() {
    printf("covers() -- the asymmetry (%zu cases)\n", vec::COVERS_N);
    for (size_t i = 0; i < vec::COVERS_N; i++) {
        const vec::CoversCase &c = vec::COVERS[i];
        // A null digest and a present-but-empty one are DIFFERENT inputs here.
        const uint8_t *dg = c.digest_is_none ? 0 : c.digest;
        bool got = covers(dg, c.digest_len, c.neighbours, c.n);
        ok(got == c.covers, "covers",
           std::string(c.label) + " got=" + (got ? "true" : "false"));
    }
}

static void test_neighbour_table() {
    printf("neighbour table\n");
    NeighbourTable t;
    uint8_t a[3] = {0xa1, 0xb2, 0xc3};
    uint8_t b[3] = {0xd4, 0xe5, 0xf6};
    uint8_t z[3] = {0x0f, 0x0f, 0x0f};

    char hex[7];
    node_id_hex(a, hex);
    ok(strcmp(hex, "a1b2c3") == 0, "node_id_hex", hex);

    t.note_direct(a, 1000.0);
    t.note_direct(b, 1000.0);
    ok(t.connected(1000.0) == 2, "two connected");

    // Our own digest must be the one relay.digest_build makes over the same
    // hex ids -- otherwise no other node agrees with it.
    uint8_t ours[DIGEST_BYTES], want[DIGEST_BYTES];
    t.build_own_digest(ours, 1000.0);
    const char *ids[2] = {"a1b2c3", "d4e5f6"};
    digest_build(ids, 2, want);
    ok(memcmp(ours, want, DIGEST_BYTES) == 0, "own digest matches digest_build");

    // Never heard a beacon from `a` -> absent digest -> covers -> do not relay
    ok(t.sender_covers_our_neighbours(a, 1000.0),
       "unknown digest reads as covered");

    // `a` advertises a digest that includes b: a already reaches everyone we
    // do (b is our only other neighbour), so no relay.
    uint8_t dig_ab[DIGEST_BYTES];
    digest_build(ids, 2, dig_ab);
    t.note_digest(a, dig_ab, DIGEST_BYTES, 1000.0);
    ok(t.sender_covers_our_neighbours(a, 1000.0), "a covers b -> no relay");

    // Now we hear a third node a cannot. Relaying would reach somebody new.
    t.note_direct(z, 1000.0);
    ok(!t.sender_covers_our_neighbours(a, 1000.0),
       "a does not cover z -> relay");

    // A present-but-wrong-size digest must NOT read as "covers everything".
    uint8_t bad[4] = {1, 2, 3, 4};
    t.note_digest(a, bad, sizeof(bad), 1000.0);
    ok(!t.sender_covers_our_neighbours(a, 1000.0),
       "wrong-size digest does not silence relaying");

    // An empty digest field is what decode_beacon gives for "advertised
    // nothing", so it reads as absent.
    t.note_digest(a, 0, 0, 1000.0);
    ok(t.sender_covers_our_neighbours(a, 1000.0), "empty digest reads absent");

    // Windows
    ok(t.connected(1000.0 + PEER_CONNECTED_S - 1) == 3, "still connected");
    ok(t.connected(1000.0 + PEER_CONNECTED_S + 1) == 0, "all gone stale");
    t.expire(1000.0 + PEER_FORGET_S + 1);
    ok(t.size() == 0, "forgotten entirely");
}

// Three nodes. A and C cannot hear each other; B sits between them. This is
// the only topology in which a relay is worth anything, and the coverage test
// is what has to notice.
static void test_three_nodes() {
    printf("three nodes: A <-> B <-> C, A and C deaf to each other\n");
    const uint8_t *key = vec::VEC_KEY;
    uint8_t A[3] = {0x0A, 0x0A, 0x0A};
    uint8_t B[3] = {0x0B, 0x0B, 0x0B};
    uint8_t C[3] = {0x0C, 0x0C, 0x0C};

    MeshRelay b;
    b.set_airtime_fn(airtime);
    b.begin(key, B, "NODE-B", 1000.0);
    ok(b.ready(), "B started");

    // B hears beacons from A and from C, so it knows two neighbours.
    char hexA[7], hexC[7];
    node_id_hex(A, hexA); node_id_hex(C, hexC);

    // A's beacon advertises only A's own neighbours: B. It cannot see C.
    uint8_t digA[DIGEST_BYTES];
    const char *a_sees[1] = {"0b0b0b"};
    digest_build(a_sees, 1, digA);
    uint8_t innerA[64]; size_t innerA_len = 0;
    encode_beacon_simple(1, "NODE-A", digA, innerA, sizeof(innerA), &innerA_len);
    uint8_t beaconA[128]; size_t beaconA_len = 0;
    ok(wrap(key, A, 0, 1, HOPS_BEACON, innerA, innerA_len,
            beaconA, sizeof(beaconA), &beaconA_len), "A beacon wrapped");

    Inbound in;
    ok(b.on_frame(beaconA, beaconA_len, true, -5.0, 1001.0, &in),
       "B accepts A's beacon");
    ok(in.kind == T_BEACON, "it is a beacon");
    ok(b.neighbours().connected(1001.0) == 1, "B knows one neighbour");

    // C's beacon, same shape.
    uint8_t digC[DIGEST_BYTES];
    digest_build(a_sees, 1, digC);     // C also only sees B
    uint8_t innerC[64]; size_t innerC_len = 0;
    encode_beacon_simple(1, "NODE-C", digC, innerC, sizeof(innerC), &innerC_len);
    uint8_t beaconC[128]; size_t beaconC_len = 0;
    wrap(key, C, 0, 1, HOPS_BEACON, innerC, innerC_len,
         beaconC, sizeof(beaconC), &beaconC_len);
    ok(b.on_frame(beaconC, beaconC_len, true, -5.0, 1002.0, &in),
       "B accepts C's beacon");
    ok(b.neighbours().connected(1002.0) == 2, "B knows two neighbours");

    // Now A sends a POSITION. A's digest covers B but not C, and B can reach
    // C -- so B must relay it. This is the whole point of the mechanism.
    uint8_t pos[20];
    memset(pos, 0x5A, sizeof(pos));
    pos[0] = (uint8_t)((PROTOCOL_VERSION << 4) | T_COMPACT);
    uint8_t posA[128]; size_t posA_len = 0;
    wrap(key, A, 0, 2, HOPS_POSITION, pos, sizeof(pos),
         posA, sizeof(posA), &posA_len);

    uint32_t before = b.stats().relays_scheduled;
    ok(b.on_frame(posA, posA_len, true, -10.0, 1003.0, &in),
       "B accepts A's position");
    ok(b.stats().relays_scheduled == before + 1, "B scheduled a relay",
       std::to_string(b.stats().relays_scheduled));

    // Weakest signal goes first: at SNR_FLOOR the delay is zero, so it is due
    // immediately.
    uint8_t out[256]; size_t out_len = 0;
    ok(b.poll(1003.0, out, sizeof(out), &out_len), "relay is due");
    ok(out_len == posA_len, "relayed frame is the same size");
    ok(out[HOPS_OFFSET] == HOPS_POSITION - 1, "one hop spent");
    // Format 2 re-seals, so the ciphertext differs; what must survive is the
    // sender's identity and the content.
    ok(memcmp(out, posA, HEADER_LEN - 1) == 0, "sender's identity kept");
    Inbound reseal;
    ok(unwrap(key, out, out_len, &reseal) &&
       reseal.frame_len == sizeof(pos) &&
       memcmp(reseal.frame, pos, sizeof(pos)) == 0, "content unchanged");

    // C receives the relayed frame. It must authenticate, and C must see it as
    // NOT heard directly -- a relayed frame must never put A in C's neighbour
    // digest, or the coverage test collapses.
    MeshRelay c;
    c.set_airtime_fn(airtime);
    c.begin(key, C, "NODE-C", 1000.0);
    uint8_t relayed[256]; size_t relayed_len = out_len;
    memcpy(relayed, out, out_len);
    relayed[HOPS_OFFSET] = HOPS_POSITION - 1;   // as B actually sent it
    Inbound cin;
    ok(c.on_frame(relayed, relayed_len, true, 0.0, 1004.0, &cin),
       "C accepts the relayed position");
    ok(!heard_directly(cin), "C did not hear A directly");
    ok(c.neighbours().connected(1004.0) == 0,
       "a relayed frame does not add a neighbour");

    // A duplicate of the same frame cancels any pending relay and is dropped.
    uint32_t dups = c.stats().duplicates;
    ok(!c.on_frame(relayed, relayed_len, true, 0.0, 1005.0, &cin),
       "second copy is dropped");
    ok(c.stats().duplicates == dups + 1, "counted as a duplicate");

    // B hearing the relayed frame is a DUPLICATE, not "our own": a relay
    // never re-wraps, so the frame still names A as its origin at every hop.
    uint32_t bdups = b.stats().duplicates;
    ok(!b.on_frame(relayed, relayed_len, true, 0.0, 1006.0, &in),
       "B drops the relayed copy it already saw");
    ok(b.stats().duplicates == bdups + 1, "B counts it as a duplicate");

    // The passive acknowledgement belongs to A, the ORIGINATOR: hearing its
    // own frame come back is proof a neighbour relayed it, at no airtime cost.
    MeshRelay a;
    a.set_airtime_fn(airtime);
    a.begin(key, A, "NODE-A", 1000.0);
    uint32_t own = a.stats().own_frames;
    ok(!a.on_frame(relayed, relayed_len, true, 0.0, 1006.0, &in),
       "A ignores its own frame coming back");
    ok(a.stats().own_frames == own + 1, "A counts it as our own (passive ack)");

    // A beacon B emits must carry a digest naming both A and C.
    uint8_t bb[256]; size_t bb_len = 0;
    bool got_beacon = false;
    for (double t = 1060.0; t < 1200.0 && !got_beacon; t += 1.0) {
        if (b.poll(t, bb, sizeof(bb), &bb_len)) got_beacon = true;
    }
    ok(got_beacon, "B emitted a beacon");
    if (got_beacon) {
        Inbound bin;
        ok(unwrap(key, bb, bb_len, &bin), "B's beacon authenticates");
        ok(bin.kind == T_BEACON, "it is a beacon");
        ok(bin.hops == HOPS_BEACON, "stamped with HOPS_BEACON");
        Beacon parsed;
        ok(decode_beacon(bin.frame, bin.frame_len, &parsed), "decodes");
        ok(parsed.digest_len == DIGEST_BYTES, "carries a digest");
        ok(digest_contains(parsed.digest, parsed.digest_len, hexA),
           "digest names A");
        ok(digest_contains(parsed.digest, parsed.digest_len, hexC),
           "digest names C");
    }

    // In a SINGLE cell, nothing relays. A's digest now covers C too.
    MeshRelay d;
    d.set_airtime_fn(airtime);
    d.begin(key, B, "NODE-B2", 2000.0);
    const char *all[2] = {"0b0b0b", "0c0c0c"};
    uint8_t digAll[DIGEST_BYTES];
    digest_build(all, 2, digAll);
    uint8_t in2[64]; size_t in2_len = 0;
    encode_beacon_simple(5, "NODE-A", digAll, in2, sizeof(in2), &in2_len);
    uint8_t w2[128]; size_t w2_len = 0;
    wrap(key, A, 0, 10, HOPS_BEACON, in2, in2_len, w2, sizeof(w2), &w2_len);
    d.on_frame(w2, w2_len, true, -5.0, 2001.0, &in);
    uint8_t w3[128]; size_t w3_len = 0;
    encode_beacon_simple(5, "NODE-C", digAll, in2, sizeof(in2), &in2_len);
    wrap(key, C, 0, 11, HOPS_BEACON, in2, in2_len, w3, sizeof(w3), &w3_len);
    d.on_frame(w3, w3_len, true, -5.0, 2002.0, &in);

    uint32_t sched = d.stats().relays_scheduled;
    uint8_t pos2[128]; size_t pos2_len = 0;
    wrap(key, A, 0, 12, HOPS_POSITION, pos, sizeof(pos),
         pos2, sizeof(pos2), &pos2_len);
    d.on_frame(pos2, pos2_len, true, -10.0, 2003.0, &in);
    ok(d.stats().relays_scheduled == sched,
       "single cell: nothing relays (this is what keeps flooding free)");
}

// Regression: a beacon and the position that follows it MUST NOT share an
// envelope sequence. They did, and the receiver dropped every second position
// as a replay -- about half of all position reports, silently.
static void test_unique_frame_ids() {
    printf("every wrapped frame gets its own (origin, epoch, seq)\n");
    MeshRelay m;
    m.set_airtime_fn(airtime);
    m.begin(vec::VEC_KEY, (const uint8_t *)"\x0a\x0b\x0c", "SEQ-TEST", 1000.0);

    uint8_t pos[20];
    memset(pos, 0x5A, sizeof(pos));
    pos[0] = (uint8_t)((PROTOCOL_VERSION << 4) | T_COMPACT);

    // Interleave beacons and positions exactly as the firmware does.
    uint16_t seqs[16]; size_t n = 0;
    double t = 1000.0;
    for (int i = 0; i < 6 && n < 16; i++) {
        uint8_t out[256]; size_t len = 0;
        if (m.poll(t, out, sizeof(out), &len)) {          // a beacon when due
            Inbound in;
            if (unwrap(vec::VEC_KEY, out, len, &in)) seqs[n++] = in.seq;
        }
        uint8_t w[256]; size_t wl = 0;
        if (m.originate(pos, sizeof(pos), t, w, sizeof(w), &wl)) {
            Inbound in;
            if (unwrap(vec::VEC_KEY, w, wl, &in)) seqs[n++] = in.seq;
        }
        t += BEACON_INTERVAL_S + 1.0;
    }
    ok(n >= 6, "produced several frames", std::to_string(n));
    bool dup = false;
    for (size_t i = 0; i < n; i++)
        for (size_t j = i + 1; j < n; j++)
            if (seqs[i] == seqs[j]) dup = true;
    ok(!dup, "no two frames share a sequence number");
    // and they advance monotonically
    bool mono = true;
    for (size_t i = 1; i < n; i++) if (seqs[i] != (uint16_t)(seqs[i-1] + 1)) mono = false;
    ok(mono, "sequences advance by exactly one");
}

int main() {
    test_unique_frame_ids();
    test_windows();
    test_hops_for();
    test_heard_directly();
    test_message_shape();
    test_covers();
    test_neighbour_table();
    test_three_nodes();
    printf("\n%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
