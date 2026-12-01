// Who this node hears DIRECTLY, and what each of them says it hears.
//
// This is what the coverage test runs on. A node relays only when it reaches
// somebody the sender cannot, so it needs two things: its own set of direct
// neighbours (to advertise in its beacons) and each sender's advertised digest
// (to compare against).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "digest.h"

namespace meshrelay {

static const size_t MAX_NEIGHBOURS = 24;
static const double BEACON_INTERVAL_S = 60.0;              // rns_bridge
static const double PEER_CONNECTED_S = BEACON_INTERVAL_S * 3;   // 180 s
static const double PEER_FORGET_S = 600.0;

// mesh.node_id_hex: 3 raw bytes -> 6 lowercase hex characters. The DIGEST
// HASHES THIS STRING, not the raw bytes, so getting it wrong silently
// produces a digest no other node agrees with.
void node_id_hex(const uint8_t origin[3], char out[7]);

// relay.covers(): does the sender already reach everyone we do?
//
// True means "relaying would reach nobody new, so do not". Note the
// DELIBERATE ASYMMETRY with digest_contains(): a MISSING digest reads as
// "covers everything" here and as "contains nothing" there. The pure Bloom
// test must not let absence mean membership; but at this level the question is
// whether to spend airtime, and a node whose beacon has not arrived yet would
// otherwise have every frame it sends relayed by every node that hears it --
// the one thing the budget cannot absorb.
bool covers(const uint8_t *digest, size_t digest_len,
            const char *const *neighbours, size_t n_neighbours);

class NeighbourTable {
 public:
    NeighbourTable() { for (size_t i = 0; i < MAX_NEIGHBOURS; i++) peers_[i].used = false; }

    // A frame heard directly from this origin.
    void note_direct(const uint8_t origin[3], double now_s);
    // That origin's advertised neighbour digest, from its beacon.
    void note_digest(const uint8_t origin[3], const uint8_t *digest,
                     size_t digest_len, double now_s);

    // Our own digest, over the neighbours still inside the connected window.
    void build_own_digest(uint8_t out[DIGEST_BYTES], double now_s) const;

    // The coverage answer for a frame from `sender`.
    bool sender_covers_our_neighbours(const uint8_t sender[3],
                                      double now_s) const;

    size_t connected(double now_s) const;
    size_t size() const;
    void expire(double now_s);

 private:
    struct Peer {
        uint8_t origin[3];
        char hex[7];
        double last_direct_s;
        uint8_t digest[DIGEST_BYTES];
        bool digest_present;   // the node advertised SOMETHING
        size_t digest_len;     // what it advertised; != DIGEST_BYTES is unusable
        bool used;
    };
    Peer peers_[MAX_NEIGHBOURS];
    Peer *find(const uint8_t origin[3]);
    const Peer *find(const uint8_t origin[3]) const;
    Peer *claim(const uint8_t origin[3], double now_s);
};

}  // namespace meshrelay
