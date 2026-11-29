#include "kdf.h"
#include "SHA256.h"
#include <string.h>

namespace meshrelay {

void pbkdf2_hmac_sha256(const uint8_t *pass, size_t pass_len,
                        const uint8_t *salt, size_t salt_len,
                        uint32_t rounds, uint8_t *out, size_t out_len) {
    const size_t HLEN = 32;
    uint32_t block = 1;
    size_t done = 0;
    while (done < out_len) {
        uint8_t u[HLEN], t[HLEN];
        uint8_t ctr[4] = {(uint8_t)(block >> 24), (uint8_t)(block >> 16),
                          (uint8_t)(block >> 8), (uint8_t)block};
        SHA256 h;
        h.resetHMAC(pass, pass_len);
        h.update(salt, salt_len);
        h.update(ctr, 4);
        h.finalizeHMAC(pass, pass_len, u, HLEN);
        memcpy(t, u, HLEN);
        for (uint32_t i = 1; i < rounds; i++) {
            SHA256 hi;
            hi.resetHMAC(pass, pass_len);
            hi.update(u, HLEN);
            hi.finalizeHMAC(pass, pass_len, u, HLEN);
            for (size_t j = 0; j < HLEN; j++) t[j] ^= u[j];
        }
        size_t take = out_len - done < HLEN ? out_len - done : HLEN;
        memcpy(out + done, t, take);
        done += take;
        block++;
    }
}

void derive_key(const char *passphrase, uint8_t out[KEY_BYTES]) {
    pbkdf2_hmac_sha256((const uint8_t *)passphrase, strlen(passphrase),
                       (const uint8_t *)KDF_SALT, sizeof(KDF_SALT) - 1,
                       KDF_ROUNDS, out, KEY_BYTES);
}

void key_fingerprint(const uint8_t key[KEY_BYTES], char out[5]) {
    static const char PREFIX[] = "atakrns-fingerprint";
    SHA256 h;
    uint8_t d[32];
    h.reset();
    h.update(PREFIX, sizeof(PREFIX) - 1);
    h.update(key, KEY_BYTES);
    h.finalize(d, 32);
    static const char *hex = "0123456789abcdef";
    out[0] = hex[d[0] >> 4]; out[1] = hex[d[0] & 0xF];
    out[2] = hex[d[1] >> 4]; out[3] = hex[d[1] & 0xF];
    out[4] = '\0';
}

}  // namespace meshrelay
