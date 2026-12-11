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
- Put a radio to sleep from the app (Tracker tab). It wakes when its USB cable is unplugged and plugged back in (needs a battery in the radio and a phone or computer on the cable), or on its button. A plain wall charger or power bank wakes it too (the firmware notices the battery voltage rise; proven on one V4 with a full battery). Firmware command 0x71. It also works when the phone's radio is on Bluetooth: the command goes through the bridge's own link.
- "Make it a phone radio" now turns Bluetooth back on. A tracker has it switched off, the setting survives the role change, and the radio could not be paired until it was re-enabled.
- "Make it a tracker" now offers three ticks, all on by default: this phone's radio settings, this phone's network key, and the node name and callsign. It applies the key and names right after the role switch, once the board has restarted. Untick any to leave that part as the board has it. The name and callsign boxes, the random-name button and the brand-new-key option moved from the Tracker tab into that dialog; the tab now only holds the role buttons and the log. The standalone "Rename only" and "Provision" buttons are gone.
- A saved Bluetooth radio that lost its pairing (after a reflash, or a switch between tracker and phone radio) no longer leaves the app looping on Android's own pairing prompt. When a radio is on the cable, the app now offers to re-pair it: it switches to the cable, restarts, and runs the Switch to Bluetooth flow, which reads the pairing code from the radio and enters it.
- Putting a radio into pairing mode now first tells it to forget its stored pairings. A radio that kept an old key after the phone dropped its side did not run the code exchange, so no code was reported and the pairing timed out.
- Radio link has a tickbox, off by default, "Turn the radio's Bluetooth off while it is on the cable". With it on, the app switches the radio's Bluetooth off when it links over the cable, and back on when you select Bluetooth with the radio still plugged in. Selecting Bluetooth is refused if the radio cannot be reached over the cable to switch it back on.

- **One firmware image, two roles.** The Tracker tab has **Make it a tracker**
  and **Make it a phone radio**. A tracker boots standalone (relay, beacons and
  GPS run, Bluetooth is turned off); a phone radio boots host-controlled and
  those stay off. The app sends this phone's radio settings, saves the boot
  config, reads it back to confirm, and only then restarts the board.

### Removed

- **Flashing trackers from the phone.** The Flash tab is now the **Tracker**
  tab and keeps only the tracker's name and mesh key. Writing firmware is done
  from the desktop tool, and the 2 MB firmware image is no longer packed into
  the APK.

### Breaking

- **Radio frame format 2. Phones and trackers on this release cannot talk to
  older ones: update every phone and reflash every tracker together.** An
  older peer is reported ("another node uses radio frame format 1"), not
  mistaken for a wrong passphrase.
  - The transmit counter is two bytes instead of one, so a passphrase allows
    65,536 app starts instead of 256. Costs one byte per frame (about 1% of
    airtime on LoRa and APRS, none on codec2).
  - The hop count is now authenticated. A relay re-encrypts the frame with one
    hop spent, so nobody without the passphrase can make a relayed frame look
    like it came straight from its sender and plant a false neighbour.
  - Trackers now save their transmit counter to flash. Before, every reboot
    started again at 0 and reused the previous boot's encryption nonces. The
    counter is stored with a random node id: on the first boot of this
    firmware, and after a wipe, a tracker takes a new id (it shows up as a new
    node once) instead of reusing a nonce. A tracker that runs out of counter
    values takes a new id rather than stopping.
  - Trackers now keep a replay window per sender, as phones already did, so
    a recording played back after the 5-minute duplicate cache is refused.
    Phones and trackers both save each sender's newest counter, so a restart
    no longer reopens replay of that sender's earlier boots. Still open, and
    documented: right after a restart, one recording from a sender's current
    boot can get through; and a frame recorded in one place and played back
    somewhere else is accepted once there.

### Security

- **Tracker firmware:** a tracker still on the built-in placeholder
  passphrase no longer transmits anything (its key is public, so anyone could
  read what it sent). It keeps receiving, shows "NO KEY - NOT SENDING" on its
  screen, and reports "Placeholder Passphrase" in its metrics until it is
  provisioned.
- **Native rnoded:** the KISS-over-WebSocket console refuses browser pages
  from other sites, which could otherwise reprovision the daemon through the
  operator's browser. Loopback origins are allowed; anything else, including
  `null` (a `console.html` opened from disk), must be listed in the new
  `kiss_ws_allowed_origins` setting. Port settings outside 1-65535 are
  refused instead of wrapping.
- **Tracker flasher:** `flash_web.py` refuses requests whose Host is not
  loopback (DNS rebinding) and compares its token in constant time.
- **Android backup:** the PIN hash, trusted hosts, mesh passphrase, node id
  and transmit counter are no longer included in cloud backup or
  phone-to-phone transfer. A new phone needs its PIN and passphrase set
  again; restoring them had given a second phone the first one's identity.
- **Release workflow:** the signing job no longer runs `curl | sh` for uv.
  uv comes from `astral-sh/setup-uv` at a fixed version, every action in the
  three workflows is pinned to a commit, checkout no longer leaves a token in
  `.git/config`, and only the job that publishes the release can write to
  the repository.

### Added

- **Names you can change.** A phone's name starts as its make and model, and
  can be changed in the setup guide and later with **Rename this phone** on the
  Status tab. Everywhere a name is shown it is followed by the node id
  ("Google Pixel 7 · a1b2c3"), so two phones of one model, or two trackers
  named alike, are still two entries; the id is added when shown and is never
  part of the name. Trackers get a random "word-trkr" name and callsign when
  provisioned, the callsign follows the name, and the Tracker tab has a
  **New random name** button and a **Rename only** button that leaves the key
  alone. The web console has the same suggestion. Beacons carry at most 16
  bytes of name, so the box takes 16 characters and the preview shows what
  teammates will see. A name longer than the tracker firmware holds is refused
  instead of silently cut.

- **A one-line verdict on the Status tab, with a fix card.** The top of the
  screen now says whether the phone is working ("You're connected", "Not
  connected", "Can't read your team") instead of leaving that to the three
  pills below. When something is wrong, a card gives the steps and a button
  for the likely fix: allow USB access, open Radio link, scan the team QR,
  type a passphrase, or open Network settings. The pills, tiles and nodes
  stay where they were. See the Status section of the user guide for what each
  verdict means.

- **APRS as the fast FM modem, with codec2 as the fallback.** FM bursts can
  now go out as APRS (Bell 202 AFSK, AX.25 UI frames to `RTAK`, no digipeater
  path) carrying the same encrypted mesh frames codec2 carries. A full 125 B
  frame is 1.3 s on air against codec2's 2.95 s; a position report is about
  4x faster. Every phone decodes both modems at once, so the new **FM modem**
  setting (Auto / codec2 only / APRS only) is per phone, not per net. In Auto,
  first copies go out on APRS and resends on codec2; a phone that hears APRS
  preambles from its peers whose frames do not decode (two, and at least half
  of the APRS it heard in 10 minutes) switches to codec2, and tries APRS again
  after 10 minutes without a failure or after three clean APRS frames. The
  receiver is RadioFoundry's twist-tolerant decoder (MIT), made streaming.
  The FM capture now runs at 48 kHz (UNPROCESSED source, MIC as fallback) and
  is split in software for the two modems. Adds numpy 1.26.2 to the app.
  **Not yet measured on the air:** codec2 through the 48 kHz capture, APRS
  sent at 8 kHz, and where the fallback trips on real radios.
- **Radio profiles.** The FM settings can save the modem plan (tone placement,
  custom tones/rate, and VOX keying) under a radio name, and the “Radio
  profile” picker loads it again when swapping radios. The USB audio interface
  has no serial number, so this is a named choice rather than an automatic
  detection; the Status tab’s net code remains the check that both ends match.
- **Measure this radio.** The existing tone sweep is now reachable from the
  radio profile section, and its recommended plan can be saved straight into a
  named profile instead of only being copied into the custom editor.
- **Per-radio silent pre-roll, measured.** A radio profile holds a silent
  carrier period after key-up. The tone sweep now starts with a 1 s probe;
  how much of it arrives and when its level settles recommends the value, and
  “Save as radio profile” stores it. Measured 0.5 s on the Baofeng Mini
  (probe lost 0.4 s), where no pre-roll was 0/3 codec2 frames; 0.5 s decoded
  the beacons on the second phone. Default off; use the same value on both
  ends.
- **The pre-roll travels with shared settings.** The FM group of a settings QR
  code or WiFi share now carries the silent pre-roll, so every phone on the net
  uses the same value. A phone on an older build refuses a bundle that
  carries it and asks for an update. Accepting a shared FM change also updates
  the active radio profile, so the next app start no longer puts the
  profile's old tones and pre-roll back.
- **Recommendations say what each is for.** “Measure this radio” labels its
  suggestions **Best balance** (#1, the recommendation: the shortest burst
  whose tones arrive within 3 dB), **Most reliable** (the evenest four-tone
  plan, no slower than the slowest preset) and **Fastest** (the shortest
  burst that fits, labelled if its rate is untested). One setting can carry
  more than one label, and each has a line on what it costs against #1. The
  two-tone 1000 Bd setting, which lost on the air, is no longer offered.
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

- **Console flashed the wrong board.** The tracker and RNode sections chose a
  port or image by its position in a list the server re-read, so plugging in
  a second board could send a flash or an EEPROM wipe to the wrong device.
  They now send the name, and the server refuses anything not currently
  listed.
- **Two jobs on one serial port.** The console now gives each serial port one
  owner across the RNode update/install, tracker flash/provision, node read
  and the TAK gateway, so an RNode update cannot start on the gateway's port.
  Two quick Start clicks no longer launch two gateways, and stopping the
  console stops the gateway.
- **TAK gateway after a server disconnect.** It spun at full CPU, never
  reconnected and dropped every uplink frame while showing as running. It now
  reconnects with backoff, keeps the mesh peer table updating meanwhile, and
  the Mesh tab says the server is disconnected. Its receive buffer is capped.
- **TAK gateway duty budget** now follows the radio's spreading factor,
  bandwidth and coding rate; at SF12 the "5%" budget had been about half the
  channel.
- **Mesh tab showed a dead gateway's picture as live.** The status file is
  timestamped, removed when the gateway stops, and greyed out when stale.
- **Trackers stopped beaconing after 49.7 days of uptime** (the millisecond
  clock wrapped). The clock is now 64-bit.
- **Setup guide.** Choosing a radio is a draft until Finish: tapping USB
  then Bluetooth no longer leaves the phone on USB, tapping Bluetooth no
  longer turns a Meshtastic setup into RNode, and Back or Skip keep what was
  there before. A fresh install that picks USB is no longer told "No radio
  chosen yet". Rotating the phone keeps the guide's progress, and a pairing
  dialog after rotation no longer crashes the app. Leaving the guide after
  cable pairing stops the bridge it started and shows the guide again next
  time. The radio-screen node ID switch shows the saved setting instead of
  turning it back on. The PIN step offers Retry instead of a new-PIN form when
  it could not check for an existing PIN, so no lockout attempts are spent.
  A permission is shown as Blocked only after a real permanent refusal, and
  approximate location shows as "Approximate location only".
- **FM radio profiles:** deleting the profile loaded in the dialog and then
  saving no longer overwrites the active profile with the deleted one.
- **Tracker flash screen:** the 2 MB built-in image is unpacked off the UI
  thread, and rotating mid-flash keeps the progress, log and busy state.
- **Garbled GPS sentences** (bad coordinates, dates or times) are refused
  instead of being converted, which could put a marker on the equator or hit
  undefined behaviour.

- Plugging the radio in during setup no longer launches the main screen over
  the guide. `UsbAttachActivity` now stands aside while the guide is open, and
  the guide's own USB row notices the attach.
- The guide's **Open ATAK** button now finds ATAK. Android 11+ hides packages
  from `getLaunchIntentForPackage` unless they are declared in `<queries>`;
  without that the guide said ATAK-CIV was not installed on a phone that had it.

### Changed

- **FM transmit now uses the media audio route.** Data bursts, the Morse
  station ID and the measurement sweep are played as media with
  transient-exclusive focus; the media volume is raised for the burst and put
  back afterwards. The voice-call route delivered no audio to the USB sound
  card on the OnePlus bench phone, while media did.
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
