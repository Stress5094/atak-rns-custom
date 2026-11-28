// PBKDF2-HMAC-SHA256, matching mesh.derive_key(): 200000 rounds over the
// fixed salt "atakrns-mesh-v1", 32-byte output.
//
// 200k rounds is seconds on an ESP32-S3, so a device derives once and caches
// the result; this is not on any per-frame path.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace meshrelay {

static const uint32_t KDF_ROUNDS = 200000;
static const char KDF_SALT[] = "atakrns-mesh-v1";
static const size_t KEY_BYTES = 32;

void pbkdf2_hmac_sha256(const uint8_t *pass, size_t pass_len,
                        const uint8_t *salt, size_t salt_len,
                        uint32_t rounds, uint8_t *out, size_t out_len);

// mesh.derive_key(passphrase) -> 32-byte group key.
void derive_key(const char *passphrase, uint8_t out[KEY_BYTES]);

// mesh.key_fingerprint(key) -> first 2 bytes of sha256(key), lowercase hex.
// Used to tell "wrong passphrase" from "link broken" in a status line.
void key_fingerprint(const uint8_t key[KEY_BYTES], char out[5]);

}  // namespace meshrelay
