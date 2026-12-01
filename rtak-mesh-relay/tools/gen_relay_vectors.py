"""Reference vectors for RelayPolicy.decide() and RelayBudget.

Clock and jitter are injected so every case is deterministic -- relay.py was
written with exactly that in mind ("with the clock injected, so the whole thing
is testable on a desktop").
"""
import json, os, sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "rtak-bridge", "rtak-public", "app", "src", "main", "python")))
import relay

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "vectors")

# The bench LoRa cost model, matching tools/bench_rnode.py:124.
BITRATE = 3125.0
def airtime(n): return ((n + 19) * 8.0) / BITRATE

class Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t

def fresh(clock, per_minute_s=relay.DEFAULT_BUDGET_S_PER_MIN,
          burst_s=relay.DEFAULT_RELAY_BURST_S):
    budget = relay.RelayBudget(per_minute_s=per_minute_s, clock=clock,
                               burst_s=burst_s)
    return relay.RelayPolicy(airtime_fn=airtime, budget=budget,
                             clock=clock, jitter=lambda: 0.0, name="lora")

T_BEACON, T_COMPACT, T_ZXML, T_FRAG, T_ACK = 0x3, 0x0, 0x1, 0x2, 0x5

out = {
    "bitrate": BITRATE,
    "window_s": relay.DEFAULT_WINDOW_S,
    "snr_floor": relay.SNR_FLOOR,
    "snr_ceiling": relay.SNR_CEILING,
    "tie_jitter_s": relay.TIE_JITTER_S,
    "budget_s_per_min": relay.DEFAULT_BUDGET_S_PER_MIN,
    "burst_s": relay.DEFAULT_RELAY_BURST_S,
    "msg_ttl_s": relay.DEFAULT_MSG_TTL_S,
    "hops_beacon": relay.HOPS_BEACON,
    "hops_position": relay.HOPS_POSITION,
    "hops_oneshot": relay.HOPS_ONESHOT,
    "seen_ttl_s": None,
    "decide": [],
    "budget": [],
}

# ---- decide(): one fresh policy per case, so no cross-contamination -------
cases = []
for hops in (0, 1, 2, 3):
    for kind in (T_BEACON, T_COMPACT, T_ZXML, T_ACK):
        for covered in (False, True):
            for snr in (None, -20.0, -10.0, -5.0, 0.0, 5.0, 10.0, 20.0):
                cases.append((hops, kind, 73, snr, covered))
# a couple of sizes, to exercise the cost model
for plen in (28, 73, 200, 480):
    cases.append((2, T_COMPACT, plen, 0.0, False))

for hops, kind, plen, snr, covered in cases:
    clock = Clock()
    p = fresh(clock)
    d = p.decide(hops=hops, kind=kind, packet_len=plen, snr=snr, covered=covered)
    out["decide"].append({
        "hops": hops, "kind": kind, "packet_len": plen,
        "snr": snr, "covered": covered,
        "relay": bool(d.relay), "delay_s": round(d.delay_s, 9),
        "reason": d.reason,
    })

# ---- fragment memory -----------------------------------------------------
clock = Clock()
p = fresh(clock)
frag = []
d1 = p.decide(hops=2, kind=T_FRAG, packet_len=73, snr=0.0, covered=False,
              msg_id=4242, fragments=4)
frag.append({"step": "first fragment", "relay": bool(d1.relay),
             "delay_s": round(d1.delay_s, 9), "reason": d1.reason})
d2 = p.decide(hops=2, kind=T_FRAG, packet_len=73, snr=0.0, covered=False,
              msg_id=4242, fragments=4)
frag.append({"step": "second fragment, same msg_id", "relay": bool(d2.relay),
             "delay_s": round(d2.delay_s, 9), "reason": d2.reason})
# a message refused for budget must stay refused for all its fragments
clock2 = Clock()
p2 = fresh(clock2, per_minute_s=0.05, burst_s=0.05)   # too small for one frame
d3 = p2.decide(hops=2, kind=T_FRAG, packet_len=480, snr=0.0, covered=False,
               msg_id=77, fragments=8)
d4 = p2.decide(hops=2, kind=T_FRAG, packet_len=480, snr=0.0, covered=False,
               msg_id=77, fragments=8)
frag.append({"step": "over-budget first", "relay": bool(d3.relay),
             "delay_s": round(d3.delay_s, 9), "reason": d3.reason})
frag.append({"step": "over-budget repeat", "relay": bool(d4.relay),
             "delay_s": round(d4.delay_s, 9), "reason": d4.reason})
out["fragments"] = frag

# ---- token bucket: charge, refuse, continuous refill ---------------------
clock = Clock()
b = relay.RelayBudget(per_minute_s=1.5, clock=clock, burst_s=2.0)
steps = []
def note(label, **kw):
    steps.append(dict(label=label, tokens=round(b.tokens(), 9),
                      spent=round(b.spent, 9), refused=b.refused, **kw))
note("fresh")
steps.append({"label": "charge 0.5", "ok": bool(b.charge(0.5)),
              "tokens": round(b.tokens(), 9), "spent": round(b.spent, 9),
              "refused": b.refused})
steps.append({"label": "charge 1.6 (over)", "ok": bool(b.charge(1.6)),
              "tokens": round(b.tokens(), 9), "spent": round(b.spent, 9),
              "refused": b.refused})
clock.t += 30.0     # half a minute of refill = 0.75 s
note("after 30s refill")
clock.t += 600.0    # long idle: must cap at capacity, not keep growing
note("after 600s idle (capped)")
steps.append({"label": "refund 0.25", "given": round(b.refund(0.25), 9),
              "tokens": round(b.tokens(), 9), "spent": round(b.spent, 9),
              "refused": b.refused})
out["budget"] = steps
out["budget_params"] = {"per_minute_s": 1.5, "burst_s": 2.0}

p = os.path.join(OUT, "relay.json")
with open(p, "w") as f:
    json.dump(out, f, indent=1, sort_keys=True)
print("wrote %s (%d decide cases, %d budget steps)"
      % (os.path.abspath(p), len(out["decide"]), len(out["budget"])))
