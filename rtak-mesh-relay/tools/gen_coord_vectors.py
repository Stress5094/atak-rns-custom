"""Vectors for hops_for / heard_directly / message_shape / covers.

These come from rns_bridge._hops_for and relay.covers themselves, not from a
reading of them -- the hop cap per traffic class is load-bearing (it is how a
receiver tells "I can reach that radio" from "somebody is reaching it for me")
and the coverage asymmetry is subtle enough to be worth pinning exactly.
"""
import json, os, sys, types

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "rtak-bridge", "rtak-public", "app", "src", "main", "python")))
import cot_codec as cc
import relay
import rns_bridge as rb

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "vectors")

KINDS = {
    "T_COMPACT": cc.T_COMPACT, "T_ZXML": cc.T_ZXML, "T_FRAG": cc.T_FRAG,
    "T_BEACON": cc.T_BEACON, "T_RELIABLE": cc.T_RELIABLE, "T_ACK": cc.T_ACK,
    "T_MESH": cc.T_MESH, "T_ZCOMPACT": cc.T_ZCOMPACT,
    "T_PARTIAL": cc.T_PARTIAL, "T_RELIABLE_TO": cc.T_RELIABLE_TO,
    "T_BUNDLE": cc.T_BUNDLE, "T_COMPACT_X": cc.T_COMPACT_X,
    "T_ZCOMPACT_X": cc.T_ZCOMPACT_X,
}

hops = []
for label, nib in sorted(KINDS.items(), key=lambda kv: kv[1]):
    ctrl = (cc.PROTOCOL_VERSION << 4) | nib
    frame = bytes([ctrl]) + bytes(range(16))
    cap = rb._hops_for(frame)
    hops.append({"label": label, "nibble": nib, "frame": frame.hex(),
                 "cap": cap})

# a real bundle: travels as far as the frames inside it
inner_a = bytes([cc.CTRL_COMPACT]) + bytes(range(8))
inner_b = bytes([cc.CTRL_COMPACT]) + bytes(range(9))
bundled = cc.bundle([inner_a, inner_b])
hops.append({"label": "bundle of positions", "nibble": cc.T_BUNDLE,
             "frame": bundled.hex(), "cap": rb._hops_for(bundled)})
inner_c = bytes([cc.CTRL_ZXML]) + b"\xaa" * 8
bundled2 = cc.bundle([inner_c, inner_c])
hops.append({"label": "bundle of one-shots", "nibble": cc.T_BUNDLE,
             "frame": bundled2.hex(), "cap": rb._hops_for(bundled2)})
# a nested bundle is a crafted frame, not a legitimate one: depth-limited
nested = bytes([cc.CTRL_BUNDLE, len(bundled)]) + bundled
hops.append({"label": "nested bundle (crafted)", "nibble": cc.T_BUNDLE,
             "frame": nested.hex(), "cap": rb._hops_for(nested)})
hops.append({"label": "empty", "nibble": -1, "frame": "", "cap": rb._hops_for(b"")})

# heard_directly: hops >= cap
direct = []
for h in hops:
    if not h["frame"]:
        continue
    frame = bytes.fromhex(h["frame"])
    for hv in range(0, 5):
        inb = types.SimpleNamespace(hops=hv, frame=frame)
        direct.append({"label": h["label"], "frame": h["frame"], "hops": hv,
                       "direct": bool(rb._heard_directly(inb))})

# message_shape
shapes = []
for label, frame in [
    ("not a fragment", bytes([cc.CTRL_COMPACT]) + b"\x01\x02\x03"),
    ("fragment 0 of 4", bytes([cc.CTRL_FRAG]) + bytes([0x10, 0x92, 0, 4]) + b"\xff" * 8),
    ("fragment 3 of 4", bytes([cc.CTRL_FRAG]) + bytes([0x10, 0x92, 3, 4]) + b"\xff" * 8),
    ("fragment count 0", bytes([cc.CTRL_FRAG]) + bytes([0x00, 0x01, 0, 0]) + b"\xff" * 4),
    ("too short to be a fragment", bytes([cc.CTRL_FRAG, 0x01])),
]:
    mid, n = rb._relay_message_shape(frame)
    shapes.append({"label": label, "frame": frame.hex(),
                   "msg_id": -1 if mid is None else mid, "fragments": n})

# covers(): the asymmetry is the point
DIG2 = relay.digest_build(["a1b2c3", "d4e5f6"])
covers = []
for label, digest, neighbours in [
    ("no digest, some neighbours -> covers (do not relay)", None, ["a1b2c3"]),
    ("empty digest bytes, some neighbours", b"", ["a1b2c3"]),
    ("digest, no neighbours -> covers", DIG2, []),
    ("no digest, no neighbours -> covers", None, []),
    ("digest covers the only neighbour", DIG2, ["a1b2c3"]),
    ("digest covers both neighbours", DIG2, ["a1b2c3", "d4e5f6"]),
    ("digest misses one -> relay", DIG2, ["a1b2c3", "0f0f0f"]),
    ("digest misses all -> relay", DIG2, ["0f0f0f"]),
]:
    covers.append({"label": label,
                   "digest": digest.hex() if digest else "",
                   "digest_is_none": digest is None,
                   "neighbours": list(neighbours),
                   "covers": bool(relay.covers(digest, neighbours))})

out = {"hops": hops, "direct": direct, "shapes": shapes, "covers": covers,
       "beacon_interval_s": rb._BEACON_INTERVAL_S,
       "peer_connected_s": rb._PEER_CONNECTED_S,
       "peer_forget_s": rb._PEER_FORGET_S}
p = os.path.join(OUT, "coord.json")
with open(p, "w") as f:
    json.dump(out, f, indent=1, sort_keys=True)
print("wrote %s (%d hops, %d direct, %d shapes, %d covers)"
      % (os.path.abspath(p), len(hops), len(direct), len(shapes), len(covers)))
