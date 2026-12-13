#include "mesh_frame.h"
#include <string.h>

namespace meshrelay {

void derive_nonce(const uint8_t *header, uint8_t out[CCM_NONCE_LEN]) {
    memset(out, 0, CCM_NONCE_LEN);
    // origin(3) || epoch(2) || seq(2) || hops(1), i.e. header[1..9), then
    // 00 00 00 and the frame format.
    memcpy(out, header + 1, HEADER_LEN - 1);
    out[CCM_NONCE_LEN - 1] = FRAME_FORMAT;
}

static void put_header(uint8_t *out, const uint8_t origin[ORIGIN_LEN],
                       uint16_t epoch, uint16_t seq, uint8_t hops) {
    out[0] = CTRL_MESH;
    memcpy(out + 1, origin, ORIGIN_LEN);
    out[4] = (uint8_t)(epoch >> 8);
    out[5] = (uint8_t)(epoch & 0xFF);
    out[6] = (uint8_t)(seq >> 8);
    out[7] = (uint8_t)(seq & 0xFF);
    out[8] = hops;
}

bool wrap(const uint8_t key[32], const uint8_t origin[ORIGIN_LEN],
          uint16_t epoch, uint16_t seq, uint8_t hops,
          const uint8_t *plain, size_t plain_len,
          uint8_t *out, size_t out_cap, size_t *out_len) {
    if (!plain_len || out_cap < plain_len + OVERHEAD) return false;
    if (hops > MAX_HOPS) hops = MAX_HOPS;
    put_header(out, origin, epoch, seq, hops);
    uint8_t nonce[CCM_NONCE_LEN];
    derive_nonce(out, nonce);
    if (!ccm_encrypt(key, nonce, out, AAD_LEN, plain, plain_len,
                     out + HEADER_LEN, out_cap - HEADER_LEN))
        return false;
    if (out_len) *out_len = HEADER_LEN + plain_len + TAG_LEN;
    return true;
}

bool unwrap(const uint8_t key[32], const uint8_t *packet, size_t packet_len,
            Inbound *out) {
    if (!is_mesh(packet, packet_len)) return false;
    if (packet_len < HEADER_LEN + TAG_LEN + 1) return false;
    const size_t sealed_len = packet_len - HEADER_LEN;
    if (sealed_len - TAG_LEN > MAX_FRAME) return false;

    uint8_t nonce[CCM_NONCE_LEN];
    derive_nonce(packet, nonce);
    size_t plain_len = 0;
    if (!ccm_decrypt(key, nonce, packet, AAD_LEN,
                     packet + HEADER_LEN, sealed_len,
                     out->frame, MAX_FRAME, &plain_len))
        return false;

    memcpy(out->origin, packet + 1, ORIGIN_LEN);
    out->epoch = (uint16_t)((packet[4] << 8) | packet[5]);
    out->seq = (uint16_t)((packet[6] << 8) | packet[7]);
    // Authenticated now, but still clamped: a key holder can ask for more
    // hops than the network should spend, and the cap is the network's.
    out->hops = packet[HOPS_OFFSET] > MAX_HOPS ? MAX_HOPS : packet[HOPS_OFFSET];
    out->frame_len = plain_len;
    out->kind = (uint8_t)(out->frame[0] & 0x0F);
    return true;
}

bool forward(const uint8_t key[32], const uint8_t *packet, size_t packet_len,
             uint8_t *out, size_t out_cap, size_t *out_len) {
    if (!is_mesh(packet, packet_len)) return false;
    if (packet_len < HEADER_LEN + TAG_LEN + 1) return false;
    if (out_cap < packet_len) return false;
    uint8_t hops = packet[HOPS_OFFSET];
    if (hops > MAX_HOPS) hops = MAX_HOPS;
    if (hops == 0) return false;
    // Static: an Inbound carries a MAX_FRAME buffer, too large for the stack
    // of the radio callback this runs on. Single-threaded by construction.
    static Inbound in;
    if (!unwrap(key, packet, packet_len, &in)) return false;
    return wrap(key, in.origin, in.epoch, in.seq, (uint8_t)(hops - 1),
                in.frame, in.frame_len, out, out_cap, out_len);
}

}  // namespace meshrelay
