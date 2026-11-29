// AES-CCM (RFC 3610) over the AES256 block cipher from rweather's Crypto
// library, which the firmware already depends on and which is hardware
// accelerated on ESP32 via AESEsp32.cpp.
//
// WHY NOT mbedTLS: ESP-IDF ships mbedTLS 3.x while this laptop's distro has
// 4.2.0, whose API was restructured. One implementation compiled identically
// on host and device removes that skew, and correctness is pinned by the 48
// reference vectors generated from the Python AESCCM this must interoperate
// with (tools/gen_vectors.py).
//
// Fixed to the parameters mesh.py uses: 12-byte nonce, 4-byte tag.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace meshrelay {

static const size_t CCM_NONCE_LEN = 12;
static const size_t CCM_TAG_LEN = 4;

// out must have room for plain_len + CCM_TAG_LEN.
bool ccm_encrypt(const uint8_t key[32],
                 const uint8_t nonce[CCM_NONCE_LEN],
                 const uint8_t *aad, size_t aad_len,
                 const uint8_t *plain, size_t plain_len,
                 uint8_t *out, size_t out_cap);

// sealed is ciphertext||tag. out must have room for sealed_len - CCM_TAG_LEN.
// Returns false on any authentication failure; out is not trusted then.
bool ccm_decrypt(const uint8_t key[32],
                 const uint8_t nonce[CCM_NONCE_LEN],
                 const uint8_t *aad, size_t aad_len,
                 const uint8_t *sealed, size_t sealed_len,
                 uint8_t *out, size_t out_cap, size_t *out_len);

}  // namespace meshrelay
