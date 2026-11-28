# Wiring the relay module into microReticulum_Firmware

`make sync-firmware` from the work area copies `src/` to
`<firmware>/meshrelay/` and the adapter to the firmware root. The work area
stays the single source of truth; never edit the copies.

Then three edits to `platformio.ini`, saved as
`patches/0002-meshrelay-build.patch`:

1. `build_src_filter` must pick up the new directory:
       +<meshrelay/*.cpp>
2. an include path so the adapter finds the headers:
       -Imeshrelay
3. the Crypto library is already a dependency, so nothing to add there.

And two call sites in `RNode_Firmware.ino`:

    #include "meshrelay_adapter.h"
    ...
    setup() {  ... after Reticulum is up and device_uid_init() has run:
        meshrelay_setup();
    }
    loop() {   ... once per iteration:
        meshrelay_loop();
    }

## Known limitations of this first adapter

- ~~**No SNR.**~~ **FIXED 2026-11-22, and it needed no firmware change after
  all.** The claim that `set_packet_callback` cannot reach the signal stats was
  wrong: both halves were already there and simply never joined up. The LoRa
  interface stamps `r_stat_snr` on *itself* immediately before handing a frame
  to RNS (`RNode_Firmware.ino`: `lora_interface.r_stat_snr(...)` then
  `handle_incoming`), and `Transport::inbound()` records the receiving
  interface on the packet, so `packet.receiving_interface().r_stat_snr()` is
  this packet's reading rather than whatever arrived last. `NaN` is the
  untouched default, which is what a UDP-delivered frame leaves it as, so the
  NaN test is what stops a non-radio frame borrowing the last radio frame's
  SNR and mis-sorting the relay order.
  Verified on hardware through the provisioning metrics: `Frames With SNR` 2,
  `Frames Without SNR` 0, `Last RX SNR dB x10` 140 (14.0 dB), against 14.0-14.25 dB
  measured independently by `mesh_node.py` on the same frames.
- ~~**Key derived at every boot.**~~ **FIXED 2026-11-28.** The derived key is
  cached in provisioning namespace 112, in a record carrying a tag for the
  passphrase it was built for (`src/key_cache.h`). A changed passphrase, a
  wiped store that has fallen back to the compile-time placeholder, and a
  corrupt record are all misses that derive again, so the stale-key failure
  mode that justified leaving it uncached is absent by construction rather than
  by care. `Key From Cache` in namespace 111 says which path a boot took, and a
  node still logs the derivation time whenever it pays the rounds.
  **NOT MEASURED ON HARDWARE:** how much boot time this actually saves. The
  200k rounds are "seconds on an ESP32-S3" per `src/kdf.h`, which is itself an
  estimate; read the real figure off a node's own log line.
- **The passphrase is a compile-time default.** Override with
  `-DMESHRELAY_PASSPHRASE='"..."'`. It must match every other node, and
  holding it is membership.
