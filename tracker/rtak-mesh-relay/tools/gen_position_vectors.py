"""Vectors for the tracker's position encoder, from cot_codec.encode_compact.

Coordinates here are SYNTHETIC on purpose. Real fixes from the bench GNSS are
position data and must not end up in a file that could be published -- see the
project's privacy rules.
"""
import json, os, sys, calendar, time
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "rtak-bridge", "rtak-public", "app", "src", "main", "python")))
import cot_codec as c

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "vectors")

def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(ts))

def build(uid, typ, how, epoch, stale_s, lat, lon,
          hae=None, ce=None, callsign=None, battery=None):
    pt = '<point lat="%.7f" lon="%.7f"' % (lat, lon)
    if hae is not None: pt += ' hae="%.1f"' % hae
    if ce is not None:  pt += ' ce="%.1f"' % ce
    pt += '/>'
    det = ''
    if callsign: det += '<contact callsign="%s"/>' % callsign
    if battery is not None: det += '<status battery="%d"/>' % battery
    x = ('<event version="2.0" uid="%s" type="%s" how="%s" time="%s" '
         'start="%s" stale="%s">%s<detail>%s</detail></event>'
         % (uid, typ, how, iso(epoch), iso(epoch), iso(epoch + stale_s), pt, det))
    return ET.fromstring(x.encode())

EPOCH = calendar.timegm((2026, 11, 22, 18, 0, 0, 0, 0, 0))

cases = []
def add(label, **kw):
    root = build(**kw)
    f = c.encode_compact(root, None)
    assert f, label
    cases.append({
        "label": label,
        "uid": kw["uid"], "type": kw["typ"], "how": kw["how"],
        "type_index": c.TYPE_TABLE.index(kw["typ"]),
        "how_index": c.HOW_TABLE.index(kw["how"]),
        "epoch": kw["epoch"], "stale_s": kw["stale_s"],
        "lat_e7": int(round(kw["lat"] * 1e7)),
        "lon_e7": int(round(kw["lon"] * 1e7)),
        "hae": None if kw.get("hae") is None else int(round(kw["hae"])),
        "ce": None if kw.get("ce") is None else int(round(kw["ce"])),
        "callsign": kw.get("callsign"),
        "battery": kw.get("battery"),
        "frame": f.hex(),
    })

LAT, LON = 51.4779000, -0.0014500      # synthetic: Greenwich
add("minimal",      uid="T1", typ="a-f-G-U-C", how="m-g", epoch=EPOCH, stale_s=120, lat=LAT, lon=LON)
add("hae",          uid="T1", typ="a-f-G-U-C", how="m-g", epoch=EPOCH, stale_s=120, lat=LAT, lon=LON, hae=47.0)
add("hae+ce",       uid="T1", typ="a-f-G-U-C", how="m-g", epoch=EPOCH, stale_s=120, lat=LAT, lon=LON, hae=47.0, ce=12.0)
add("full",         uid="RTAK-TRACKER-01", typ="a-f-G-U-C", how="m-g", epoch=EPOCH,
    stale_s=120, lat=LAT, lon=LON, hae=47.0, ce=12.0, callsign="TRACKER01", battery=88)
add("vehicle",      uid="EXC4", typ="a-f-G-E-V-C", how="m-g", epoch=EPOCH, stale_s=300,
    lat=LAT, lon=LON, hae=47.0, ce=5.0, callsign="EXCAVATOR-4", battery=61)
add("negative hae", uid="T2", typ="a-f-G-U-C", how="m-g", epoch=EPOCH, stale_s=120,
    lat=-33.8568000, lon=151.2153000, hae=-15.0, ce=3.0)
add("southwest",    uid="T3", typ="a-f-G-U-C", how="m-g", epoch=EPOCH, stale_s=60,
    lat=-54.8019000, lon=-68.3030000, hae=5.0, ce=250.0)
add("long stale",   uid="T4", typ="a-f-G-U-C", how="m-g", epoch=EPOCH, stale_s=3600,
    lat=LAT, lon=LON, hae=47.0, ce=12.0)
add("zero hae",     uid="T5", typ="a-f-G-U-C", how="m-g", epoch=EPOCH, stale_s=120,
    lat=LAT, lon=LON, hae=0.0, ce=1.0)

out = {"ctrl": c.CTRL_COMPACT, "cases": cases,
       "type_table_head": c.TYPE_TABLE[:12], "how_table_head": c.HOW_TABLE[:8]}
p = os.path.join(OUT, "position.json")
with open(p, "w") as fh: json.dump(out, fh, indent=1, sort_keys=True)
print("wrote %s (%d cases)" % (os.path.abspath(p), len(cases)))

# Round-trip every case through the real decoder, so a vector that encodes but
# does not decode cannot slip into the suite.
for cs in cases:
    xml = c.decode(bytes.fromhex(cs["frame"]), c.SaRx(), 0, now=EPOCH)
    r = ET.fromstring(xml)
    pt = r.find("point")
    assert abs(float(pt.get("lat")) * 1e7 - cs["lat_e7"]) < 2, cs["label"]
    assert abs(float(pt.get("lon")) * 1e7 - cs["lon_e7"]) < 2, cs["label"]
    assert r.get("uid") == cs["uid"], cs["label"]
print("all %d round-tripped through cot_codec.decode()" % len(cases))
