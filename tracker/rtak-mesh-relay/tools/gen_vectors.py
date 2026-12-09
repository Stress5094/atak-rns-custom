"""Generate reference vectors for the C++ mesh-relay port.

Run with a python that has `cryptography` (the RNS pipx venv does). Imports the
REAL mesh.py / relay.py so the vectors are authoritative rather than a
re-derivation of the spec. Lives outside app/src/main/python on purpose --
Chaquopy ships anything left in that directory to the phone.
"""
import json, os, struct, sys

RTAK_PY = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "app", "src", "main", "python"))
sys.path.insert(0, RTAK_PY)

import cot_codec, mesh, relay
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "vectors")
PASSPHRASE = "bench-phase1-vectors"          # test only; not an operational key
KEY = mesh.derive_key(PASSPHRASE)

def h(b): return b.hex()

# ---- 1. key derivation ---------------------------------------------------
keyvec = {
    "kdf": "pbkdf2-hmac-sha256",
    "rounds": mesh.KDF_ROUNDS,
    "salt": mesh.KDF_SALT.decode(),
    "key_bytes": mesh.KEY_BYTES,
    "cases": [],
}
for p in (PASSPHRASE, "a", "correct horse battery staple", "ümlaut-é"):
    k = mesh.derive_key(p)
    keyvec["cases"].append({"passphrase": p, "key": h(k),
                            "rounds": mesh.KDF_ROUNDS, "fingerprint": mesh.key_fingerprint(k)})

# Reduced-round cases: same code path, cheap enough to run in every build.
# The full-round cases above still run, so the real cost is pinned too.
for _p, _r in (("short", 1), ("short", 2), ("bench", 1000)):
    _k = mesh.derive_key(_p, rounds=_r)
    keyvec["cases"].append({"passphrase": _p, "key": h(_k), "rounds": _r,
                            "fingerprint": mesh.key_fingerprint(_k)})

# ---- 2. bloom digest -----------------------------------------------------
digvec = {"digest_bytes": relay.DIGEST_BYTES, "hashes": relay.DIGEST_HASHES,
          "cases": []}
sets = [[], ["a1b2c3"], ["a1b2c3", "d4e5f6"],
        ["%06x" % (i * 0x010203 + 7) for i in range(16)]]
probes = ["a1b2c3", "d4e5f6", "000000", "ffffff", "123456"]
for s in sets:
    d = relay.digest_build(s)
    digvec["cases"].append({
        "node_ids": s, "digest": h(d),
        "contains": {p: relay.digest_contains(d, p) for p in probes},
    })
# an unusable digest must read as "covers nothing"
digvec["unusable"] = {
    "empty":      relay.digest_contains(b"", "a1b2c3"),
    "wrong_size": relay.digest_contains(b"\xff" * 4, "a1b2c3"),
}

# ---- 3. mesh frames ------------------------------------------------------
# Mirrors Mesh.wrap() exactly, using mesh's own nonce derivation + constants.
def wrap_exact(key, origin_hex, epoch, seq, hops, plaintext):
    origin = mesh.node_id_bytes(origin_hex)
    header = (bytes([cot_codec.CTRL_MESH]) + origin
              + struct.pack(">HH", epoch, seq) + bytes([hops]))
    sealed = AESCCM(key, tag_length=mesh.TAG_LEN).encrypt(
        mesh._nonce(header), bytes(plaintext), header[:mesh.AAD_LEN])
    return header + sealed

framevec = {
    "ctrl_mesh": cot_codec.CTRL_MESH,
    "protocol_version": cot_codec.PROTOCOL_VERSION,
    "header_len": mesh.HEADER_LEN, "aad_len": mesh.AAD_LEN,
    "tag_len": mesh.TAG_LEN, "overhead": mesh.OVERHEAD,
    "max_hops": mesh.MAX_HOPS,
    "key": h(KEY), "passphrase": PASSPHRASE,
    "cases": [],
}
inners = [
    ("beacon-ish",   bytes([cot_codec.CTRL_BEACON]) + b"\x01\x02\x03"),
    ("position-ish", bytes([cot_codec.CTRL_COMPACT]) + bytes(range(20))),
    ("oneshot-ish",  bytes([cot_codec.CTRL_ZXML]) + b"\xff" * 40),
    ("single-byte",  bytes([cot_codec.CTRL_COMPACT])),
]
seq = 0
for origin_hex in ("a1b2c3", "000001"):
    for epoch in (0, 7, 0x1234):
        for hops in (0, 2, 3):
            for label, inner in inners:
                seq = (seq + 1) & 0xFFFF
                frame = wrap_exact(KEY, origin_hex, epoch, seq, hops, inner)
                # Verify against the real unwrap, with a fresh Mesh so the
                # duplicate cache never fires.
                m = mesh.Mesh(node_id="ffffff", key=KEY)
                got = m.unwrap(frame)
                assert got is not None, (origin_hex, epoch, seq, hops, label)
                assert got.frame == inner
                nonce = mesh._nonce(frame[:mesh.HEADER_LEN])
                framevec["cases"].append({
                    "label": label, "origin": origin_hex, "epoch": epoch,
                    "seq": seq, "hops": hops,
                    "inner": h(inner), "frame": h(frame), "nonce": h(nonce),
                    "kind": inner[0] & 0x0F,
                    "unwrapped": {"origin": mesh.node_id_hex(got.origin),
                                  "epoch": got.epoch, "seq": got.seq,
                                  "hops": got.hops, "frame": h(got.frame)},
                })
# forgery + tamper must be rejected
m = mesh.Mesh(node_id="ffffff", key=KEY)
good = wrap_exact(KEY, "a1b2c3", 1, 9001, 2, b"\x0f\x01\x02")
bad_tag = bytearray(good); bad_tag[-1] ^= 0xFF
bad_origin = bytearray(good); bad_origin[1] ^= 0xFF
hops_only = bytearray(good); hops_only[mesh.HEADER_LEN - 1] = 1
framevec["rejects"] = {
    "good_accepts":      m.unwrap(bytes(good)) is not None,
    "tampered_tag":      mesh.Mesh("ffffff", KEY).unwrap(bytes(bad_tag)) is None,
    "tampered_origin":   mesh.Mesh("ffffff", KEY).unwrap(bytes(bad_origin)) is None,
    "wrong_key":         mesh.Mesh("ffffff", mesh.derive_key("other")).unwrap(bytes(good)) is None,
    "truncated":         mesh.Mesh("ffffff", KEY).unwrap(bytes(good[:-1])) is None,
}
# Frame format 2: hops is INSIDE the AAD, so rewriting it must be rejected.
hv = mesh.Mesh("ffffff", KEY).unwrap(bytes(hops_only))
framevec["hops_tamper"] = {
    "frame": h(bytes(hops_only)),
    "accepts": hv is not None,
    "hops_read": None if hv is None else hv.hops,
}
# Relaying re-seals: the C++ forward() must produce exactly what mesh.py's does.
framevec["forwards"] = []
relay_node = mesh.Mesh(node_id="eeeeee", key=KEY)
for c in framevec["cases"]:
    out = relay_node.forward(bytes.fromhex(c["frame"]))
    framevec["forwards"].append({"in": c["frame"],
                                 "out": None if out is None else h(out)})

for name, obj in (("keys", keyvec), ("digest", digvec), ("frames", framevec)):
    p = os.path.join(OUT, name + ".json")
    with open(p, "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
    print("wrote %s (%d bytes)" % (os.path.abspath(p), os.path.getsize(p)))
