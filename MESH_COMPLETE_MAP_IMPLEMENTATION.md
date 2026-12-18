# Complete mesh map: the whole network on the Mesh tab

The Mesh tab used to show one thing only -- this phone's own ear: nodes heard
first-hand on the inner ring, everything else on an outer ring placed by a
distance somebody last observed. This change widens it to a map of the mesh:
every node this phone hears directly, plus the nodes reachable *through* them,
with the relays a message would travel through drawn as dashed lines.

All grading and topology decisions stay in Python; Kotlin only draws, for the
same reason fm_link.audio_plan() exists -- two copies of a rule drift.

## What an edge is (mesh_graph.py)

Two kinds of evidence, and nothing else:

- **direct** -- a first-hand frame from that peer within the connected window.
  That is proof of adjacency, so it seeds the graph at one hop.
- **claimed** -- both neighbours' digests say they hear each other. A Bloom
  digest claiming `b` proves only that `b` can be HEARD by the claimant, and a
  one-way link once made 639 hop retransmissions wait on an ack that could
  never come (peers.usable_two_way's docstring). So a claimed edge propagates
  only when both ends claim it; one-sided claims stay visible as probable lines
  but carry no route.

Breadth-first from the direct neighbours, so every node gets its SHORTEST
distance however many chains reach it. A claim anchored at a node nothing
reaches proves nothing here -- we cannot deliver through a relay we cannot
hear -- and such pairs move nothing on the graph.

Nodes no evidence reaches fall back to the legacy rule in mesh_view.py, so
nothing that used to be drawn disappears:

- a direct neighbour that has gone silent keeps the inner ring;
- everybody else keeps the peer table's last observed distance (`hops_away`),
  and because no route is known for them, none is drawn.

## Output shape (mesh_view.build)

Every node carries `ring` == `hops_away` (its distance in transmissions from
this phone) and `relay_path` (the relays between this phone and it, endpoints
excluded; empty when direct or when the distance is only observed, not routed).
The `topology` block repeats those per node -- `edges`, `hops`, `paths` -- so
the note under the diagram counts from one source.

## Drawing (MeshDiagramView.kt)

- Layout: concentric rings by `ring`, radii spread evenly between inner and
  outer circles so a deep mesh stays on canvas; ids sorted within a ring so
  nodes keep their places across refreshes; odd rings staggered half a step so
  they sit between the inner ring's nodes.
- Routing lines: dashed, thinner and fainter than probable lines, drawn from
  this phone through each named relay to every node with a non-empty
  `relay_path`. The start point is keyed by this phone's real node id (an early
  draft looked up `positions[""]`, which silently failed whenever the id was
  non-empty).
- Legend: the "via relays" entry appears only while routing lines are shown,
  mirroring the probable-line toggle; a per-phone switch lives on the Mesh tab.

## Tests (test_mesh_graph.py)

Covers direct seeding, mutual-claim second-hop discovery with its relay path,
one-way claims refusing to draw a route, three-hop chains, unreachable anchors
being ignored, a direct link beating a claimed route, competing chains
resolving to the shortest distance (a depth-first walk would fail this), claim
cycles terminating, and the mesh_view integration: rings, fallbacks and the
legacy inner/outer rules.

## Files

- `app/src/main/python/mesh_graph.py` (new) -- the graph itself.
- `app/src/main/python/mesh_view.py` -- claims in, rings/paths out, legacy
  fallback kept.
- `app/src/main/java/io/github/stress5094/customrnsbridge/MeshDiagramView.kt`
  -- layout by ring, routing lines, legend.
- `app/src/main/java/io/github/stress5094/customrnsbridge/MainActivity.kt` --
  routing toggle, note text.
- `app/src/main/python/test_mesh_graph.py` (new).

Branch: `feature/mesh-complete-map`, based on 961a9d8. Not yet run on hardware.