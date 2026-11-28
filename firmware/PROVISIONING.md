# Provisioning a standalone node

Two different mechanisms, because the firmware already had one for each and
neither needed inventing.

## 1. Radio settings -> EEPROM, via rnodeconf

EEPROM remains the source of truth for radio config (`Provisioning.h` says so
explicitly: the `PROV_NS_RADIO` namespace exists but is deliberately disabled).
A standalone node also has to BOOT into TNC mode, or it sits waiting for a host
that will never connect.

    rnodeconf --tnc --freq 915000000 --bw 125000 --sf 8 --cr 5 --txp 17 /dev/ttyACM0

That writes ADDR_CONF_FREQ/BW/SF/CR/TXP and sets ADDR_CONF_OK to 0x73. Verify:

    rnodeconf --info /dev/ttyACM0        # "Device mode" should no longer say
                                         # "Normal (host-controlled)"
    rnodeconf --eeprom-dump /dev/ttyACM0 # conf_ok at 0xA7 should be 0x73

Radio settings take effect on the NEXT REBOOT, not immediately.

Match these to the rest of the mesh. The bench default is 915 MHz / 125 kHz /
SF8 / CR5; TX power is the one value you will genuinely want different between
a hilltop relay and something clipped to a person.

## 2. Network key and node name -> Provisioning subsystem

Registered as namespace 110 ("Mesh Relay") by
`meshrelay_register_provisioning()`:

| Field | Flags | Notes |
|---|---|---|
| Relay Enabled | REBOOT_REQUIRED | off means the node is a plain RNode again |
| Network Passphrase | **SECRET** + REBOOT_REQUIRED | write-only; excluded from GET_STATE |
| Node Name | REBOOT_REQUIRED | what appears in other nodes' beacons |

### Doing it from a script, not a browser

`tools/provision.py` speaks the KISS provisioning protocol directly, so a node
can be re-keyed without a browser and without a rebuild:

    tools/provision.py --port /dev/ttyACM0 mesh \
        --passphrase 'six-dash-joined-everyday-words-here' \
        --node-name RTAK-RELAY-V4

It stages, commits, reboots, waits for the key to be re-derived, then reads the
node's fingerprint back and compares it against the one derived locally from
the same passphrase. Matching fingerprints are the only cheap proof that a node
holds the key you think it does, because a wrong key and a dead radio look
identical -- nothing arrives either way.

`--generate` makes the passphrase with the app's own generator (six everyday
words, ~62 bits), so a key made here is one the phone's dialog would have
produced, and it is dash-joined so it survives `adb shell input text`.

**NEVER BAKE A REAL PASSPHRASE INTO A BUILD.** Measured 2026-11-22: `FF_SECRET`
keeps the *committed* value out of both `GET_STATE` and `GET_SCHEMA`, but
`GET_SCHEMA` still carries every field's **default** -- so a passphrase passed
as `-DMESHRELAY_PASSPHRASE` is readable off the node by anyone with the USB
port. Leave the compile-time default as the obvious placeholder and provision
the real key. A node whose store is wiped then falls back to the placeholder
and visibly drops off the network, instead of silently rejoining it on a key
that can be read out.

And namespace 111 ("Mesh Relay Metrics"), all read-only:
Key Fingerprint, Node Origin, Neighbours, Relays Sent, Duplicates Dropped,
Unauthenticated.

**The fingerprint is how you verify provisioning worked.** The passphrase can
be written but never read back, so there is no way to compare two nodes by
reading their keys -- and a wrong passphrase is indistinguishable from a dead
link, because nothing arrives either way. Two nodes showing the same
fingerprint hold the same key. Different fingerprints say so immediately.

Reachable over four transports, all through `Release/console.html`:
USB serial, BLE, WebSocket over WiFi, and **RNS over LoRa** -- the firmware
logs "Enabled remote provisioning on <Destination:...>" at boot, so a node
several hops away can be re-keyed without being physically reached. That is
the one that makes a deployed fleet manageable.

Values are committed with SetState + Commit and persist as MsgPack files, so
they survive reboots. An unprovisioned node falls back to the compile-time
`MESHRELAY_PASSPHRASE`, which is a placeholder and must not be deployed.

## Order of operations for a fresh node

1. Flash the firmware.
2. `rnodeconf --tnc --freq ... --bw ... --sf ... --cr ... --txp ...`
3. Console -> Transport Config -> Mesh Relay: set the passphrase and node name.
4. Reboot (both mechanisms are reboot-required).
5. Console -> Mesh Relay Metrics: confirm the Key Fingerprint matches the
   other nodes, and that Neighbours becomes non-zero once something else is
   in earshot.

## Still open

- Rotating the key means re-provisioning every node; there is no per-device
  revocation in this design. Holding the passphrase IS membership, the same
  model as WPA2-PSK.
- Remote re-keying over LoRa has an obvious ordering hazard: change the key on
  a remote node and it leaves the mesh you were reaching it through. Re-key
  the furthest node first, or reach it by USB.
