"""Desktop tests for mesh_graph.py -- the complete topology from this phone's
point of view, and how mesh_view.py turns it into the picture's rings.

The claims these tests pass around are PeerTable.probable_pairs()-shaped: an
ordered (a, b) meaning "a claims to hear b". A claim only carries traffic when
BOTH ends claim each other -- see mesh_graph's module docstring for why a
one-way digest must not draw a route.
"""

import unittest

import mesh_view
from mesh_graph import MeshGraph


def peer(node_id, direct=False, connected=True, hops=1):
    """A PeerTable.snapshot() row, in the shape mesh_graph reads."""
    return {"node_id": node_id, "connected": connected, "direct": direct,
            "hops_away": hops}


class TestMeshGraph(unittest.TestCase):

    def setUp(self):
        self.graph = MeshGraph()

    def test_direct_peers_are_one_hop_with_no_relays(self):
        topo = self.graph.build(
            "me", [peer("aaa", direct=True), peer("bbb", direct=True)])
        self.assertEqual(topo["hops"], {"aaa": 1, "bbb": 1})
        self.assertEqual(topo["paths"]["aaa"], [])
        self.assertEqual(topo["paths"]["bbb"], [])
        # The evidence lines include this phone's own links to them.
        self.assertIn(("aaa", "me"), topo["edges"])
        self.assertIn(("bbb", "me"), topo["edges"])

    def test_a_mutual_claim_from_a_direct_neighbour_finds_the_second_hop(self):
        # We hear A first-hand, and both digests say they hear B -- whom we
        # have never heard ourselves. B is reachable through A, at 2 hops.
        topo = self.graph.build("me", [peer("aaa", direct=True), peer("bbb")],
                                claims=[("aaa", "bbb"), ("bbb", "aaa")])
        self.assertEqual(topo["hops"]["bbb"], 2)
        self.assertEqual(topo["paths"]["bbb"], ["aaa"])
        self.assertIn(("aaa", "bbb"), topo["edges"])

    def test_a_one_way_claim_does_not_draw_a_route(self):
        # Only A's digest says it hears B. That proves B can be heard by A,
        # not that our frames could ever get to B through A (the 2026-12-17
        # one-way link). B stays out of the graph entirely.
        topo = self.graph.build("me", [peer("aaa", direct=True), peer("bbb")],
                                claims=[("aaa", "bbb")])
        self.assertEqual(topo["hops"], {"aaa": 1})
        self.assertNotIn("bbb", topo["paths"])

    def test_claims_chain_to_a_third_hop(self):
        # A <-> B and B <-> C, all mutually claimed; we only hear A.
        topo = self.graph.build(
            "me", [peer("aaa", direct=True), peer("bbb"), peer("ccc")],
            claims=[("aaa", "bbb"), ("bbb", "aaa"),
                    ("bbb", "ccc"), ("ccc", "bbb")])
        self.assertEqual(topo["hops"]["ccc"], 3)
        self.assertEqual(topo["paths"]["ccc"], ["aaa", "bbb"])

    def test_a_claim_anchored_at_an_unreachable_node_is_not_used(self):
        # Z claims to hear Y, but nothing in the evidence reaches either of
        # them: a claim anchored where we cannot deliver proves nothing.
        topo = self.graph.build(
            "me", [peer("aaa", direct=True), peer("yyy"), peer("zzz")],
            claims=[("zzz", "yyy")])
        self.assertEqual(topo["hops"], {"aaa": 1})
        self.assertNotIn("yyy", topo["hops"])
        self.assertNotIn("zzz", topo["hops"])

    def test_a_direct_link_beats_any_claimed_route(self):
        # B claims C, but we hear C first-hand: one hop, and no relays on it.
        topo = self.graph.build(
            "me", [peer("bbb", direct=True), peer("ccc", direct=True)],
            claims=[("bbb", "ccc"), ("ccc", "bbb")])
        self.assertEqual(topo["hops"]["ccc"], 1)
        self.assertEqual(topo["paths"]["ccc"], [])

    def test_a_claim_cycle_terminates_and_records_the_edge_once(self):
        topo = self.graph.build("me", [peer("aaa", direct=True), peer("bbb")],
                                claims=[("aaa", "bbb"), ("bbb", "aaa")])
        self.assertEqual(topo["hops"], {"aaa": 1, "bbb": 2})
        # One line between the two peers, however many digests claim it.
        self.assertEqual(sum(1 for e in topo["edges"] if set(e) == {"aaa", "bbb"}), 1)

    def test_the_shortest_route_wins_when_two_chains_compete(self):
        # D is two hops from B (direct neighbour) and three from A via C.
        # Whichever chain the walk starts with, the distance must be the
        # shortest one -- a depth-first walk would label D 3 here.
        topo = self.graph.build(
            "me", [peer("bbb", direct=True), peer("aaa", direct=True),
                   peer("ccc"), peer("ddd")],
            claims=[("ccc", "aaa"), ("aaa", "ccc"),
                    ("ddd", "ccc"), ("ccc", "ddd"),
                    ("ddd", "bbb"), ("bbb", "ddd")])
        self.assertEqual(topo["hops"]["ddd"], 2)
        self.assertEqual(topo["paths"]["ddd"], ["bbb"])

    def test_nothing_to_reach_gives_an_empty_graph(self):
        topo = self.graph.build("me", [], claims=[])
        self.assertEqual(topo["hops"], {})
        self.assertEqual(topo["edges"], [])

    def test_edges_are_sorted_for_a_stable_picture(self):
        topo = self.graph.build(
            "me", [peer("zzz", direct=True), peer("aaa", direct=True)],
            claims=[])
        self.assertEqual(topo["edges"], sorted(topo["edges"]))


class TestMeshViewIntegration(unittest.TestCase):
    """The picture: rings, paths and the legacy rule where evidence stops."""

    ME = {"node_id": "me1", "name": "Me", "callsign": "", "radios": ["rnode"]}

    def row(self, radio="rnode", age=5.0, direct_age=5.0):
        return {"radio": radio, "link": radio, "age_s": age,
                "direct_age_s": direct_age,
                "rssi": -40, "snr": 10.0 if direct_age is not None else None,
                "heard": 3, "lost": 0}

    def peer(self, node_id, direct=True, connected=True, hops=1, rows=None):
        return {"node_id": node_id, "name": "", "callsign": "", "age_s": 5.0,
                "connected": connected, "direct": direct, "hops_away": hops,
                "radios": rows if rows is not None
                          else [self.row(direct_age=5.0 if direct else None)]}

    def build(self, peers, **kw):
        return mesh_view.build(self.ME, peers, 180.0, 60.0, **kw)

    def test_a_claimed_second_hop_sits_on_the_outer_ring_with_its_relay(self):
        view = self.build(
            [self.peer("aaa"), self.peer("bbb", direct=False)],
            probable=[("aaa", "bbb"), ("bbb", "aaa")])
        node = {n["node_id"]: n for n in view["nodes"]}["bbb"]
        self.assertEqual(node["ring"], 2)
        self.assertEqual(node["relay_path"], ["aaa"])
        # topology agrees with the nodes it is counted from.
        self.assertEqual(view["topology"]["hops"]["bbb"], 2)
        self.assertEqual(view["topology"]["paths"]["bbb"], ["aaa"])

    def test_a_one_way_claim_leaves_the_node_on_its_observed_distance(self):
        # Same picture, but only A claims B. No route may be drawn, so B falls
        # back to the peer table's own last distance -- and that is 3 here.
        view = self.build(
            [self.peer("aaa"), self.peer("bbb", direct=False, hops=3)],
            probable=[("aaa", "bbb")])
        node = {n["node_id"]: n for n in view["nodes"]}["bbb"]
        self.assertEqual(node["ring"], 3)
        self.assertEqual(node["relay_path"], [])

    def test_a_relayed_node_with_no_claims_keeps_the_legacy_outer_ring(self):
        view = self.build([self.peer("bbb", direct=False, hops=2,
                                     rows=[self.row(direct_age=None)])])
        node = view["nodes"][0]
        self.assertEqual(node["ring"], 2)
        self.assertEqual(node["relay_path"], [])

    def test_a_silent_former_neighbour_stays_on_the_inner_ring(self):
        # Disconnected, last known one hop out: the rule the old two-ring
        # picture used, kept so a node that just fell off does not jump rings.
        view = self.build([self.peer("ddd", direct=False, connected=False,
                                     hops=1, rows=[self.row(age=300.0,
                                                             direct_age=300.0)])])
        node = view["nodes"][0]
        self.assertEqual(node["ring"], 1)

    def test_every_drawn_node_gets_a_distance_and_the_probable_lines_survive(self):
        view = self.build(
            [self.peer("aaa"), self.peer("bbb", direct=False, hops=2)],
            probable=[("aaa", "bbb")])
        for node in view["nodes"]:
            self.assertGreaterEqual(node["ring"], 1)
            self.assertEqual(view["topology"]["hops"][node["node_id"]],
                             node["ring"])
        # The faint claim line is still drawn even though it carries no route.
        self.assertEqual(view["probable"], [{"a": "aaa", "b": "bbb"}])


if __name__ == "__main__":
    unittest.main()