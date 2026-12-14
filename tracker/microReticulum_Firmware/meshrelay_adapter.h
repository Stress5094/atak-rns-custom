// Firmware-side shim between microReticulum and the portable relay module.
//
// Everything with real logic in it lives in meshrelay/ and is tested on the
// host against vectors generated from rtak's own mesh.py / relay.py. This file
// is deliberately thin: it owns the RNS Destination, the key, the node origin
// and the two call sites, and nothing else.
#pragma once

// Call once, BEFORE init_provisioning() -- registration has to happen before
// Provisioner::begin(), which is what loads the persisted values back and
// calls the setters. This is how the network key and node name get onto a
// standalone node: over USB, BLE, WiFi, or remotely over LoRa, through the
// same Console the rest of the firmware's config uses.
void meshrelay_register_provisioning();

// Call once, AFTER Reticulum is up and device_uid_init() has run.
void meshrelay_setup();

// Call from loop(). Drains one scheduled relay or one due beacon per call.
void meshrelay_loop();

// True once a key is derived and the destination is registered.
bool meshrelay_ready();

// A short line for the display's status bar when this node must not be
// trusted to transmit (still on the placeholder passphrase, or transmit
// stopped), or nullptr when all is well.
const char *meshrelay_display_warning();

#include <stddef.h>
#include <stdint.h>

// Raw LoRa frames (no RNS header). The radio's receive path offers every LoRa
// arrival here BEFORE handing it to RNS: true means it was a bare mesh frame
// and has been consumed; false means it is an RNS packet and RNS should have
// it. `snr_db` is the arrival's SNR.
bool meshrelay_on_raw(const uint8_t *data, size_t len, float snr_db);

// How the adapter puts a raw frame on the LoRa radio. Set once by the
// firmware after the LoRa interface exists; until then, and whenever the
// "LoRa Raw TX" setting is off, frames go out inside RNS packets as before.
typedef bool (*meshrelay_raw_sender_t)(const uint8_t *data, size_t len);
void meshrelay_set_raw_sender(meshrelay_raw_sender_t fn);
