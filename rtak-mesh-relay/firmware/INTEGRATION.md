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
- ~~**Key derived at every boot.**~~ **FIXED 2026-11-28, on the board.** It cost
  **21.97 seconds** every time, measured repeatably as
  `[meshrelay] key derived in 21966 ms`. `kdf.h` estimated "seconds on an
  ESP32-S3"; it is twenty-two of them. A boot now reads
  `[meshrelay] key from cache, fingerprint dcd5` and spends none of it, and
  `Key From Cache` in namespace 111 reads True.

  **The cache failed silently first, and the cause is worth knowing.** The
  record was stored with `drafted=1 committed=1 (76 bytes)` and never came
  back: two consecutive boots both derived, with the field's setter never
  called. `Codec::persist_value()` is why --

      if (f.has_flag(FF_REBOOT_REQUIRED)) return ns.working(f.id);
      return ns.effective(f.id);

  A field declared without `FF_REBOOT_REQUIRED` is persisted from
  `effective()`, which asks the live GETTER, not from the value just
  committed. Declaring the field `FF_SECRET | FF_REBOOT_REQUIRED` -- as the
  passphrase next door already is, for the same reason -- fixed it outright.
  That flag is not really about needing a reboot; it selects where the saved
  value comes from. It is also the correct semantics here: a cache must be
  loaded at boot and never applied live.

  Two traps this left behind, both recorded because they cost an hour:
  `Provisioner::commit()` returns the result of SAVING the namespace and
  ignores whether the field was promoted, so `committed=1` is not evidence the
  record reached the file. And the only external symptom was a slow boot, which
  looks exactly like the feature not existing.

- **The passphrase is a compile-time default.** Override with
  `-DMESHRELAY_PASSPHRASE='"..."'`. It must match every other node, and
  holding it is membership.
