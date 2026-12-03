# OpenTAK integration

How a device that has an RNode (a phone running the app, or the laptop)
publishes the mesh's traffic to an OpenTAK / TAK server so the whole mesh
shows up on the server's map, and — in a later phase — lets clients on that
server reach back into the mesh.

## What "showing up on a TAK server" means

A TAK server (FreeTAKServer, OpenTAKServer, TAK Server) is a CoT aggregator:
clients connect over TCP (optionally TLS) and exchange back-to-back CoT XML
delimited by `</event>`. The app already frames CoT-over-TCP exactly this way
on the server side (`CotTakServerBridgeService`), so the gateway is a thin
client of that same protocol.

```
mesh frame (compact)  --decode_compact-->  CoT XML  -->  TAK server socket
TAK server socket  --split on </event>-->  CoT XML  --encode_compact-->  mesh frame
```

Everything is already present: `cot_codec` does the translation, `eligibility`
and `gateway` own the airtime rules, and the `</event>` framing is the same
the bridge already uses. The gateway adds only the *server connection* and the
*downlink gate*.

## Where it runs

`tak_gateway.py` is a single module, run either on the laptop (next to the
RNode and the console) or on the phone (next to the app's RNode). The mesh side
is an injected `MeshLink` (`send(frame)` + a received-frame callback), so the
same gateway core runs over the laptop's RNode, the phone's RNode, or a test
double — the same one-implementation-two-hosts pattern as `esp_flash` and
`provision`.

## Uplink (mesh → server)

For every frame the mesh delivers: `decode_compact` → CoT XML → write to the
server socket. Uplink never *transmits*, so it cannot waste mesh airtime or
create loops. This is the first, safe direction.

## Downlink (server → mesh) — our existing standards

The reverse direction must not let a busy TAK server saturate a LoRa channel,
so the same rules the rest of the project uses apply, unchanged:

1. **Loop prevention.** A CoT event that arrived *from* the mesh is never
   re-injected into it. Tracked by source UID / mesh origin.
2. **Type filter.** Only what the mesh itself carries goes down: keepalives
   (`t-x-c-t` / `rns-bridge-ping`), chat receipts (`b-t-f-d` / `b-t-f-r`) and
   null-island positions are dropped, exactly as `TxPolicy` drops them for what
   RNodes send each other. Reuses `tx_policy`'s constants and
   `cot_codec.summarize`, so there is one definition of "what the mesh carries".
3. **Airtime gate.** `eligibility` caps a transmission in *time*; a frame over
   the link's budget is refused with a reason, not truncated.
4. **Duty budget.** The downlink draws against the same token bucket as
   cross-link forwarding (`gateway`'s duty), so a burst of server CoT throttles
   instead of hogging the channel.

None of these is new — the downlink path reuses `encode_compact`,
`eligibility.lora_gate`, and the `gateway` budget, the same code the app uses
to decide what goes onto the mesh.

## Security

TAK servers support TLS (TAK Server uses mTLS; FreeTAKServer/OpenTAKServer use
TLS or a trusted network). The gateway takes `--tls` (and, later, a client
cert) and never sends the mesh passphrase anywhere — the passphrase stays on
the RNode side, and only CoT leaves over the wire.

## Phasing

1. **Uplink only** — mesh shows up on the server. Ships first; no downlink, so
   no loop or budget risk.
2. **Downlink** — server clients reach the mesh, gated by the four rules above.

## Explicitly out of scope

- Running *inside* OpenTAKServer as a plugin (`opentakserver.plugin`). The
  gateway is a client, not a server extension; OpenTAKServer's Meshtastic
  path uses MQTT, which RTAK's RNS mesh does not. Its `cot()` CoT shape is
  useful only as a conformance reference — see the note in `cot_codec.py`.
