// Frame format 2 on the tracker: the persisted identity and counter, the
// replay window and its floors, and the relay's refusal to reuse a nonce.
#include "../src/node_identity.h"
#include "../src/replay_window.h"
#include "../src/mesh_relay.h"
#include "../src/kdf.h"
#include "../src/clock64.h"
#include <cstdio>
#include <cstring>
#include <set>
#include <string>
#include <vector>

using namespace meshrelay;
static int failures = 0, checks = 0;
static void ok(bool c, const char *what, const std::string &d = "") {
    checks++;
    if (!c) { failures++; printf("  FAIL  %s%s%s\n", what, d.empty()?"":" -- ", d.c_str()); }
}

static const uint8_t KEY[KEY_BYTES] = {
    1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16,
    17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32};
static const uint8_t RAND_A[3] = {0x5e, 0x11, 0xa7};
static const uint8_t RAND_B[3] = {0x9c, 0x02, 0x3d};

static double airtime(size_t) { return 0.05; }

static void test_identity_record() {
    printf("identity record: round trip, and every corruption is a miss\n");
    uint8_t rec[IDENTITY_BYTES], o[3];
    uint32_t c = 0;
    identity_build(RAND_A, 0x01020304u, rec);
    ok(identity_load(rec, sizeof(rec), o, &c), "loads");
    ok(memcmp(o, RAND_A, 3) == 0 && c == 0x01020304u, "fields come back");
    ok(!identity_load(rec, sizeof(rec) - 1, o, &c), "short record refused");
    ok(!identity_load(0, 0, o, &c), "absent record refused");
    for (size_t byte = 0; byte < IDENTITY_BYTES; byte++) {
        for (int bit = 0; bit < 8; bit++) {
            uint8_t bad[IDENTITY_BYTES];
            memcpy(bad, rec, sizeof(bad));
            bad[byte] ^= (uint8_t)(1 << bit);
            if (identity_load(bad, sizeof(bad), o, &c)) {
                ok(false, "a flipped bit loaded", std::to_string(byte));
                return;
            }
        }
    }
    ok(true, "all 128 single-bit flips refused");
}

static void test_boot_claims() {
    printf("each boot claims a new epoch; a lost record means a new origin\n");
    BootClaim b;
    identity_claim_boot(0, 0, RAND_A, &b);
    ok(b.reason == IDENTITY_NEW_NO_RECORD, "first boot: new identity");
    ok(memcmp(b.origin, RAND_A, 3) == 0 && b.counter == 0, "random origin, epoch 0");

    // Reboot five times, persisting each claim: the epochs climb, origin stays.
    uint8_t rec[IDENTITY_BYTES];
    memcpy(rec, b.record, sizeof(rec));
    for (uint32_t i = 1; i <= 5; i++) {
        identity_claim_boot(rec, sizeof(rec), RAND_B, &b);
        ok(b.reason == IDENTITY_CONTINUED, "continued", std::to_string(i));
        ok(memcmp(b.origin, RAND_A, 3) == 0, "origin stable", std::to_string(i));
        ok(b.counter == i, "epoch advanced", std::to_string(b.counter));
        memcpy(rec, b.record, sizeof(rec));
    }

    // A reboot whose claim was NOT persisted claims the same epoch again; that
    // is why the adapter refuses to transmit when the write fails.
    BootClaim again;
    identity_claim_boot(rec, sizeof(rec), RAND_B, &again);
    BootClaim again2;
    identity_claim_boot(rec, sizeof(rec), RAND_B, &again2);
    ok(again.counter == again2.counter, "unpersisted claim repeats (documented)");

    // Wiped: a NEW origin, so starting again at 0 reuses nothing.
    uint8_t junk[IDENTITY_BYTES];
    memset(junk, 0xFF, sizeof(junk));
    identity_claim_boot(junk, sizeof(junk), RAND_B, &b);
    ok(b.reason == IDENTITY_NEW_NO_RECORD, "corrupt record: new identity");
    ok(memcmp(b.origin, RAND_B, 3) == 0 && b.counter == 0, "fresh origin, epoch 0");

    // Exhausted: a new origin rather than a stop.
    identity_build(RAND_A, EPOCH_SPACE - 2, rec);
    identity_claim_boot(rec, sizeof(rec), RAND_B, &b);
    ok(b.reason == IDENTITY_CONTINUED && b.counter == EPOCH_SPACE - 1, "last epoch used");
    memcpy(rec, b.record, sizeof(rec));
    identity_claim_boot(rec, sizeof(rec), RAND_B, &b);
    ok(b.reason == IDENTITY_NEW_EXHAUSTED, "space used up: new identity");
    ok(memcmp(b.origin, RAND_B, 3) == 0 && b.counter == 0, "new origin from 0");

    // The RNG handing back the old origin must not continue its nonce space.
    identity_claim_boot(rec, sizeof(rec), RAND_A, &b);
    ok(memcmp(b.origin, RAND_A, 3) != 0, "never re-issues the exhausted origin");

    // Never 000000.
    const uint8_t zero[3] = {0, 0, 0};
    identity_claim_boot(0, 0, zero, &b);
    ok(b.origin[0] | b.origin[1] | b.origin[2], "never the all-zero origin");
    const uint8_t one[3] = {0, 0, 1};
    identity_build(one, EPOCH_SPACE - 1, rec);
    identity_claim_boot(rec, sizeof(rec), one, &b);
    ok((b.origin[0] | b.origin[1] | b.origin[2]) && memcmp(b.origin, one, 3) != 0,
       "nudge never lands on zero or the old origin");
}

static void test_replay_window() {
    printf("replay window: ported from mesh.ReplayWindow\n");
    ReplayWindow w;
    const uint8_t o[3] = {1, 2, 3};
    ok(w.check(o, 5, 100) == REPLAY_ACCEPT, "first frame");
    ok(w.check(o, 5, 100) == REPLAY_DUPLICATE, "same frame again");
    ok(w.check(o, 5, 99) == REPLAY_ACCEPT, "late but inside the window");
    ok(w.check(o, 5, 99) == REPLAY_DUPLICATE, "late, twice");
    ok(w.check(o, 5, 300) == REPLAY_ACCEPT, "jump forward");
    ok(w.check(o, 5, 300 - 127) == REPLAY_ACCEPT, "oldest seq still in the window");
    ok(w.check(o, 5, 300 - 128) == REPLAY_REJECT, "one behind the window");
    ok(w.check(o, 5, 100) == REPLAY_REJECT, "the old frame, replayed later");
    ok(w.check(o, 6, 0) == REPLAY_ACCEPT, "the peer rebooted");
    ok(w.check(o, 5, 301) == REPLAY_REJECT, "an older epoch is refused");
    ok(w.check(o, 0x1234, 7) == REPLAY_ACCEPT, "sixteen-bit epochs compare in full");
    ok(w.check(o, 0x0233, 7) == REPLAY_REJECT, "and lower ones are refused");

    // Bits across the 64-bit seam of the 128-bit window.
    ReplayWindow v;
    ok(v.check(o, 1, 1000) == REPLAY_ACCEPT, "seam: start");
    for (uint16_t s = 1001; s < 1100; s += 3) v.check(o, 1, s);
    ok(v.check(o, 1, 1000) == REPLAY_DUPLICATE, "seam: start still recorded");
    ok(v.check(o, 1, 1002) == REPLAY_ACCEPT, "seam: a gap is still open");
    ok(v.check(o, 1, 1002) == REPLAY_DUPLICATE, "seam: and closes");

    v.forget(o, 1, 1002);
    ok(v.check(o, 1, 1002) == REPLAY_ACCEPT, "forget reopens one frame");

    // More origins than slots: the oldest is evicted and re-learned.
    ReplayWindow e;
    for (uint8_t i = 0; i < REPLAY_ORIGINS + 4; i++) {
        const uint8_t x[3] = {9, 9, i};
        e.check(x, 1, 1);
    }
    ok(e.size() == REPLAY_ORIGINS, "bounded by REPLAY_ORIGINS");
}

static void test_floors() {
    printf("peer floors: a reboot of THIS node keeps refusing older epochs\n");
    const uint8_t o[3] = {0xaa, 0x11, 0xbb};
    const uint8_t tag[2] = {0x12, 0x34};
    PeerFloors f;
    f.load(0, 0, tag);
    ReplayWindow w(&f);
    ok(w.check(o, 7, 3) == REPLAY_ACCEPT, "heard at epoch 7");
    ok(f.dirty(), "an advance marks the floors dirty");
    uint8_t rec[PEER_FLOORS_RECORD_MAX];
    size_t n = f.serialize(rec, sizeof(rec));
    ok(n == 7 + 5 + 4, "one entry serialised");
    f.clear_dirty();
    for (uint16_t s = 4; s < 50; s++) w.check(o, 7, s);
    ok(!f.dirty(), "frames inside one epoch never dirty it");

    // "Reboot": a fresh window and floors loaded from the record.
    PeerFloors f2;
    f2.load(rec, n, tag);
    ReplayWindow w2(&f2);
    ok(w2.check(o, 6, 900) == REPLAY_REJECT, "an older epoch, after the reboot");
    ok(w2.check(o, 7, 4) == REPLAY_ACCEPT, "the current epoch (the stated gap)");
    ok(w2.check(o, 8, 0) == REPLAY_ACCEPT, "a newer epoch");
    uint16_t ep = 0;
    ok(f2.get(o, &ep) && ep == 8, "floor raised to 8");
    f2.record(o, 2);
    ok(f2.get(o, &ep) && ep == 8, "a floor never drops");

    // Another key: the floors mean nothing and are dropped.
    const uint8_t other[2] = {0x56, 0x78};
    PeerFloors f3;
    f3.load(rec, n, other);
    ok(f3.size() == 0, "floors under another key are ignored");

    // Every single-bit corruption loads as empty, never as a wrong floor.
    bool all = true;
    for (size_t byte = 0; byte < n; byte++)
        for (int bit = 0; bit < 8; bit++) {
            uint8_t bad[PEER_FLOORS_RECORD_MAX];
            memcpy(bad, rec, n);
            bad[byte] ^= (uint8_t)(1 << bit);
            PeerFloors g;
            g.load(bad, n, tag);
            if (g.size() != 0) all = false;
        }
    ok(all, "every single-bit flip loads as no floors");

    // Bounded, oldest advanced dropped first.
    PeerFloors big;
    big.load(0, 0, tag);
    for (uint8_t i = 0; i < PEER_FLOORS_MAX + 3; i++) {
        const uint8_t x[3] = {7, 7, i};
        big.record(x, 1);
    }
    ok(big.size() == PEER_FLOORS_MAX, "bounded by PEER_FLOORS_MAX");
    const uint8_t first[3] = {7, 7, 0};
    ok(!big.get(first, &ep), "the oldest was evicted");
    n = big.serialize(rec, sizeof(rec));
    ok(n == PEER_FLOORS_RECORD_MAX, "a full record fits the declared maximum");
}

// The property format 2 exists for: no (origin, epoch, seq) -- and therefore
// no nonce -- repeats across reboots of a tracker.
static uint32_t g_persisted = 0;
static bool g_persist_ok = true;
static bool persist(uint32_t epoch) { g_persisted = epoch; return g_persist_ok; }

static void test_no_nonce_reuse_across_reboots() {
    printf("no frame id repeats across simulated reboots\n");
    std::set<std::string> seen;
    uint8_t rec[IDENTITY_BYTES];
    size_t rec_len = 0;
    bool unique = true;
    uint8_t pos[20];
    memset(pos, 0x5A, sizeof(pos));
    pos[0] = (uint8_t)((PROTOCOL_VERSION << 4) | 0x0);   // T_COMPACT
    for (int boot = 0; boot < 4; boot++) {
        BootClaim b;
        identity_claim_boot(rec_len ? rec : 0, rec_len, RAND_A, &b);
        memcpy(rec, b.record, sizeof(rec));
        rec_len = sizeof(rec);
        MeshRelay m;
        m.set_airtime_fn(airtime);
        m.begin(KEY, b.origin, "T", 1000.0, b.counter);
        for (int i = 0; i < 5; i++) {
            uint8_t out[128]; size_t n = 0;
            ok(m.originate(pos, sizeof(pos), 1000.0, out, sizeof(out), &n), "sent");
            Inbound in;
            unwrap(KEY, out, n, &in);
            char id[32];
            snprintf(id, sizeof(id), "%02x%02x%02x/%u/%u", in.origin[0],
                     in.origin[1], in.origin[2], in.epoch, in.seq);
            if (!seen.insert(id).second) unique = false;
        }
    }
    ok(unique, "20 frames over 4 boots, 20 distinct frame ids");
    ok(seen.size() == 20, "count");
}

static void test_epoch_wrap_and_stop() {
    printf("a seq wrap persists the next epoch; failure or exhaustion stops tx\n");
    uint8_t pos[8] = {(uint8_t)((PROTOCOL_VERSION << 4) | 0x0), 1, 2, 3, 4, 5, 6, 7};
    uint8_t out[64]; size_t n = 0;

    MeshRelay m;
    m.set_airtime_fn(airtime);
    m.set_epoch_persist_fn(persist);
    g_persist_ok = true;
    m.begin(KEY, RAND_A, "T", 0.0, 40);
    for (uint32_t i = 0; i < 65536; i++)
        if (!m.originate(pos, sizeof(pos), 0.0, out, sizeof(out), &n)) break;
    ok(m.epoch() == 41 && g_persisted == 41, "wrap moved to epoch 41 and saved it");
    ok(!m.tx_stopped(), "still transmitting");
    ok(m.originate(pos, sizeof(pos), 0.0, out, sizeof(out), &n), "next frame goes");
    Inbound in;
    ok(unwrap(KEY, out, n, &in) && in.epoch == 41 && in.seq == 0, "as epoch 41 seq 0");

    MeshRelay f;
    f.set_airtime_fn(airtime);
    f.set_epoch_persist_fn(persist);
    g_persist_ok = false;
    f.begin(KEY, RAND_A, "T", 0.0, 40);
    for (uint32_t i = 0; i < 65536; i++)
        f.originate(pos, sizeof(pos), 0.0, out, sizeof(out), &n);
    ok(f.tx_stopped(), "a failed save stops transmission");
    ok(!f.originate(pos, sizeof(pos), 0.0, out, sizeof(out), &n), "and nothing goes");
    g_persist_ok = true;

    MeshRelay x;
    x.set_airtime_fn(airtime);
    x.begin(KEY, RAND_A, "T", 0.0, EPOCH_SPACE - 1);
    for (uint32_t i = 0; i < 65536; i++)
        x.originate(pos, sizeof(pos), 0.0, out, sizeof(out), &n);
    ok(x.tx_stopped(), "the last epoch's wrap stops transmission");

    MeshRelay y;
    y.begin(KEY, RAND_A, "T", 0.0, EPOCH_SPACE);
    ok(y.tx_stopped(), "an out-of-range epoch never transmits");
}

static void test_relay_drops_replays() {
    printf("the relay drops a replay older than the duplicate cache\n");
    const uint8_t A[3] = {0xa0, 0, 1}, B[3] = {0xb0, 0, 2};
    MeshRelay a, b;
    a.set_airtime_fn(airtime);
    b.set_airtime_fn(airtime);
    a.begin(KEY, A, "A", 1000.0, 3);
    b.begin(KEY, B, "B", 1000.0, 0);
    uint8_t pos[20];
    memset(pos, 0x5A, sizeof(pos));
    pos[0] = (uint8_t)((PROTOCOL_VERSION << 4) | 0x0);
    uint8_t first[128]; size_t fn = 0;
    a.originate(pos, sizeof(pos), 1000.0, first, sizeof(first), &fn);
    static Inbound in;
    ok(b.on_frame(first, fn, false, 0, 1000.0, &in), "delivered");
    for (int i = 0; i < 200; i++) {
        uint8_t out[128]; size_t n = 0;
        a.originate(pos, sizeof(pos), 1000.0, out, sizeof(out), &n);
        b.on_frame(out, n, false, 0, 1000.0 + i, &in);
    }
    // 2 hours later: the duplicate cache has long forgotten the first frame.
    ok(!b.on_frame(first, fn, false, 0, 1000.0 + 7200.0, &in), "replay refused");
    ok(b.stats().replayed == 1, "counted as replayed");

    uint8_t legacy[24];
    memset(legacy, 0, sizeof(legacy));
    legacy[0] = LEGACY_CTRL_MESH;
    ok(!b.on_frame(legacy, sizeof(legacy), false, 0, 9000.0, &in), "format 1 dropped");
    ok(b.stats().legacy_frames == 1, "and counted as a peer to update");
}

static void test_clock_across_the_millis_wrap() {
    printf("49.7-day uptime: the clock and the beacons carry on (finding 4)\n");
    WrapClock c;
    ok(c.extend(0xFFFFFF00u) == 0xFFFFFF00ull, "before the wrap");
    ok(c.extend(0x00000010u) == 0x100000010ull, "after it: 2^32 + 16, not 16");
    ok(c.extend(0x00000020u) == 0x100000020ull, "and onward");
    ok(c.extend(0x00000005u) == 0x200000005ull, "a second wrap counts too");
    ok(ms32(-1.0) == 0, "negative time clamps");
    ok(ms32(4294967.296 + 1.0) == 1000u, "ms32 wraps by definition, not by UB");

    // A relay running across the wrap keeps beaconing on schedule.
    MeshRelay m;
    m.set_airtime_fn(airtime);
    const double wrap_s = 4294967.296;          // 2^32 ms
    m.begin(KEY, RAND_A, "T", wrap_s - 200.0, 1);
    int beacons = 0, after = 0;
    for (double t = wrap_s - 200.0; t < wrap_s + 400.0; t += 1.0) {
        uint8_t out[256]; size_t n = 0;
        if (m.poll(t, out, sizeof(out), &n)) {
            beacons++;
            if (t > wrap_s) after++;
        }
    }
    ok(beacons >= 9, "beacons over 600 s", std::to_string(beacons));
    ok(after >= 5, "and still after the wrap", std::to_string(after));
}

static void test_placeholder_blocks_transmit() {
    printf("a node on the placeholder key sends nothing, still hears (finding 5)\n");
    MeshRelay m, peer;
    m.set_airtime_fn(airtime);
    peer.set_airtime_fn(airtime);
    m.begin(KEY, RAND_A, "T", 1000.0, 1);
    peer.begin(KEY, RAND_B, "P", 1000.0, 1);
    m.set_tx_blocked(true);
    uint8_t pos[20];
    memset(pos, 0x5A, sizeof(pos));
    pos[0] = (uint8_t)((PROTOCOL_VERSION << 4) | 0x0);
    uint8_t out[256]; size_t n = 0;
    ok(!m.originate(pos, sizeof(pos), 1000.0, out, sizeof(out), &n), "no position");
    bool any = false;
    for (double t = 1000.0; t < 1300.0; t += 1.0)
        if (m.poll(t, out, sizeof(out), &n)) any = true;
    ok(!any, "no beacon or relay in 300 s");
    ok(peer.originate(pos, sizeof(pos), 1000.0, out, sizeof(out), &n), "peer sends");
    static Inbound in;
    ok(m.on_frame(out, n, false, 0, 1001.0, &in), "and the blocked node still receives");
    m.set_tx_blocked(false);
    ok(m.originate(pos, sizeof(pos), 1002.0, out, sizeof(out), &n), "unblocked, it sends");
}

int main() {
    test_placeholder_blocks_transmit();
    test_clock_across_the_millis_wrap();
    test_identity_record();
    test_boot_claims();
    test_replay_window();
    test_floors();
    test_no_nonce_reuse_across_reboots();
    test_epoch_wrap_and_stop();
    test_relay_drops_replays();
    printf("\n%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
