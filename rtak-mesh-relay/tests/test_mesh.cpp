// Step 3 + 4: the mesh envelope and the Bloom digest, against vectors
// generated from rtak's own mesh.py / relay.py.
#include "vectors.h"
#include "../src/aes_ccm.h"
#include "../src/kdf.h"
#include "../src/mesh_frame.h"
#include "../src/digest.h"
#include <cstdio>
#include <cstring>
#include <string>

using namespace meshrelay;

static int failures = 0;
static int checks = 0;

static void ok(bool cond, const char *what, const std::string &detail = "") {
    checks++;
    if (!cond) {
        failures++;
        printf("  FAIL  %s%s%s\n", what, detail.empty() ? "" : " -- ",
               detail.c_str());
    }
}
static std::string hex(const uint8_t *b, size_t n) {
    static const char *h = "0123456789abcdef";
    std::string s;
    for (size_t i = 0; i < n; i++) { s += h[b[i] >> 4]; s += h[b[i] & 0xF]; }
    return s;
}

static void test_constants() {
    printf("constants\n");
    ok(HEADER_LEN == (size_t)vec::PY_HEADER_LEN, "HEADER_LEN");
    ok(AAD_LEN == (size_t)vec::PY_AAD_LEN, "AAD_LEN");
    ok(TAG_LEN == (size_t)vec::PY_TAG_LEN, "TAG_LEN");
    ok(OVERHEAD == (size_t)vec::PY_OVERHEAD, "OVERHEAD");
    ok(MAX_HOPS == vec::PY_MAX_HOPS, "MAX_HOPS");
    ok(CTRL_MESH == vec::PY_CTRL_MESH, "CTRL_MESH",
       "ours=0x" + hex(&CTRL_MESH, 1));
    ok(PROTOCOL_VERSION == vec::PY_PROTOCOL_VERSION, "PROTOCOL_VERSION");
    ok(KDF_ROUNDS == (uint32_t)vec::PY_KDF_ROUNDS, "KDF_ROUNDS");
    ok(strcmp(KDF_SALT, vec::PY_KDF_SALT) == 0, "KDF_SALT");
    ok(DIGEST_BYTES == (size_t)vec::PY_DIGEST_BYTES, "DIGEST_BYTES");
    ok(DIGEST_HASHES == (size_t)vec::PY_DIGEST_HASHES, "DIGEST_HASHES");
}

static void test_kdf() {
    printf("pbkdf2-hmac-sha256 (%zu cases)\n", vec::KEYS_N);
    for (size_t i = 0; i < vec::KEYS_N; i++) {
        const vec::KeyCase &c = vec::KEYS[i];
        uint8_t got[32];
        pbkdf2_hmac_sha256((const uint8_t *)c.pass, strlen(c.pass),
                           (const uint8_t *)KDF_SALT, strlen(KDF_SALT),
                           c.rounds, got, 32);
        ok(memcmp(got, c.key, 32) == 0, "key",
           std::string(c.pass) + " rounds=" + std::to_string(c.rounds) +
           " got=" + hex(got, 32) + " want=" + hex(c.key, 32));
        char fp[5];
        key_fingerprint(c.key, fp);
        ok(strcmp(fp, c.fp) == 0, "fingerprint",
           std::string(c.fp) + " vs " + fp);
    }
}

static void test_nonce_and_unwrap() {
    printf("mesh unwrap (%zu frames)\n", vec::FRAMES_N);
    for (size_t i = 0; i < vec::FRAMES_N; i++) {
        const vec::FrameCase &c = vec::FRAMES[i];
        std::string id = std::string(c.label) + " seq=" + std::to_string(c.seq);

        uint8_t nonce[CCM_NONCE_LEN];
        derive_nonce(c.frame, nonce);
        ok(memcmp(nonce, c.nonce, CCM_NONCE_LEN) == 0, "nonce", id);

        Inbound in;
        bool got = unwrap(vec::VEC_KEY, c.frame, c.frame_len, &in);
        ok(got, "unwrap accepts", id);
        if (!got) continue;
        ok(memcmp(in.origin, c.origin, 3) == 0, "origin", id);
        ok(in.epoch == c.epoch, "epoch", id);
        ok(in.seq == c.seq, "seq", id);
        ok(in.hops == c.hops, "hops", id);
        ok(in.kind == c.kind, "kind", id);
        ok(in.frame_len == c.inner_len, "inner_len", id);
        ok(memcmp(in.frame, c.inner, c.inner_len) == 0, "inner bytes", id);
    }
}

static void test_wrap_roundtrip() {
    printf("mesh wrap (byte-exact against python)\n");
    for (size_t i = 0; i < vec::FRAMES_N; i++) {
        const vec::FrameCase &c = vec::FRAMES[i];
        uint8_t out[512];
        size_t n = 0;
        bool w = wrap(vec::VEC_KEY, c.origin, c.epoch, c.seq, c.hops,
                      c.inner, c.inner_len, out, sizeof(out), &n);
        ok(w, "wrap succeeds", c.label);
        if (!w) continue;
        ok(n == c.frame_len && memcmp(out, c.frame, n) == 0, "wrap bytes",
           std::string(c.label) + " got=" + hex(out, n) +
           " want=" + hex(c.frame, c.frame_len));
    }
}

static void test_rejections() {
    printf("forgery rejection\n");
    const uint8_t *good = vec::HOPS_FRAME;   // a known-good frame
    size_t n = vec::HOPS_FRAME_LEN;
    Inbound in;

    uint8_t buf[512];
    memcpy(buf, good, n);
    ok(unwrap(vec::VEC_KEY, buf, n, &in), "good frame accepts");

    memcpy(buf, good, n); buf[n - 1] ^= 0xFF;
    ok(!unwrap(vec::VEC_KEY, buf, n, &in), "tampered tag rejected");

    memcpy(buf, good, n); buf[1] ^= 0xFF;
    ok(!unwrap(vec::VEC_KEY, buf, n, &in), "tampered origin rejected");

    memcpy(buf, good, n);
    uint8_t other[32];
    pbkdf2_hmac_sha256((const uint8_t *)"other", 5,
                       (const uint8_t *)KDF_SALT, strlen(KDF_SALT),
                       KDF_ROUNDS, other, 32);
    ok(!unwrap(other, buf, n, &in), "wrong key rejected");

    memcpy(buf, good, n);
    ok(!unwrap(vec::VEC_KEY, buf, n - 1, &in), "truncated rejected");

    memcpy(buf, good, n); buf[0] = 0xE6;   // protocol version 14
    ok(!unwrap(vec::VEC_KEY, buf, n, &in), "wrong protocol version rejected");
    ok(peer_version(buf, n) == 14, "peer_version reports 14");
}

static void test_hops_outside_aad() {
    printf("hops outside the AAD (the property relaying depends on)\n");
    Inbound in;
    ok(vec::HOPS_ACCEPTS, "python accepted the hop-rewritten frame");
    bool got = unwrap(vec::VEC_KEY, vec::HOPS_FRAME, vec::HOPS_FRAME_LEN, &in);
    ok(got, "we accept it too");
    if (got) ok((int)in.hops == vec::HOPS_READ, "hops read back",
                std::to_string(in.hops) + " vs " + std::to_string(vec::HOPS_READ));

    // forward() must change only the hop byte, and refuse at zero.
    for (size_t i = 0; i < vec::FRAMES_N; i++) {
        const vec::FrameCase &c = vec::FRAMES[i];
        uint8_t out[512]; size_t n = 0;
        bool f = forward(c.frame, c.frame_len, out, sizeof(out), &n);
        if (c.hops == 0) { ok(!f, "forward refuses at hops=0", c.label); continue; }
        ok(f, "forward succeeds", c.label);
        if (!f) continue;
        ok(n == c.frame_len, "forward keeps length", c.label);
        ok(out[HOPS_OFFSET] == c.hops - 1, "hop decremented", c.label);
        out[HOPS_OFFSET] = c.hops;
        ok(memcmp(out, c.frame, n) == 0, "nothing else changed", c.label);
        // and it must still authenticate after the rewrite
        uint8_t again[512]; size_t m = 0;
        forward(c.frame, c.frame_len, again, sizeof(again), &m);
        Inbound fin;
        ok(unwrap(vec::VEC_KEY, again, m, &fin), "forwarded frame still authenticates", c.label);
        if (!fin.frame_len) continue;
        ok(fin.hops == c.hops - 1, "forwarded hops", c.label);
    }
}

static void test_digest() {
    printf("bloom digest (%zu cases)\n", vec::DIGESTS_N);
    for (size_t i = 0; i < vec::DIGESTS_N; i++) {
        const vec::DigestCase &c = vec::DIGESTS[i];
        uint8_t got[DIGEST_BYTES];
        digest_build(c.ids, c.n_ids, got);
        ok(memcmp(got, c.digest, DIGEST_BYTES) == 0, "digest bytes",
           "n=" + std::to_string(c.n_ids) + " got=" + hex(got, DIGEST_BYTES) +
           " want=" + hex(c.digest, DIGEST_BYTES));
        for (size_t p = 0; p < vec::DIGEST_PROBES_N; p++)
            ok(digest_contains(c.digest, DIGEST_BYTES, vec::DIGEST_PROBES[p])
                   == c.contains[p],
               "contains", std::string(vec::DIGEST_PROBES[p]) +
               " n=" + std::to_string(c.n_ids));
    }
    printf("unusable digest means \"covers nothing\"\n");
    ok(digest_contains(nullptr, 0, "a1b2c3") == vec::DIGEST_UNUSABLE_EMPTY,
       "empty digest");
    uint8_t wrong[4] = {0xff, 0xff, 0xff, 0xff};
    ok(digest_contains(wrong, 4, "a1b2c3") == vec::DIGEST_UNUSABLE_WRONGSIZE,
       "wrong-size digest");
}

int main() {
    test_constants();
    test_kdf();
    test_nonce_and_unwrap();
    test_wrap_roundtrip();
    test_rejections();
    test_hops_outside_aad();
    test_digest();
    printf("\n%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
