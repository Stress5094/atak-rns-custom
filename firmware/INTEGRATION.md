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
- **Key derived at every boot, and it costs 21.97 SECONDS.** Measured on the
  board 2026-11-28, repeatably: `[meshrelay] key derived in 21966 ms`. `kdf.h`
  estimated "seconds on an ESP32-S3"; the real figure is twenty-two of them, so
  this matters far more than the estimate suggested.

  **The cache written for it does NOT work on hardware.** `src/key_cache.h` and
  its 54 host checks are sound (mutation-tested), and the adapter stores a
  record in provisioning namespace 112 that reports success:

      BOOT A: key cache at setup: 0 bytes held
              key derived in 21966 ms, fingerprint dcd5
              key cache store: drafted=1 committed=1 (76 bytes)
      BOOT B: key cache at setup: 0 bytes held      <-- nothing came back
              key derived in 21966 ms, fingerprint dcd5

  Both boots derive, and `Key From Cache` in namespace 111 reads False after a
  reboot confirmed by `GNSS Sentences` dropping 384 -> 14. The field's SETTER IS
  NEVER CALLED at startup: its log line is absent from both boots, so the record
  is not being handed back.

  Ruled out by reading the provisioning library: FF_SECRET excludes a field from
  GET_STATE only, not from storage; `Field::validate` accepts 76 bytes against a
  76-byte `max_len`; `Provisioner::field()` does set a draft and `commit()` does
  call `Storage::save_namespace`; and `Value::operator==` compares Bytes
  properly, so `apply_loaded_to_runtime`'s "runtime already has this" shortcut
  should not fire. Note that `commit()` returns the result of SAVING the
  namespace and ignores whether the field was promoted, so `committed=1` is not
  by itself evidence the record is in the file.

  What is NOT yet established is whether the file is written and not read, or
  never written. The next step is to look at `Codec::pack_namespace_working`
  and `Storage::load_namespace` for the Bytes path, or to drop FF_SECRET
  temporarily so the stored value can be read back over provisioning.
- **The passphrase is a compile-time default.** Override with
  `-DMESHRELAY_PASSPHRASE='"..."'`. It must match every other node, and
  holding it is membership.
