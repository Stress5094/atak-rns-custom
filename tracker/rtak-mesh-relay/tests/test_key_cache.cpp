// The cached group key: every way of getting a wrong key back has to be a miss.
#include "../src/key_cache.h"
#include "../src/kdf.h"
#include <cstdio>
#include <cstring>
#include <string>

using namespace meshrelay;
static int failures = 0, checks = 0;
static void ok(bool c, const char *what, const std::string &d = "") {
    checks++;
    if (!c) { failures++; printf("  FAIL  %s%s%s\n", what, d.empty()?"":" -- ", d.c_str()); }
}

// A recognisable key that is not all one value, so a memcpy of the wrong
// offset shows up instead of accidentally matching.
static void fill_key(uint8_t k[KEY_BYTES], uint8_t seed) {
    for (size_t i = 0; i < KEY_BYTES; i++) k[i] = (uint8_t)(seed + i * 7u);
}

static const char *PLACEHOLDER = "change-me-before-you-deploy-anything";
static const char *REAL = "copper-lantern-rivet-thistle-gable-marrow";

static void test_round_trip() {
    printf("a record built for a passphrase loads for that passphrase\n");
    uint8_t key[KEY_BYTES], got[KEY_BYTES], rec[KEY_CACHE_BYTES];
    fill_key(key, 0x11);
    key_cache_build(REAL, key, rec);
    memset(got, 0, sizeof(got));
    ok(key_cache_load(rec, sizeof(rec), REAL, got), "loads");
    ok(memcmp(got, key, KEY_BYTES) == 0, "key comes back byte for byte");

    // Deterministic, so a store that rewrites an identical record does not
    // churn flash with a different-looking blob every boot.
    uint8_t again[KEY_CACHE_BYTES];
    key_cache_build(REAL, key, again);
    ok(memcmp(rec, again, KEY_CACHE_BYTES) == 0, "build is deterministic");

    // The key must not be sitting at the front where a careless reader of the
    // blob would take the magic for key material.
    ok(memcmp(rec, key, 4) != 0, "key is not at offset 0");
}

static void test_wrong_passphrase_is_a_miss() {
    printf("another passphrase never gets the key\n");
    uint8_t key[KEY_BYTES], got[KEY_BYTES], rec[KEY_CACHE_BYTES];
    fill_key(key, 0x22);
    key_cache_build(REAL, key, rec);

    const char *others[] = {
        PLACEHOLDER,                                    // the store was wiped
        "copper-lantern-rivet-thistle-gable-marro",     // one char short
        "copper-lantern-rivet-thistle-gable-marrow ",   // trailing space
        "copper-lantern-rivet-thistle-gable-marrowx",   // one char long
        "Copper-lantern-rivet-thistle-gable-marrow",    // case changed
        "",                                             // empty
    };
    for (size_t i = 0; i < sizeof(others) / sizeof(others[0]); i++) {
        memset(got, 0xAB, sizeof(got));
        ok(!key_cache_load(rec, sizeof(rec), others[i], got),
           "miss", std::string("passphrase \"") + others[i] + "\"");
        // The contract is that a miss leaves the buffer alone, so a caller who
        // forgets to check the return value gets its own value, not the key.
        bool untouched = true;
        for (size_t j = 0; j < KEY_BYTES; j++) if (got[j] != 0xAB) untouched = false;
        ok(untouched, "miss leaves key_out untouched", others[i]);
    }
}

static void test_passphrases_that_share_a_prefix() {
    printf("a shared prefix is not a match\n");
    uint8_t ka[KEY_BYTES], kb[KEY_BYTES], got[KEY_BYTES];
    uint8_t ra[KEY_CACHE_BYTES], rb[KEY_CACHE_BYTES];
    fill_key(ka, 0x33);
    fill_key(kb, 0x44);
    key_cache_build("rtak-relay", ka, ra);
    key_cache_build("rtak-relay-two", kb, rb);
    ok(memcmp(ra, rb, KEY_CACHE_BYTES) != 0, "records differ");
    ok(key_cache_load(ra, sizeof(ra), "rtak-relay", got), "first loads for its own");
    ok(memcmp(got, ka, KEY_BYTES) == 0, "and gives its own key");
    ok(!key_cache_load(ra, sizeof(ra), "rtak-relay-two", got), "not for the longer one");
    ok(!key_cache_load(rb, sizeof(rb), "rtak-relay", got), "nor the other way round");
}

static void test_odd_but_legal_passphrases() {
    printf("empty, long and non-ASCII passphrases round trip\n");
    // 63 characters is what the adapter's g_passphrase holds.
    std::string long_pp(63, 'x');
    const char *cases[] = {"", "a", "\xc3\xbcmlaut-\xc3\xa9", long_pp.c_str()};
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        uint8_t key[KEY_BYTES], got[KEY_BYTES], rec[KEY_CACHE_BYTES];
        fill_key(key, (uint8_t)(0x50 + i));
        key_cache_build(cases[i], key, rec);
        ok(key_cache_load(rec, sizeof(rec), cases[i], got), "loads", cases[i]);
        ok(memcmp(got, key, KEY_BYTES) == 0, "key matches", cases[i]);
    }
}

static void test_malformed_records() {
    printf("a record that is not exactly right is a miss\n");
    uint8_t key[KEY_BYTES], got[KEY_BYTES], good[KEY_CACHE_BYTES];
    fill_key(key, 0x66);
    key_cache_build(REAL, key, good);

    // Length. Exact only: a short read and a long read are both corruption.
    size_t lens[] = {0, 1, 8, 40, 71, 75, 77, 152};
    for (size_t i = 0; i < sizeof(lens) / sizeof(lens[0]); i++) {
        char buf[32];
        snprintf(buf, sizeof(buf), "len %zu", lens[i]);
        ok(!key_cache_load(good, lens[i], REAL, got), "miss", buf);
    }
    ok(!key_cache_load(NULL, KEY_CACHE_BYTES, REAL, got), "null record is a miss");
    ok(!key_cache_load(good, KEY_CACHE_BYTES, NULL, got), "null passphrase is a miss");

    // An empty or erased store region.
    uint8_t zeros[KEY_CACHE_BYTES];
    memset(zeros, 0, sizeof(zeros));
    ok(!key_cache_load(zeros, sizeof(zeros), REAL, got), "all-zero record is a miss");
    uint8_t ones[KEY_CACHE_BYTES];
    memset(ones, 0xFF, sizeof(ones));
    ok(!key_cache_load(ones, sizeof(ones), REAL, got), "erased flash is a miss");

    // Header fields.
    uint8_t rec[KEY_CACHE_BYTES];
    memcpy(rec, good, sizeof(rec)); rec[0] = 'X';
    ok(!key_cache_load(rec, sizeof(rec), REAL, got), "bad magic is a miss");
    memcpy(rec, good, sizeof(rec)); rec[4] = 2;
    ok(!key_cache_load(rec, sizeof(rec), REAL, got), "a future version is a miss");
    memcpy(rec, good, sizeof(rec)); rec[4] = 0;
    ok(!key_cache_load(rec, sizeof(rec), REAL, got), "version 0 is a miss");
    for (size_t p = 5; p < 8; p++) {
        memcpy(rec, good, sizeof(rec)); rec[p] = 1;
        char buf[40];
        snprintf(buf, sizeof(buf), "padding byte %zu set", p);
        ok(!key_cache_load(rec, sizeof(rec), REAL, got), "miss", buf);
    }
}

static void test_every_single_bit_flip_is_caught() {
    printf("no single flipped bit anywhere yields a key\n");
    uint8_t key[KEY_BYTES], got[KEY_BYTES], good[KEY_CACHE_BYTES];
    fill_key(key, 0x77);
    key_cache_build(REAL, key, good);
    int accepted = 0, wrong_key = 0;
    for (size_t i = 0; i < KEY_CACHE_BYTES; i++) {
        for (int b = 0; b < 8; b++) {
            uint8_t rec[KEY_CACHE_BYTES];
            memcpy(rec, good, sizeof(rec));
            rec[i] ^= (uint8_t)(1u << b);
            memset(got, 0, sizeof(got));
            if (key_cache_load(rec, sizeof(rec), REAL, got)) {
                accepted++;
                if (memcmp(got, key, KEY_BYTES) != 0) wrong_key++;
            }
        }
    }
    char buf[64];
    snprintf(buf, sizeof(buf), "%d of %d flips accepted", accepted,
             (int)(KEY_CACHE_BYTES * 8));
    ok(accepted == 0, "every one of the 608 single-bit flips is a miss", buf);
    ok(wrong_key == 0, "and none of them handed back a wrong key");
}

static void test_against_the_real_kdf() {
    printf("the cached key is the key derive_key() would have produced\n");
    // The whole point, so it is worth one real 200k-round derivation.
    uint8_t derived[KEY_BYTES], got[KEY_BYTES], rec[KEY_CACHE_BYTES];
    derive_key(REAL, derived);
    key_cache_build(REAL, derived, rec);
    ok(key_cache_load(rec, sizeof(rec), REAL, got), "loads");
    ok(memcmp(got, derived, KEY_BYTES) == 0, "identical to a fresh derivation");

    // And the fingerprint a status line shows must come out the same from the
    // cached key, or provisioning verification would report a false mismatch.
    char fp_direct[5], fp_cached[5];
    key_fingerprint(derived, fp_direct);
    key_fingerprint(got, fp_cached);
    ok(strcmp(fp_direct, fp_cached) == 0, "same fingerprint", fp_direct);

    // A different passphrase derives a different key, so the miss path is not
    // hiding two passphrases that happen to share a key.
    uint8_t other[KEY_BYTES];
    derive_key(PLACEHOLDER, other);
    ok(memcmp(other, derived, KEY_BYTES) != 0, "different passphrase, different key");
    ok(!key_cache_load(rec, sizeof(rec), PLACEHOLDER, got),
       "and the placeholder cannot load the real record");
}

int main() {
    test_round_trip();
    test_wrong_passphrase_is_a_miss();
    test_passphrases_that_share_a_prefix();
    test_odd_but_legal_passphrases();
    test_malformed_records();
    test_every_single_bit_flip_is_caught();
    test_against_the_real_kdf();
    printf("\n%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
