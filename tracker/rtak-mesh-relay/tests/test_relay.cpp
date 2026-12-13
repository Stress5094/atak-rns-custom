// Steps 5 + 6: the relay decision, the token bucket, duplicate suppression
// and the deferred queue with passive cancellation.
#include "vectors.h"
#include "../src/relay_policy.h"
#include "../src/relay_queue.h"
#include "../src/seen_cache.h"
#include "../src/mesh_frame.h"
#include <cstdio>
#include <cstring>
#include <cmath>
#include <string>

using namespace meshrelay;

static int failures = 0, checks = 0;
static void ok(bool c, const char *what, const std::string &d = "") {
    checks++;
    if (!c) { failures++; printf("  FAIL  %s%s%s\n", what,
                                 d.empty() ? "" : " -- ", d.c_str()); }
}
static bool near(double a, double b) { return std::fabs(a - b) < 1e-9; }

// The bench LoRa cost model, matching tools/bench_rnode.py:124.
static double airtime(size_t n) { return ((double)n + 19.0) * 8.0 / 3125.0; }

static void test_constants() {
    printf("relay constants\n");
    ok(near(DEFAULT_WINDOW_S, vec::PY_WINDOW_S), "window_s");
    ok(near(SNR_FLOOR, vec::PY_SNR_FLOOR), "snr_floor");
    ok(near(SNR_CEILING, vec::PY_SNR_CEILING), "snr_ceiling");
    ok(near(TIE_JITTER_S, vec::PY_TIE_JITTER_S), "tie_jitter_s");
    ok(near(DEFAULT_BUDGET_S_PER_MIN, vec::PY_BUDGET_S_PER_MIN), "budget/min");
    ok(near(DEFAULT_RELAY_BURST_S, vec::PY_BURST_S), "burst_s");
    ok(near(DEFAULT_MSG_TTL_S, vec::PY_MSG_TTL_S), "msg_ttl_s");
    ok(HOPS_BEACON == vec::PY_HOPS_BEACON, "HOPS_BEACON");
    ok(HOPS_POSITION == vec::PY_HOPS_POSITION, "HOPS_POSITION");
    ok(HOPS_ONESHOT == vec::PY_HOPS_ONESHOT, "HOPS_ONESHOT");
}

static void test_decide() {
    printf("decide() (%zu cases)\n", vec::DECIDES_N);
    for (size_t i = 0; i < vec::DECIDES_N; i++) {
        const vec::DecideCase &c = vec::DECIDES[i];
        // A fresh policy per case, exactly as the generator does.
        RelayPolicy p(airtime, 0);
        p.start(1000.0);
        Decision d = p.decide((uint8_t)c.hops, (uint8_t)c.kind,
                              (size_t)c.packet_len, c.has_snr, c.snr,
                              c.covered, 1000.0);
        std::string id = "hops=" + std::to_string(c.hops) +
                         " kind=" + std::to_string(c.kind) +
                         " snr=" + (c.has_snr ? std::to_string(c.snr) : "none") +
                         " covered=" + (c.covered ? "y" : "n");
        ok(d.relay == c.relay, "relay", id);
        ok(near(d.delay_s, c.delay_s), "delay",
           id + " got=" + std::to_string(d.delay_s) +
           " want=" + std::to_string(c.delay_s));
        ok(strcmp(d.reason, c.reason) == 0, "reason",
           id + " got=" + d.reason + " want=" + c.reason);
    }
}

static void test_fragments() {
    printf("fragment memory (%zu steps)\n", vec::FRAGS_N);
    RelayPolicy p(airtime, 0);
    p.start(1000.0);
    Decision d1 = p.decide(2, T_FRAG, 73, true, 0.0, false, 1000.0, 4242, 4);
    Decision d2 = p.decide(2, T_FRAG, 73, true, 0.0, false, 1000.0, 4242, 4);
    // a budget too small for even one frame
    RelayPolicy q(airtime, 0);
    q.budget() = RelayBudget(0.05, 0.05);
    q.start(1000.0);
    Decision d3 = q.decide(2, T_FRAG, 480, true, 0.0, false, 1000.0, 77, 8);
    Decision d4 = q.decide(2, T_FRAG, 480, true, 0.0, false, 1000.0, 77, 8);
    const Decision got[4] = {d1, d2, d3, d4};
    for (size_t i = 0; i < vec::FRAGS_N && i < 4; i++) {
        const vec::FragCase &f = vec::FRAGS[i];
        ok(got[i].relay == f.relay, "relay", f.step);
        ok(near(got[i].delay_s, f.delay_s), "delay", f.step);
        ok(strcmp(got[i].reason, f.reason) == 0, "reason",
           std::string(f.step) + " got=" + got[i].reason + " want=" + f.reason);
    }
}

static void test_budget() {
    printf("token bucket (%zu steps)\n", vec::BUDGET_N);
    RelayBudget b(vec::PY_BUDGET_PER_MIN, vec::PY_BUDGET_BURST);
    double t = 1000.0;
    b.start(t);
    size_t i = 0;
    ok(near(b.tokens(t), vec::BUDGET[i].tokens), "fresh tokens");
    ok(near(b.spent(), vec::BUDGET[i].spent), "fresh spent"); i++;

    bool c1 = b.charge(0.5, t);
    ok(c1 == (vec::BUDGET[i].ok == 1), "charge 0.5 ok");
    ok(near(b.tokens(t), vec::BUDGET[i].tokens), "tokens after 0.5",
       std::to_string(b.tokens(t)) + " vs " + std::to_string(vec::BUDGET[i].tokens));
    ok(near(b.spent(), vec::BUDGET[i].spent), "spent after 0.5"); i++;

    bool c2 = b.charge(1.6, t);
    ok(c2 == (vec::BUDGET[i].ok == 1), "charge 1.6 refused");
    ok(near(b.tokens(t), vec::BUDGET[i].tokens), "tokens unchanged");
    ok((int)b.refused() == vec::BUDGET[i].refused, "refused count"); i++;

    t += 30.0;
    ok(near(b.tokens(t), vec::BUDGET[i].tokens), "30s refill",
       std::to_string(b.tokens(t)) + " vs " + std::to_string(vec::BUDGET[i].tokens)); i++;

    t += 600.0;
    ok(near(b.tokens(t), vec::BUDGET[i].tokens), "600s idle capped at capacity"); i++;

    double given = b.refund(0.25, t);
    ok(near(given, vec::BUDGET[i].given), "refund when full gives nothing",
       std::to_string(given) + " vs " + std::to_string(vec::BUDGET[i].given));
}

static void test_seen_cache() {
    printf("duplicate suppression\n");
    SeenCache s;
    FrameId a = {{0xa1, 0xb2, 0xc3}, 1, 7};
    FrameId b = {{0xa1, 0xb2, 0xc3}, 1, 8};
    FrameId c = {{0xa1, 0xb2, 0xc4}, 1, 7};   // different origin, same seq
    ok(s.check(a, 1000), "first sighting is new");
    ok(!s.check(a, 1000), "second sighting is a duplicate");
    ok(s.check(b, 1000), "different seq is new");
    ok(s.check(c, 1000), "different origin is new");
    ok(s.size() == 3, "three remembered");

    // forget() must leave no trace, so a RELAYED copy still reads as new --
    // what the bench's simulated deafness needs.
    s.forget(a);
    ok(s.check(a, 1000), "forgotten id reads as new again");

    // TTL expiry
    SeenCache t;
    ok(t.check(a, 0), "new at t=0");
    ok(!t.check(a, SEEN_TTL_MS - 1), "still a duplicate just inside the TTL");
    ok(t.check(a, SEEN_TTL_MS + 1), "new again outside the TTL");

    // capacity: oldest evicted, newest retained
    SeenCache u;
    for (size_t i = 0; i < MAX_SEEN + 10; i++) {
        FrameId f = {{0, 0, 1}, 0, (uint16_t)i};
        u.check(f, 2000);
    }
    ok(u.size() == MAX_SEEN, "bounded at MAX_SEEN",
       std::to_string(u.size()));
    FrameId newest = {{0, 0, 1}, 0, (uint16_t)(MAX_SEEN + 9)};
    ok(!u.check(newest, 2000), "newest still remembered");
    FrameId oldest = {{0, 0, 1}, 0, 0};
    ok(u.check(oldest, 2000), "oldest was evicted");
}

static void test_queue() {
    printf("deferred queue with passive cancellation\n");
    RelayQueue q;
    uint8_t pkt[32];
    memset(pkt, 0xAB, sizeof(pkt));
    FrameId a = {{1, 2, 3}, 0, 1};
    FrameId b = {{1, 2, 3}, 0, 2};

    ok(q.schedule(a, pkt, sizeof(pkt), 1002.0), "scheduled");
    ok(q.pending() == 1, "one pending");

    uint8_t out[64]; size_t n = 0;
    ok(!q.due(1001.0, out, sizeof(out), &n), "not due yet");
    ok(q.due(1002.0, out, sizeof(out), &n), "due at its moment");
    ok(n == sizeof(pkt) && memcmp(out, pkt, n) == 0, "packet comes back intact");
    ok(q.pending() == 0, "removed once handed over");

    // cancellation: heard from someone else first
    q.schedule(a, pkt, sizeof(pkt), 1005.0);
    q.schedule(b, pkt, sizeof(pkt), 1006.0);
    ok(q.pending() == 2, "two pending");
    ok(q.cancel(a), "cancel finds it");
    ok(q.pending() == 1, "one left");
    ok(!q.cancel(a), "cancelling twice is a no-op");
    ok(q.cancelled() == 1, "cancel counted");
    ok(q.due(1006.0, out, sizeof(out), &n), "the other still fires");

    // bounded, dropping oldest
    RelayQueue r;
    for (size_t i = 0; i < MAX_RELAY_PENDING + 5; i++) {
        FrameId f = {{9, 9, 9}, 0, (uint16_t)i};
        r.schedule(f, pkt, sizeof(pkt), 1000.0 + (double)i);
    }
    ok(r.pending() == MAX_RELAY_PENDING, "bounded at MAX_RELAY_PENDING",
       std::to_string(r.pending()));
    ok(r.dropped() == 5, "five oldest dropped", std::to_string(r.dropped()));
    FrameId gone = {{9, 9, 9}, 0, 0};
    ok(!r.cancel(gone), "the dropped oldest is really gone");
}

// The whole receive path, as rns_bridge._on_rns_packet_received orders it.
static void test_pipeline() {
    printf("end-to-end: unwrap -> dedupe -> decide -> forward -> schedule\n");
    const uint8_t *key = vec::VEC_KEY;
    SeenCache seen;
    RelayQueue queue;
    RelayPolicy policy(airtime, 0);
    policy.start(1000.0);

    // a position frame with hops to spend, from a node whose digest does not
    // cover a neighbour we know -> should relay
    uint8_t inner[20];
    memset(inner, 0x5A, sizeof(inner));
    inner[0] = (uint8_t)((vec::PY_PROTOCOL_VERSION << 4) | T_COMPACT);
    uint8_t origin[3] = {0xa1, 0xb2, 0xc3};
    uint8_t frame[256]; size_t flen = 0;
    ok(wrap(key, origin, 3, 1234, HOPS_POSITION, inner, sizeof(inner),
            frame, sizeof(frame), &flen), "wrapped a position frame");

    Inbound in;
    ok(unwrap(key, frame, flen, &in), "unwrapped");
    FrameId id;
    memcpy(id.origin, in.origin, 3); id.epoch = in.epoch; id.seq = in.seq;
    ok(seen.check(id, 1000000), "first copy is new");
    ok(in.kind == T_COMPACT, "classified as a position");

    Decision d = policy.decide(in.hops, in.kind, flen, true, -10.0,
                               /*covered=*/false, 1000.0);
    ok(d.relay, "decided to relay");
    ok(near(d.delay_s, 0.0), "weakest signal goes first");

    uint8_t fwd[256]; size_t fl = 0;
    ok(forward(key, frame, flen, fwd, sizeof(fwd), &fl), "forwarded");
    ok(fwd[HOPS_OFFSET] == HOPS_POSITION - 1, "one hop spent");
    ok(queue.schedule(id, fwd, fl, 1000.0 + d.delay_s), "scheduled");

    // the same frame heard again from a neighbour must cancel ours
    ok(!seen.check(id, 1000000), "second copy is a duplicate");
    ok(queue.cancel(id), "duplicate cancelled our pending relay");
    ok(queue.pending() == 0, "nothing left to send");

    // a beacon must never be relayed, even claiming hops
    uint8_t binner[4] = {(uint8_t)((vec::PY_PROTOCOL_VERSION << 4) | T_BEACON),
                         1, 2, 3};
    uint8_t bframe[64]; size_t blen = 0;
    wrap(key, origin, 3, 4321, MAX_HOPS, binner, sizeof(binner),
         bframe, sizeof(bframe), &blen);
    Inbound bin;
    ok(unwrap(key, bframe, blen, &bin), "beacon unwraps");
    ok(bin.hops == MAX_HOPS, "beacon arrived claiming hops");
    Decision bd = policy.decide(bin.hops, bin.kind, blen, true, -10.0, false,
                                1000.0);
    ok(!bd.relay, "beacon refused anyway");
    ok(strcmp(bd.reason, "beacon") == 0, "for being a beacon");
}

int main() {
    test_constants();
    test_decide();
    test_fragments();
    test_budget();
    test_seen_cache();
    test_queue();
    test_pipeline();
    printf("\n%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
