"""The complete topology this phone can see, computed once per picture.

The Mesh tab used to show one thing only: who this radio hears first-hand and,
for everybody else, a distance somebody last observed. This module widens that
to the whole mesh -- every node A can hear directly, plus the nodes reachable
through them -- so the picture is a map of the network instead of a photo of
this phone's own ear.

WHAT AN EDGE IS. Two kinds of evidence, and nothing else:

  direct   A first-hand frame from that peer within the connected window.
           That is proof of adjacency, so it seeds the graph at one hop.

  claimed  Both neighbours' digests say they hear each other -- i.e. every
           node in probable_pairs() that appears as a mutual pair. One node's
           digest claiming another proves only the direction that node can
           HEAR; peers.usable_two_way() exists because a one-way link once
           made 639 hop retransmissions wait on an ack that could never come.
           A picture that drew a route this mesh cannot actually deliver would
           be worse than none, so a claimed edge propagates only when both
           ends claim it. Where we do not have both digests (FM-only peers,
           a neighbour that has not beaconed since its digest aged out), the
           node keeps falling back to the legacy ring rule in mesh_view.py.

WHAT A HOP IS. Transmissions from this phone: 1 for a direct neighbour, and
one more per claimed edge crossed. Paths exclude this phone and the target --
they list only the relays a message travels through.

A claim anchored at a node nothing reaches proves nothing here, however fresh
its digest is: we cannot deliver through a relay we cannot hear. Those pairs
stay visible as probable lines instead (mesh_view passes them through
untouched); they simply do not move anything on this graph.

Deliberately free of RNS and Android imports, and stateless between builds:
one build() call per picture, no clock, 3.8-compatible like its siblings.
"""

from collections import defaultdict, deque


class MeshGraph(object):
    """One build() per picture. Nothing here is cached or mutated in place."""

    def build(self, me_node_id, peers, claims=()):
        """(edges, hops, paths) for every node reachable from `me_node_id`.

        `peers`: peers.PeerTable.snapshot() rows -- node_id/connected/direct
        are read; nothing else is.
        `claims`: iterable of (a, b) ordered pairs meaning "a claims to hear
        b", as PeerTable.probable_pairs() returns them. Pairs whose ends are
        both on the picture but only one-way do not expand the graph -- see
        the module docstring.

        Returns {"edges", "hops", "paths"} where `edges` is a sorted list of
        (sorted-node-id) pairs backing every line drawn between two nodes,
        `hops` maps node_id -> distance from this phone (never for `me`), and
        `paths` maps that node to its relay list ([] when direct or when the
        route is known only as a distance). Nodes no evidence reaches are
        simply absent; mesh_view.py falls back for them.
        """
        known = {}
        for peer in peers or []:
            node_id = peer.get("node_id")
            if node_id and node_id != me_node_id:
                known[node_id] = peer

        # Ordered claims, both directions kept separate: propagation runs
        # claimant <- anchor (the anchor's frames are what the claimant hears),
        # so the anchor of pair (a, b) is b, and (b, a) must exist too before
        # that edge may carry traffic.
        claimed = set()
        by_anchor = defaultdict(list)  # anchor node -> nodes claiming to hear it
        for a, b in claims or []:
            if a and b and a != b and a in known and b in known:
                claimed.add((a, b))
                by_anchor[b].append(a)

        hops = {}          # node_id -> distance from this phone (excl. me)
        parent = {}        # node_id -> the reached node whose claim led here
        edges = set()      # frozenset-free: plain sorted tuples for JSON

        # First-hand hearing is proof of adjacency: seed at one hop, no relays.
        for node_id in list(known):
            if known[node_id].get("direct"):
                hops[node_id] = 1
                parent[node_id] = me_node_id
                edges.add(_pair(me_node_id, node_id))

        # Breadth-first from the direct neighbours outwards, so every node
        # gets its SHORTEST distance however many chains reach it. A node
        # expands its claimed links only once it has been reached itself -- a
        # claim anchored at a node nothing reaches proves nothing (docstring).
        frontier = deque(node_id for node_id in known
                         if hops.get(node_id) == 1)
        while frontier:
            u = frontier.popleft()
            for target in by_anchor.get(u, []):
                # Two-way claimed adjacency: both ends hear each other.
                if (u, target) not in claimed:
                    continue
                edges.add(_pair(u, target))
                if target in hops or target not in known:
                    continue
                hops[target] = hops[u] + 1
                parent[target] = u
                frontier.append(target)

        paths = {}
        for node_id, dist in hops.items():
            if dist <= 1:
                paths[node_id] = []
                continue
            chain = []
            cur = node_id
            while cur != me_node_id and cur in parent:
                chain.append(cur)
                cur = parent[cur]
            chain.reverse()          # first relay ... target
            paths[node_id] = chain[:-1]  # relays only, both endpoints off

        return {"edges": sorted(edges), "hops": hops, "paths": paths}


def _pair(a, b):
    """One undirected edge as a deterministically ordered tuple."""
    x, y = sorted((a, b))
    return (x, y)