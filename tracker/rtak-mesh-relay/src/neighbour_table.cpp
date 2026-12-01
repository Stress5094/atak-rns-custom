#include "neighbour_table.h"
#include <string.h>

namespace meshrelay {

void node_id_hex(const uint8_t origin[3], char out[7]) {
    static const char *h = "0123456789abcdef";
    for (size_t i = 0; i < 3; i++) {
        out[i * 2] = h[origin[i] >> 4];
        out[i * 2 + 1] = h[origin[i] & 0x0F];
    }
    out[6] = '\0';
}

bool covers(const uint8_t *digest, size_t digest_len,
            const char *const *neighbours, size_t n_neighbours) {
    // ONLY an absent digest means "covers everything". A digest that is
    // PRESENT but unusable (wrong size) is not the same thing: Python's
    // covers(b"", [...]) is False, because b"" is not None and the Bloom test
    // then fails for every neighbour. Collapsing the two would silence
    // relaying for a node advertising a malformed digest.
    if (!digest) return true;
    if (n_neighbours == 0) return true;
    for (size_t i = 0; i < n_neighbours; i++)
        if (!digest_contains(digest, digest_len, neighbours[i])) return false;
    return true;
}

NeighbourTable::Peer *NeighbourTable::find(const uint8_t origin[3]) {
    for (size_t i = 0; i < MAX_NEIGHBOURS; i++)
        if (peers_[i].used && memcmp(peers_[i].origin, origin, 3) == 0)
            return &peers_[i];
    return 0;
}

const NeighbourTable::Peer *NeighbourTable::find(const uint8_t origin[3]) const {
    for (size_t i = 0; i < MAX_NEIGHBOURS; i++)
        if (peers_[i].used && memcmp(peers_[i].origin, origin, 3) == 0)
            return &peers_[i];
    return 0;
}

NeighbourTable::Peer *NeighbourTable::claim(const uint8_t origin[3],
                                            double now_s) {
    Peer *p = find(origin);
    if (p) return p;
    for (size_t i = 0; i < MAX_NEIGHBOURS; i++) {
        if (peers_[i].used) continue;
        p = &peers_[i];
        memcpy(p->origin, origin, 3);
        node_id_hex(origin, p->hex);
        p->last_direct_s = now_s;
        p->digest_present = false;
        p->digest_len = 0;
        p->used = true;
        return p;
    }
    // Full: evict the stalest, so a table that fills cannot lock out a node
    // that is actually present.
    Peer *oldest = &peers_[0];
    for (size_t i = 1; i < MAX_NEIGHBOURS; i++)
        if (peers_[i].last_direct_s < oldest->last_direct_s) oldest = &peers_[i];
    memcpy(oldest->origin, origin, 3);
    node_id_hex(origin, oldest->hex);
    oldest->last_direct_s = now_s;
    oldest->digest_present = false;
    oldest->digest_len = 0;
    return oldest;
}

void NeighbourTable::note_direct(const uint8_t origin[3], double now_s) {
    Peer *p = claim(origin, now_s);
    p->last_direct_s = now_s;
}

void NeighbourTable::note_digest(const uint8_t origin[3],
                                 const uint8_t *digest, size_t digest_len,
                                 double now_s) {
    Peer *p = claim(origin, now_s);
    // decode_beacon() gives an EMPTY digest field back as absent (Python's
    // `value or None`), so len 0 means "this node advertised nothing".
    // A non-empty digest of the WRONG size is different: it is present, and
    // the coverage test must fail it rather than read as "covers everything".
    if (!digest || digest_len == 0) {
        p->digest_present = false;
        p->digest_len = 0;
    } else {
        p->digest_present = true;
        p->digest_len = digest_len;
        if (digest_len == DIGEST_BYTES) memcpy(p->digest, digest, DIGEST_BYTES);
    }
}

void NeighbourTable::build_own_digest(uint8_t out[DIGEST_BYTES],
                                      double now_s) const {
    const char *ids[MAX_NEIGHBOURS];
    size_t n = 0;
    for (size_t i = 0; i < MAX_NEIGHBOURS; i++) {
        if (!peers_[i].used) continue;
        if (now_s - peers_[i].last_direct_s > PEER_CONNECTED_S) continue;
        ids[n++] = peers_[i].hex;
    }
    digest_build(ids, n, out);
}

bool NeighbourTable::sender_covers_our_neighbours(const uint8_t sender[3],
                                                  double now_s) const {
    const Peer *s = find(sender);
    const uint8_t *digest = 0;
    size_t digest_len = 0;
    if (s && s->digest_present) {
        digest_len = s->digest_len;
        // Only a correctly-sized digest has real bytes behind it; a
        // wrong-sized one is represented by a non-null pointer and its own
        // length, so digest_contains() refuses it exactly as Python does.
        digest = (digest_len == DIGEST_BYTES) ? s->digest : (const uint8_t *)"";
    }
    // The sender is excluded because it obviously reaches itself, and this
    // node because the sender demonstrably reached us -- the frame is in our
    // hands. What is left is the coverage a relay would add.
    const char *others[MAX_NEIGHBOURS];
    size_t n = 0;
    for (size_t i = 0; i < MAX_NEIGHBOURS; i++) {
        if (!peers_[i].used) continue;
        if (memcmp(peers_[i].origin, sender, 3) == 0) continue;
        if (now_s - peers_[i].last_direct_s > PEER_CONNECTED_S) continue;
        others[n++] = peers_[i].hex;
    }
    return covers(digest, digest_len, others, n);
}

size_t NeighbourTable::connected(double now_s) const {
    size_t n = 0;
    for (size_t i = 0; i < MAX_NEIGHBOURS; i++)
        if (peers_[i].used && now_s - peers_[i].last_direct_s <= PEER_CONNECTED_S)
            n++;
    return n;
}

size_t NeighbourTable::size() const {
    size_t n = 0;
    for (size_t i = 0; i < MAX_NEIGHBOURS; i++) if (peers_[i].used) n++;
    return n;
}

void NeighbourTable::expire(double now_s) {
    for (size_t i = 0; i < MAX_NEIGHBOURS; i++)
        if (peers_[i].used && now_s - peers_[i].last_direct_s > PEER_FORGET_S)
            peers_[i].used = false;
}

}  // namespace meshrelay
