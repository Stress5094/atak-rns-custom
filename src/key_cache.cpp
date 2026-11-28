#include "key_cache.h"
#include "SHA256.h"
#include <string.h>

namespace meshrelay {

static const size_t OFF_MAGIC = 0;
static const size_t OFF_VERSION = 4;
static const size_t OFF_PAD = 5;
static const size_t OFF_TAG = 8;
static const size_t OFF_KEY = 40;
static const size_t OFF_CHECK = 72;
static const size_t TAG_BYTES = 32;
static const size_t CHECK_BYTES = 4;
static const char MAGIC[4] = {'M', 'K', 'C', '1'};

// SHA-256 over the prefix and the passphrase. The prefix domain-separates this
// from key_fingerprint()'s hash, so one can never be mistaken for the other.
static void tag_for(const char *passphrase, uint8_t out[TAG_BYTES]) {
    SHA256 h;
    h.reset();
    h.update(KEY_CACHE_PREFIX, sizeof(KEY_CACHE_PREFIX) - 1);
    h.update(passphrase, strlen(passphrase));
    h.finalize(out, TAG_BYTES);
}

static void check_for(const uint8_t *rec, uint8_t out[CHECK_BYTES]) {
    SHA256 h;
    uint8_t d[32];
    h.reset();
    h.update(rec, OFF_CHECK);
    h.finalize(d, sizeof(d));
    memcpy(out, d, CHECK_BYTES);
}

// Equal-length compare that does not stop early. The values here are both
// local, so this is not guarding a remote timing channel; it is here so that
// nobody later copies a short-circuiting compare into a place where it would.
static bool same(const uint8_t *a, const uint8_t *b, size_t n) {
    uint8_t diff = 0;
    for (size_t i = 0; i < n; i++) diff |= (uint8_t)(a[i] ^ b[i]);
    return diff == 0;
}

void key_cache_build(const char *passphrase, const uint8_t key[KEY_BYTES],
                     uint8_t out[KEY_CACHE_BYTES]) {
    memset(out, 0, KEY_CACHE_BYTES);
    memcpy(out + OFF_MAGIC, MAGIC, sizeof(MAGIC));
    out[OFF_VERSION] = KEY_CACHE_VERSION;
    // OFF_PAD stays zero: memset above, and load() insists on it.
    tag_for(passphrase, out + OFF_TAG);
    memcpy(out + OFF_KEY, key, KEY_BYTES);
    check_for(out, out + OFF_CHECK);
}

bool key_cache_load(const uint8_t *rec, size_t len, const char *passphrase,
                    uint8_t key_out[KEY_BYTES]) {
    if (rec == NULL || passphrase == NULL || len != KEY_CACHE_BYTES) return false;
    if (memcmp(rec + OFF_MAGIC, MAGIC, sizeof(MAGIC)) != 0) return false;
    if (rec[OFF_VERSION] != KEY_CACHE_VERSION) return false;
    for (size_t i = 0; i < OFF_TAG - OFF_PAD; i++) {
        if (rec[OFF_PAD + i] != 0) return false;
    }
    // Integrity before identity: a corrupt record must not be judged on a tag
    // that corruption could itself have produced.
    uint8_t want[CHECK_BYTES];
    check_for(rec, want);
    if (!same(rec + OFF_CHECK, want, CHECK_BYTES)) return false;

    uint8_t tag[TAG_BYTES];
    tag_for(passphrase, tag);
    if (!same(rec + OFF_TAG, tag, TAG_BYTES)) return false;

    memcpy(key_out, rec + OFF_KEY, KEY_BYTES);
    return true;
}

}  // namespace meshrelay
