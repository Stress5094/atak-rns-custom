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
