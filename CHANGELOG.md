# Changelog

Release notes for the public repository. The tag is the version: a `v1.0.1`
tag builds `versionName = 1.0.1` and `versionCode = 10001`, and the release
workflow publishes the signed APK.

The pattern for every release: add notes under **Unreleased** as work lands,
then rename that heading to `## [X.Y.Z] - YYYY-MM-DD` when the tag is ready.
The release workflow extracts that section and uses it as the GitHub release
body; a tag with no section fails rather than publishing a generated commit
list.

## Unreleased

### Added

- **Search settings.** The magnifier in the top bar opens a search box in the
  shape of Word's Navigation pane: type a word and every matching setting is
  listed with where it lives. Tapping a result opens that setting's dialog, or
  switches to its tab and scrolls to the control. The index knows the words
  people use as well as the labels (password for passphrase, wifi for mesh,
  spreading factor for preset), and the query is highlighted in each result.
- **First-run setup guide.** A new install opens a seven-step guide before the
  main screen: permissions (with a plain reason on each row and a way out of a
  permanent refusal), a radio connection, optional settings from a team server,
  a PIN for accepting settings, the one ATAK server setting, and where the
  LoRa/network settings live afterwards. It can be opened again from
  **Advanced → Setup guide**. An install that already has a radio chosen is
  not interrupted.
- **Guided radio connection.** USB and Bluetooth are now two separate paths
  with numbered steps instead of one column of text. The Bluetooth page names
  the code box Android shows and says to type the six digits from the radio's
  screen there, not the phone's PIN. The cable path still fills the code in.
  Scanned and paired RNodes show **Node ID** so several radios on a table are
  easy to tell apart, and the guide offers to put the node ID on the radio's
  screen.
- **Audio and location from the start.** The guide now asks for microphone
  access for the FM backup link and the audio bench, and for location so the
  Coverage map works without a separate detour.
- **PIN and team settings during setup.** The guide can set the 4–12 digit
  settings PIN, add a settings server by scanned code or address, and shows
  this phone's ID for the server's admin. The last page explains
  **Status → Network settings**, **Share settings**, and **Scan QR**, with
  buttons that open Network settings or the scanner.
- **Bluetooth pairing from the guide.** The guide starts the bridge only for
  the pairing commands, then hands off through a clean restart with the new
  link. If more than one RNode is advertising it asks which one is on the
  cable instead of guessing by signal strength (two side-by-side radios made
  the strongest one the wrong one on 2026-12-03).
- **Web console: generate a mesh passphrase.** The push form's Network
  passphrase row can generate six everyday words with the same generator the
  phone's dialog uses, show the estimated strength, and leave them as a
  suggestion until the admin presses Push. Generating sends nothing.
- **Web console: RNode firmware updates and fresh installs.** The console's
  RNode firmware tab downloads the latest firmware from
  markqvist/RNode_Firmware. A provisioned board is updated with
  `rnodeconf --update --force-update`; a blank board can be installed from
  scratch by choosing its model and frequency band, which runs
  `rnodeconf --autoinstall` with the board's band-specific firmware. An
  optional wipe reinstalls an already-provisioned board. The page reports
  when `rnodeconf` is not installed.

### Fixed

- Plugging the radio in during setup no longer launches the main screen over
  the guide. `UsbAttachActivity` now stands aside while the guide is open, and
  the guide's own USB row notices the attach.
- The guide's **Open ATAK** button now finds ATAK. Android 11+ hides packages
  from `getLaunchIntentForPackage` unless they are declared in `<queries>`;
  without that the guide said ATAK-CIV was not installed on a phone that had it.

### Changed

- The console's **Add this server on a phone** field now starts with this
  machine's address on its default network, so a stale or mistyped IP is no
  longer the first thing to fix. The field is still editable for another
  interface or a name.
- The user guide's test-status section now records the 2026-12-04 LoRa and FM
  bench results: fragment repair, duplicate suppression, retry under bursty
  loss, the relay ceiling, Phase C FM sharing, clear FM, the Morse station ID,
  and the model-only weak-link ranking.

## [1.0.1] - 2026-12-03

This is the release that brings the standalone tracker into the project and
puts everything on one local console.

### Added

- **Standalone tracker firmware.** A bare LoRa board can join the phone app's
  mesh with no phone attached: GPS fix to ATAK position report, beaconing,
  relaying other nodes' frames, transmit policy, neighbour/seen caches, a
  derived-key cache so a boot does not pay the KDF twice, and GNSS duty
  cycling. The relay logic lives in `tracker/rtak-mesh-relay/` and builds into
  the `microReticulum_Firmware` fork under `tracker/`.
- **Tracker flashing and provisioning.** The app's Advanced → Flash tab writes
  the bundled firmware image over USB, refuses a recognised board the image is
  not for, and provisions a tracker's mesh key and node name. The same tools
  run from a browser (`tools/flash_web.py`) or a Windows launcher, with no
  Python install needed.
- **One web console** on `http://127.0.0.1:47813/` (keyed link): tracker
  boards, the phones admin page, the TAK uplink, and a live mesh view on one
  page. It replaces the separate phone-admin page on 47812; the phone server
  itself stays on 47812.
- **TAK gateway.** A direct-TCP CoT client over the RNode/RNS mesh, so the mesh
  appears on an OpenTAK/FreeTAKServer/TAK Server and server clients can reach
  the mesh. Uplink and downlink carry the same frame types the mesh itself
  relays; the downlink type filter is documented in
  `docs/OPENTAK-INTEGRATION.md`. The gateway beacons like a phone, with a
  hashed slot grid redrawn every cycle.
- **Mesh view.** The console's Mesh tab shows the gateway's live peer table as
  a table and a diagram: line colour is the radio (LoRa/FM/Meshtastic/WiFi),
  solid is direct and dashed is via a relay, dot colour is link grade, and
  faint lines are probable pairs. It reads `mesh_status.json`, written by the
  gateway every 2 seconds.
- **`RTAKConsole.exe`** — a single-file Windows build of the console, built by
  the `console-exe` CI workflow and covered by a bundle selftest.

### Changed

- The console moved from 8080 to **47813**, in RTAK's own block next to the
  phone server (47812) and its discovery beacon (47811), clear of every TAK
  port.
- The native daemon's KISS-over-WebSocket moved from a hard-coded 8080 to
  **47814**, configurable as `kiss_ws_port` in `rnoded.conf`. The ESP32 board
  firmware still uses 80/81.
- The tracker source is part of this repository under `tracker/`; upstream
  licensing and the GPL written offer are carried in `THIRD-PARTY-NOTICES.md`.

### Fixed

- The Windows console had no admin channel: CPython on Windows does not expose
  `AF_UNIX`. It now uses a loopback TCP port with a random per-run token in
  `control.json`; the Unix socket path is unchanged. The Windows bundle
  selftest builds, starts and queries the console.
- The bundled `THIRD-PARTY-NOTICES.md` is refreshed now that the tracker source
  ships in this repository.
- Publication scrub: the real node id and bench-subnet values are gone from
  tests, the privacy checker and its allow list are restored, and the
  unpushed history was rewritten to remove local build paths. See
  `tools/privacy_check.sh`.
- State files now use a unique temporary name per write, so two threads saving
  the same phone cannot rename each other's file away. The old fixed `.tmp`
  name produced a CI-only `FileNotFoundError` while the settings page test
  was saving a phone's PIN.

### Verification

- 2,517 desktop tests pass on the Python 3.9 the phone runs.
- Every push builds the debug APK; the latest `tests` run built
  `app-debug-apk` successfully.
- The `console-exe` workflow builds `RTAKConsole.exe` on Windows and runs its
  bundle selftest.

### Notes

- The debug APK is a bench build and is not for distribution; it registers the
  `FM_TEST` receiver. Release APKs are signed only by the release workflow.
- The TAK gateway needs an interpreter with `rns` and `cryptography`; the
  Windows console bundles the scripts but not that interpreter. Set
  `RTAK_GATEWAY_PYTHON` if `python`/`python3` is not the right one.
- The native daemon's full binary was not rebuilt here (PlatformIO/Portduino
  is not installed on this machine); `native/config.cpp` was compiled and its
  default/override checked.
