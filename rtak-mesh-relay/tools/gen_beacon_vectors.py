"""Beacon wire-format vectors, from cot_codec.encode_beacon/decode_beacon.

Phase 1 needs beacons for one reason: a node must advertise its own neighbour
digest, or its peers cannot run the coverage test and will relay for it far too
eagerly. Position/fix slots are exercised too so the decoder's fixed read order
is pinned, even though Phase 1 never sends them.
"""
import json, os, sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "rtak-bridge", "rtak-public", "app", "src", "main", "python")))
import cot_codec as c
import relay

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "vectors")

def h(b): return b.hex() if b else ""

def _ser(v):
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).hex()
    if isinstance(v, (list, tuple)):
        return [_ser(x) for x in v]
    return v

cases = []
def add(label, **kw):
    frame = c.encode_beacon(**kw)
    b = c.decode_beacon(frame, node_id="a1b2c3")
    cases.append({
        "label": label,
        "frame": frame.hex(),
        "args": {k: _ser(v) for k, v in kw.items() if k != "node_id"},
        "decoded": {
            "seq": b.seq,
            "callsign": b.callsign,
            "name": b.name,
            "digest": h(b.digest),
            "heard_count": len(b.heard or []),
            "position": h(b.position),
            "fix": None if b.fix is None else
                   {"lat": b.fix.lat, "lon": b.fix.lon, "time": b.fix.time},
        },
    })

DIG = relay.digest_build(["a1b2c3", "d4e5f6"])
DIG16 = relay.digest_build(["%06x" % (i * 0x010203 + 7) for i in range(16)])

add("bare", node_id="a1b2c3", seq=0)
add("seq max", node_id="a1b2c3", seq=0xFFFFFFFF)
add("name only", node_id="a1b2c3", seq=7, name="Heltec LoRa32 v4")
add("callsign+name", node_id="a1b2c3", seq=42, callsign="TRACKER-1",
    name="Heltec LoRa32 v4")
add("digest only", node_id="a1b2c3", seq=9, digest=DIG)
add("name+digest (what a tracker sends)", node_id="a1b2c3", seq=1234,
    name="RTAK-TRACKER", digest=DIG)
add("digest of 16 neighbours", node_id="a1b2c3", seq=5, name="N",
    digest=DIG16)
add("utf8 name", node_id="a1b2c3", seq=3, name="Héltec ünit")
add("empty strings read back as None", node_id="a1b2c3", seq=4,
    callsign="", name="")
# the appended slots, in their fixed order
TAGS = [bytes([0x11, 0x22]), bytes([0x33, 0x44])]
add("heard present", node_id="a1b2c3", seq=11, name="N", digest=DIG,
    heard=TAGS)
POS = bytes([c.CTRL_COMPACT]) + bytes(range(18))
add("position forces the heard slot", node_id="a1b2c3", seq=12, name="N",
    digest=DIG, position=POS)
FIX = c.pack_beacon_fix(54.123456, -2.654321, 1763800000)
add("fix forces both earlier slots", node_id="a1b2c3", seq=13, name="N",
    digest=DIG, fix=FIX)
add("heard+position+fix", node_id="a1b2c3", seq=14, name="N", digest=DIG,
    heard=TAGS, position=POS, fix=FIX)

out = {
    "ctrl_beacon": c.CTRL_BEACON,
    "heard_tag_len": c.HEARD_TAG_LEN,
    "beacon_fix_len": c.BEACON_FIX_LEN,
    "cases": cases,
}

# Truncation must be tolerated, not fatal: an older sender's beacon simply
# stops early, and decode_beacon treats that as the ordinary case.
full = c.encode_beacon(node_id="a1b2c3", seq=99, callsign="CS", name="NM",
                       digest=DIG, heard=TAGS, position=POS, fix=FIX)
trunc = []
for cut in range(1, len(full)):
    sub = full[:cut]
    try:
        b = c.decode_beacon(sub, node_id="a1b2c3")
        trunc.append({"len": cut, "ok": True, "seq": b.seq,
                      "callsign": b.callsign, "name": b.name,
                      "digest": h(b.digest), "heard_count": len(b.heard or []),
                      "position": h(b.position),
                      "has_fix": b.fix is not None})
    except Exception as e:
        trunc.append({"len": cut, "ok": False, "error": type(e).__name__})
out["full_frame"] = full.hex()
out["truncations"] = trunc

p = os.path.join(OUT, "beacon.json")
with open(p, "w") as f:
    json.dump(out, f, indent=1, sort_keys=True)
print("wrote %s (%d cases, %d truncations)"
      % (os.path.abspath(p), len(cases), len(trunc)))
