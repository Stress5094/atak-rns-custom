// A cached group key, so a boot does not pay 200k PBKDF2 rounds.
//
// derive_key() is seconds on an ESP32-S3 (kdf.h). That is paid at every boot
// and never on a per-frame path, so it was left uncached while the radio path
// was being proven -- the stated reason being that a stale cached key is a
// horrible thing to debug.
//
// This record removes that failure mode BY CONSTRUCTION rather than by care:
// the cache carries a tag derived from the passphrase it was built for, and
// key_cache_load() returns the key ONLY when that tag matches the passphrase
// being asked about. A changed passphrase, a wiped provisioning store that has
// fallen back to the compile-time placeholder, a half-written record, a flipped
// bit -- every one of them is a miss, and a miss just means deriving again.
// There is no path on which a wrong key is returned and no path on which a
// caller has to remember to invalidate anything.
//
// WHAT THIS DOES NOT CHANGE. The record holds the group key in the clear, and
// holding the group key is membership of the mesh. That is not a new exposure:
// the passphrase it is derived from is ALREADY stored in the clear by the
// provisioning subsystem (firmware/PROVISIONING.md -- FF_SECRET keeps a value
// out of GET_STATE, not out of storage), so anyone who can read the one can
// read the other. Caching adds no secret to the device that was not there.
//
// The tag is a single SHA-256 of the passphrase, which is far cheaper to attack
// than the 200k-round KDF. That is only acceptable for the same reason: a
// reader who has the tag also has the key sitting beside it, so the tag is
// never the weakest thing in the record. Do not lift this tag construction
// into anywhere the key is absent.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "kdf.h"

namespace meshrelay {

// Wire layout, little-endian-free (every field is bytes or a fixed string):
//
//   offset  size  field
//   0       4     magic "MKC1"
//   4       1     version, 1
//   5       3     zero padding; a non-zero byte here is a corrupt record
//   8       32    tag, SHA-256 of KEY_CACHE_PREFIX followed by the passphrase
//   40      32    the derived key
//   72      4     check, first 4 bytes of SHA-256 over offsets 0..71
//
static const size_t KEY_CACHE_BYTES = 76;
static const char KEY_CACHE_PREFIX[] = "atakrns-keycache-v1";
static const uint8_t KEY_CACHE_VERSION = 1;

// Build the record that caches `key` for `passphrase`. Always writes all
// KEY_CACHE_BYTES. Deterministic: the same inputs give the same bytes.
void key_cache_build(const char *passphrase, const uint8_t key[KEY_BYTES],
                     uint8_t out[KEY_CACHE_BYTES]);

// Fill `key_out` from `rec` and return true, but only when `rec` is exactly
// KEY_CACHE_BYTES of well-formed record whose check passes AND whose tag was
// built for `passphrase`. On any miss, returns false and leaves `key_out`
// untouched, so a caller that ignores the result cannot pick up rubbish.
bool key_cache_load(const uint8_t *rec, size_t len, const char *passphrase,
                    uint8_t key_out[KEY_BYTES]);

}  // namespace meshrelay
