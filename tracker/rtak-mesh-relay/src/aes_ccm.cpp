#include "aes_ccm.h"
#include "AES.h"
#include <string.h>

namespace meshrelay {
namespace {

const size_t BLK = 16;
// L is the size of the length field. 15 - nonce_len = 3, so L' = L - 1 = 2.
const uint8_t L_FIELD = 15 - CCM_NONCE_LEN;  // 3
const uint8_t L_PRIME = L_FIELD - 1;         // 2

void xor_into(uint8_t *dst, const uint8_t *src, size_t n) {
    for (size_t i = 0; i < n; i++) dst[i] ^= src[i];
}

// CBC-MAC state: y = E(y ^ block), one block at a time.
struct CbcMac {
    AES256 &aes;
    uint8_t y[BLK];
    size_t fill;
    explicit CbcMac(AES256 &a) : aes(a), fill(0) { memset(y, 0, BLK); }
    void block(const uint8_t *b) {
        uint8_t t[BLK];
        memcpy(t, y, BLK);
        xor_into(t, b, BLK);
        aes.encryptBlock(y, t);
    }
    // Feed arbitrary-length data, zero-padding the final partial block.
    void feed(const uint8_t *p, size_t n) {
        uint8_t buf[BLK];
        while (n >= BLK) { block(p); p += BLK; n -= BLK; }
        if (n) { memset(buf, 0, BLK); memcpy(buf, p, n); block(buf); }
    }
};

// A_i = L' | nonce | counter(L bytes, big endian)
void ctr_block(uint8_t a[BLK], const uint8_t *nonce, uint32_t counter) {
    memset(a, 0, BLK);
    a[0] = L_PRIME;
    memcpy(a + 1, nonce, CCM_NONCE_LEN);
    for (size_t i = 0; i < L_FIELD; i++)
        a[BLK - 1 - i] = (uint8_t)((counter >> (8 * i)) & 0xFF);
}

// Build B0 and the authenticated-data prefix, then MAC the plaintext.
// Returns the raw (unencrypted) tag in `tag`.
void cbc_mac_tag(AES256 &aes, const uint8_t *nonce,
                 const uint8_t *aad, size_t aad_len,
                 const uint8_t *plain, size_t plain_len,
                 uint8_t tag[CCM_TAG_LEN]) {
    CbcMac mac(aes);
    uint8_t b0[BLK];
    memset(b0, 0, BLK);
    // flags = 64*Adata + 8*M' + L' ; M' = (M-2)/2
    const uint8_t m_prime = (uint8_t)((CCM_TAG_LEN - 2) / 2);
    b0[0] = (uint8_t)((aad_len ? 0x40 : 0x00) | (m_prime << 3) | L_PRIME);
    memcpy(b0 + 1, nonce, CCM_NONCE_LEN);
    for (size_t i = 0; i < L_FIELD; i++)
        b0[BLK - 1 - i] = (uint8_t)((plain_len >> (8 * i)) & 0xFF);
    mac.block(b0);

    if (aad_len) {
        // Length encoding for 0 < a < 2^16 - 2^8, then the data, then
        // zero-pad to a block boundary. Longer AADs use a different prefix;
        // this layer's AAD is 7 bytes and a cap keeps the unreachable case
        // from silently encoding wrongly.
        uint8_t buf[BLK];
        memset(buf, 0, BLK);
        if (aad_len >= 0xFF00) { memset(tag, 0, CCM_TAG_LEN); return; }
        buf[0] = (uint8_t)(aad_len >> 8);
        buf[1] = (uint8_t)(aad_len & 0xFF);
        size_t take = aad_len < (BLK - 2) ? aad_len : (BLK - 2);
        memcpy(buf + 2, aad, take);
        mac.block(buf);
        if (aad_len > take) mac.feed(aad + take, aad_len - take);
    }
    if (plain_len) mac.feed(plain, plain_len);
    memcpy(tag, mac.y, CCM_TAG_LEN);
}

void ctr_crypt(AES256 &aes, const uint8_t *nonce,
               const uint8_t *in, size_t len, uint8_t *out) {
    uint8_t a[BLK], s[BLK];
    uint32_t counter = 1;
    size_t off = 0;
    while (off < len) {
        ctr_block(a, nonce, counter++);
        aes.encryptBlock(s, a);
        size_t n = len - off < BLK ? len - off : BLK;
        for (size_t i = 0; i < n; i++) out[off + i] = in[off + i] ^ s[i];
        off += n;
    }
}

void encrypt_tag(AES256 &aes, const uint8_t *nonce, uint8_t tag[CCM_TAG_LEN]) {
    uint8_t a[BLK], s0[BLK];
    ctr_block(a, nonce, 0);
    aes.encryptBlock(s0, a);
    xor_into(tag, s0, CCM_TAG_LEN);
}

}  // namespace

bool ccm_encrypt(const uint8_t key[32], const uint8_t nonce[CCM_NONCE_LEN],
                 const uint8_t *aad, size_t aad_len,
                 const uint8_t *plain, size_t plain_len,
                 uint8_t *out, size_t out_cap) {
    if (out_cap < plain_len + CCM_TAG_LEN) return false;
    AES256 aes;
    if (!aes.setKey(key, 32)) return false;
    uint8_t tag[CCM_TAG_LEN];
    cbc_mac_tag(aes, nonce, aad, aad_len, plain, plain_len, tag);
    ctr_crypt(aes, nonce, plain, plain_len, out);
    encrypt_tag(aes, nonce, tag);
    memcpy(out + plain_len, tag, CCM_TAG_LEN);
    return true;
}

bool ccm_decrypt(const uint8_t key[32], const uint8_t nonce[CCM_NONCE_LEN],
                 const uint8_t *aad, size_t aad_len,
                 const uint8_t *sealed, size_t sealed_len,
                 uint8_t *out, size_t out_cap, size_t *out_len) {
    if (sealed_len < CCM_TAG_LEN) return false;
    const size_t plain_len = sealed_len - CCM_TAG_LEN;
    if (out_cap < plain_len) return false;
    AES256 aes;
    if (!aes.setKey(key, 32)) return false;

    ctr_crypt(aes, nonce, sealed, plain_len, out);

    uint8_t want[CCM_TAG_LEN];
    cbc_mac_tag(aes, nonce, aad, aad_len, out, plain_len, want);
    encrypt_tag(aes, nonce, want);

    // Constant-time compare: a timing oracle on the tag is how a forgery
    // gets refined one byte at a time.
    uint8_t diff = 0;
    for (size_t i = 0; i < CCM_TAG_LEN; i++) diff |= want[i] ^ sealed[plain_len + i];
    if (diff) { memset(out, 0, plain_len); return false; }
    if (out_len) *out_len = plain_len;
    return true;
}

}  // namespace meshrelay
