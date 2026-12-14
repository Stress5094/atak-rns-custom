#include "meshrelay_adapter.h"

#ifdef HAS_RNS

#include <microReticulum.h>
#include <stdarg.h>
#include "mesh_relay.h"
#include "nmea.h"
#include "cot_position.h"
#include "tx_policy.h"
#include "gnss_duty.h"
#include "gnss_sleep.h"
#include "key_cache.h"
#include "clock64.h"
#include "SHA256.h"
#include "node_identity.h"
#include "replay_window.h"
#include <string.h>

// The bridge's shared broadcast namespace. PLAIN is unauthenticated and
// unencrypted BY DESIGN -- all of this layer's confidentiality and frame
// identity come from the mesh envelope on top of it, which is why a PLAIN
// destination can hold no identity (RNS raises if you give it one).
static const char *MESHRELAY_APP_NAME = "atakrns";
static const char *MESHRELAY_ASPECTS = "cot.broadcast";

// Holding this passphrase IS membership of the mesh, the same model as
// WPA2-PSK. There is no per-device revocation: losing a tracker means
// rotating it everywhere.
#ifndef MESHRELAY_PASSPHRASE
#define MESHRELAY_PASSPHRASE "change-me-before-you-deploy-anything"
#endif
#ifndef MESHRELAY_NODE_NAME
#define MESHRELAY_NODE_NAME "RTAK-RELAY"
#endif

extern uint8_t device_uid[];
// DeviceUID.h's DEVICE_UID_LEN; restated because that header defines the
// array and cannot be included twice.
static const size_t DEVICE_UID_LEN_MESHRELAY = 6;
extern uint32_t lora_bitrate;

// The boot-time role. MODE_TNC (0x12, Config.h) is what `rnodeconf --tnc`
// writes to EEPROM: the board boots standalone, which is what a tracker or a
// phoneless relay is. Anything else is MODE_HOST: a phone or a laptop drives
// the radio, and the relay and GNSS must stay out of its way -- both would
// otherwise transmit on a radio the host believes it owns. One image, two
// roles; the role is the EEPROM mode, not a build.
extern uint8_t op_mode;
static const uint8_t kRoleTnc = 0x12;   // = MODE_TNC; checked below

// ---------------------------------------------------------------------------
// Provisioning: how a key and a name reach a node with no phone attached.
//
// Namespace ids 100-199 are the app range; 100-108 are already taken by the
// firmware (see Provisioning.h). NEVER change these once deployed -- only add.
// ---------------------------------------------------------------------------
#define PROV_NS_MESHRELAY        110
#define PROV_MESHRELAY_ENABLED     1
#define PROV_MESHRELAY_PASSPHRASE  2
#define PROV_MESHRELAY_NODE_NAME   3
// 4-10 are taken (callsign .. GNSS sleep mode, numbered inline below).
#define PROV_MESHRELAY_LORA_RAW_TX 11
#define PROV_NS_MESHRELAY_METRICS 111
#define PROV_MR_METRIC_FP          1
#define PROV_MR_METRIC_ORIGIN      2
#define PROV_MR_METRIC_NEIGHBOURS  3
#define PROV_MR_METRIC_RELAYED     4
#define PROV_MR_METRIC_DUPES       5
#define PROV_MR_METRIC_UNAUTH      6
// 1-41 are taken in namespace 111; only ever add.
#define PROV_MR_METRIC_CACHED     42
#define PROV_MR_METRIC_REPLAYED   43
#define PROV_MR_METRIC_LEGACY     44
#define PROV_MR_METRIC_TX_STOPPED 45
#define PROV_MR_METRIC_EPOCH      46
#define PROV_MR_METRIC_PLACEHOLDER 47
#define PROV_MR_METRIC_RX_RAW     48
#define PROV_MR_METRIC_RX_RNS     49
#define PROV_NS_MESHRELAY_CACHE  112
#define PROV_MR_CACHE_RECORD       1
#define PROV_MR_IDENTITY_RECORD    2
#define PROV_MR_PEER_FLOORS        3

// The compile-time placeholder. It is in the public source, so its key is
// public: a node still on it is refused transmit (review finding 5) and says
// so on its screen and in its metrics, rather than broadcasting positions any
// listener can decrypt.
static const char MESHRELAY_PLACEHOLDER[] = "change-me-before-you-deploy-anything";
static bool g_placeholder_key = false;

// Provisioned values, with the compile-time defaults as the fallback for a
// node nobody has provisioned yet.
static char g_passphrase[64] = MESHRELAY_PASSPHRASE;
static char g_node_name[32] = MESHRELAY_NODE_NAME;
static bool g_enabled = true;
static char g_fingerprint[5] = "----";
// Tracker identity. The uid MUST be stable across reboots -- the receiver
// keys a marker on it, so a new uid every boot churns every operator's map.
// Derived from the mesh origin, which is stored with the transmit counter
// (src/node_identity.h) and so survives every reboot; only a wipe changes it.
static char g_callsign[24] = "RTAK-TRACKER";
static char g_uid[32] = "";
static int32_t g_cot_type = 1;        // TYPE_TABLE index: a-f-G-U-C (person)
static int32_t g_report_s = 30;       // seconds between position reports
static bool g_gnss_enabled = true;
static char g_origin_hex[7] = "------";

// The derived group key, cached so a boot does not pay 200k PBKDF2 rounds.
// The provisioning subsystem loads this before meshrelay_setup() runs, and it
// is believed only when its tag matches the passphrase in force, so there is
// nothing to invalidate when the passphrase changes (src/key_cache.h).
static uint8_t g_key_cache[meshrelay::KEY_CACHE_BYTES];
static size_t g_key_cache_len = 0;
static bool g_key_from_cache = false;

// This node's origin and transmit counter, one record (src/node_identity.h).
// Loaded by the provisioning subsystem before meshrelay_setup(); rewritten
// once per boot and once per 65536 frames.
static uint8_t g_identity[meshrelay::IDENTITY_BYTES];
static size_t g_identity_len = 0;
static uint8_t g_origin[meshrelay::ORIGIN_LEN];

// Each peer's newest epoch, so a reboot does not reopen replay of their
// earlier boots (src/replay_window.h). Written at most every
// FLOORS_SAVE_INTERVAL_MS, and only when a peer's epoch actually advanced.
static uint8_t g_floors_rec[meshrelay::PEER_FLOORS_RECORD_MAX];
static size_t g_floors_len = 0;
static meshrelay::PeerFloors g_floors;
static unsigned long g_floors_saved_ms = 0;
static const unsigned long FLOORS_SAVE_INTERVAL_MS = 30000;

// Evidence that the SNR plumbing is live. Without an observable counter the
// change is unverifiable from outside, and a silently broken wire looks
// exactly like a working one -- which is how this project lost an evening to
// a heard-digest that was wired but never called.
static float g_last_snr_db = 0.0f;
static uint32_t g_frames_with_snr = 0;
static uint32_t g_frames_without_snr = 0;
static meshrelay::MeshRelay g_relay;
static RNS::Destination g_dest({RNS::Type::NONE});
static bool g_ready = false;

// Raw LoRa frames (2026-12-14): send mesh frames with no RNS HEADER_1, as the
// app does with .atakrns_lora_raw_tx. Receiving both formats is
// unconditional (meshrelay_on_raw, called from the radio's receive path before
// RNS sees the bytes); this switch only decides what this node SENDS. Off by
// default: step 1 of the rollout is every node hearing both formats while
// still sending RNS; step 2 turns this on everywhere, by provisioning (LIVE).
//
// A raw frame goes to the LoRa radio only. An RNS packet would also reach any
// other registered interface (UDP on a WiFi-enabled build); raw does not.
static bool g_lora_raw_tx = false;
static meshrelay_raw_sender_t g_raw_sender = nullptr;
static uint32_t g_rx_raw = 0;
static uint32_t g_rx_rns = 0;

// What one frame of `n` bytes costs on this radio. Injected rather than
// assumed: the token bucket is stated in seconds of airtime, and seconds only
// look portable between links. The +19 is the RNS header, matching rtak's
// tools/bench_rnode.py airtime() -- charged only while frames carry it, the
// same switch as the app's _apply_lora_header_bytes().
static double meshrelay_airtime(size_t n) {
    const double bitrate = lora_bitrate > 0 ? (double)lora_bitrate : 3125.0;
    const double header = g_lora_raw_tx ? 0.0 : 19.0;
    return ((double)n + header) * 8.0 / bitrate;
}

// Every frame this node originates or relays goes out through here.
static void meshrelay_transmit(const uint8_t *buf, size_t len) {
    if (g_lora_raw_tx && g_raw_sender) {
        if (!g_raw_sender(buf, len)) INFO("[meshrelay] raw send refused by the radio queue");
        return;
    }
    RNS::Packet(g_dest, RNS::Bytes(buf, len)).send();
}

void meshrelay_set_raw_sender(meshrelay_raw_sender_t fn) { g_raw_sender = fn; }

// Enough jitter to separate two nodes reporting identical SNR, which is
// common: RNodes report SNR in quarter-dB steps, so ties are frequent.
static double meshrelay_jitter() {
    // esp_random() is ESP32-only and this file also builds for [env:native],
    // where Arduino's random() is what portduino provides.
#if defined(ESP32) || defined(ARDUINO_ARCH_ESP32)
    const uint32_t r = esp_random() & 0xFFFF;
#else
    const uint32_t r = (uint32_t)(random(0, 65536));
#endif
    return ((double)r / 65535.0) * meshrelay::TIE_JITTER_S;
}

static double meshrelay_now() {
    // Extended past millis()'s 49.7-day wrap (src/clock64.h). Seconds as a
    // double stay exact to the millisecond for far longer than any battery.
    static meshrelay::WrapClock clock;
    return (double)clock.extend((uint32_t)millis()) / 1000.0;
}

static void meshrelay_on_frame(const uint8_t *data, size_t len,
                               bool has_snr, float snr_db);

static void meshrelay_on_packet(const RNS::Bytes &data,
                                const RNS::Packet &packet) {
    if (!g_ready) return;
    g_rx_rns++;
    // SNR, for the relay ordering. The weakest-signal-first rule exists so the
    // node furthest from the sender speaks first and the closer ones hear it
    // and cancel; without a reading the delay falls back to the middle of the
    // window and the cell converges more slowly and more noisily.
    //
    // The two halves were always present and simply never joined up: the LoRa
    // interface stamps r_stat_snr on ITSELF immediately before handing a frame
    // to RNS (RNode_Firmware.ino, lora_interface.r_stat_snr(...) then
    // handle_incoming), and Transport::inbound() records which interface each
    // packet arrived on. So the reading belongs to this packet, not to
    // whatever arrived last.
    //
    // NaN is the field's untouched default, which is what a frame delivered
    // over UDP leaves it as. Testing for it is what stops a non-radio frame
    // borrowing the last radio frame's signal strength -- the mistake that
    // mis-sorts relay order by filing one node's SNR under another.
    bool has_snr = false;
    float snr_db = 0.0f;
    const RNS::Interface &iface = packet.receiving_interface();
    if (iface) {
        const float s = iface.r_stat_snr();
        if (s == s) { has_snr = true; snr_db = s; }   // s != s only for NaN
    }
    meshrelay_on_frame(data.data(), data.size(), has_snr, snr_db);
}

bool meshrelay_on_raw(const uint8_t *data, size_t len, float snr_db) {
    if (!meshrelay::is_raw_frame(data, len)) return false;
    // Consumed even when the relay is not running (host mode, no key yet):
    // RNS would only have dropped it as a malformed packet.
    if (!g_ready) return true;
    g_rx_raw++;
    meshrelay_on_frame(data, len, true, snr_db);
    return true;
}

static void meshrelay_on_frame(const uint8_t *data, size_t len,
                               bool has_snr, float snr_db) {
    meshrelay::Inbound in;
    if (has_snr) { g_last_snr_db = snr_db; g_frames_with_snr++; }
    else { g_frames_without_snr++; }
    const bool delivered = g_relay.on_frame(data, len,
                                            has_snr, snr_db,
                                            meshrelay_now(), &in);
    if (!delivered) return;
    // PHASE 1 ENDS HERE. The inner frame is authenticated, new, and this node
    // has decided whether to relay it. Nothing consumes the payload yet --
    // Phase 2 is where a position decoder would take `in.frame`.
    (void)in;
}


// ---------------------------------------------------------------------------
// GNSS probe (build with -DMESHRELAY_GNSS_PROBE)
//
// The Heltec V4 has a dedicated SH1.25-8Pin GNSS connector. Per Heltec's own
// pin map: VGNSS_Ctrl GPIO34, GNSS_TX GPIO39, GNSS_RX GPIO38, Wake 40,
// PPS 41, RST 42. The firmware's built-in PIN_GPS_TX 12 / PIN_GPS_RX 34 are
// legacy defaults for all ESP32 builds and are WRONG here -- GPIO12 is
// LoRa_RST and GPIO34 is the GNSS power control, not a UART line.
//
// Two things the pin map cannot tell us, so the probe settles them itself by
// cycling through the combinations and reporting byte counts:
//   * whether VGNSS_Ctrl is active HIGH or LOW
//   * whether the connector's TX/RX names are from the board's point of view
//     or the module's (i.e. is our RX 38 or 39)
// A GNSS module emits NMEA unprompted at power-on, so only RX has to be right.
// ---------------------------------------------------------------------------
#ifdef MESHRELAY_GNSS_PROBE

extern void kiss_indicate_log(const char *line, size_t len);

#define PIN_VGNSS_CTRL 34
#define PIN_GNSS_A     38      // "GNSS_RX" on the pin map
#define PIN_GNSS_B     39      // "GNSS_TX" on the pin map
#define PIN_VEXT_CTRL  36

static HardwareSerial g_gnss(1);
static int g_combo = -1;
static unsigned long g_combo_started = 0;
static uint32_t g_bytes = 0;
static uint32_t g_printable = 0;
static char g_line[160];
static size_t g_line_n = 0;
static bool g_saw_nmea = false;

static const unsigned long COMBO_MS = 10000;

static void gnss_log(const char *fmt, ...) {
    char buf[200];
    va_list ap; va_start(ap, fmt);
    int n = vsnprintf(buf, sizeof(buf), fmt, ap);
    va_end(ap);
    if (n > 0) kiss_indicate_log(buf, (size_t)(n < (int)sizeof(buf) ? n : (int)sizeof(buf) - 1));
}

static void gnss_select(int combo) {
    const bool ctrl_high = (combo & 1) == 0;
    const int rx = (combo & 2) ? PIN_GNSS_B : PIN_GNSS_A;
    const int tx = (combo & 2) ? PIN_GNSS_A : PIN_GNSS_B;

    g_gnss.end();
    pinMode(PIN_VGNSS_CTRL, OUTPUT);
    digitalWrite(PIN_VGNSS_CTRL, ctrl_high ? HIGH : LOW);
    // Vext gates external power on Heltec boards and is active LOW. Held
    // enabled throughout: if the connector's 3V3 comes via Vext, leaving it
    // off would make every combination look equally dead.
    pinMode(PIN_VEXT_CTRL, OUTPUT);
    digitalWrite(PIN_VEXT_CTRL, LOW);
    delay(50);
    g_gnss.begin(9600, SERIAL_8N1, rx, tx);

    g_bytes = 0; g_printable = 0; g_line_n = 0;
    g_combo_started = millis();
    gnss_log("[gnss] try %d: VGNSS_Ctrl(34)=%s rx=%d tx=%d @9600",
             combo, ctrl_high ? "HIGH" : "LOW", rx, tx);
}

static void gnss_probe_loop() {
    if (g_combo < 0) { g_combo = 0; gnss_select(0); return; }

    while (g_gnss.available()) {
        int ci = g_gnss.read();
        if (ci < 0) break;
        char c = (char)ci;
        g_bytes++;
        if (c >= 32 && c < 127) g_printable++;
        if (c == '\n' || c == '\r') {
            if (g_line_n) {
                g_line[g_line_n] = 0;
                if (g_line[0] == '$') {       // an NMEA sentence
                    g_saw_nmea = true;
                    gnss_log("[gnss] NMEA %s", g_line);
                }
                g_line_n = 0;
            }
        } else if (g_line_n < sizeof(g_line) - 1) {
            g_line[g_line_n++] = c;
        }
    }

    if (millis() - g_combo_started < COMBO_MS) return;

    gnss_log("[gnss] try %d result: %lu bytes (%lu printable)%s",
             g_combo, (unsigned long)g_bytes, (unsigned long)g_printable,
             g_saw_nmea ? " -- NMEA SEEN, stopping here" : "");
    if (g_saw_nmea) { g_combo_started = millis(); return; }  // stay on it
    g_combo = (g_combo + 1) & 3;
    gnss_select(g_combo);
}

#endif  // MESHRELAY_GNSS_PROBE


// ---------------------------------------------------------------------------
// GNSS -> position reports.
//
// Pins settled empirically on 2026-11-22 (see the probe below / memory):
//   VGNSS_Ctrl GPIO34 is ACTIVE LOW, ESP32 RX = GPIO39, TX = GPIO38, 9600 8N1.
// The connector's "GNSS_TX" is the MODULE's TX, i.e. our RX -- not what the
// pin map's "GPS_RX" label suggests.
// ---------------------------------------------------------------------------
#define PIN_VGNSS_CTRL 34
#define PIN_GNSS_RX    39
#define PIN_GNSS_TX    38
#define PIN_VEXT_CTRL  36
// The module's own standby control, brought out on the GNSS connector.
// Holding it LOW sleeps the module; HIGH keeps it awake. Driving this INSTEAD
// of cutting VGNSS_Ctrl is the whole point of GnssSleeper: the rail stays up,
// so the module keeps its clock and its orbit data and the next wake is a hot
// start. See firmware/GNSS_DUTY_CYCLE.md.
#define PIN_GNSS_STANDBY 40

// What a fix must have before a displacement counts as travel. Mirrors the
// reasoning one layer down in nmea.h, where MIN_SATS_FOR_HAE refuses an
// altitude the receiver has not earned: a wrong value the far end trusts is
// worse than an absent one it can see is absent.
static const uint8_t MOVE_MIN_SATS = 7;
static const double MOVE_MIN_HELD_S = 20.0;

// Ground speed above which the tracker is moving.
//
// Measured on this module, stationary: the speed floor on a MATURE fix is
// 0 mm/s -- in 46 of 46 samples across 11 duty-cycle wakes. Walking is
// ~1400 mm/s. So 500 has unbounded margin over the floor and 2.8x under a
// walking pace.
//
// The maturity gate is doing real work here and must not be dropped: on
// FRESHLY WOKEN fixes the same tracker read up to 1013 mm/s in one run and
// 550 in the next, because a just-acquired fix has an unsettled velocity
// solution as well as an unsettled position. Speed read at the first fix
// would be worse than the distance test it replaces.
// Raised from 0.5 to 1.0 on 2026-12-10: a parked tracker indoors, at 8-11
// satellites and HDOP 1.1-1.5, read 0.52, 0.69 and 0.90 m/s on single fixes
// and reached the two-vote quorum at 0.52. Walking is ~1.4 m/s, so 1.0 still
// catches it with margin.
static const float MOVE_SPEED_MPS = 1.0f;

// The sleep-inhibit signal, kept separate from TxPolicy::moving() on purpose.
//
// THIS IS THE FIX. A GNSS sleep decision must not be driven by differencing
// two positions: the scatter between independently acquired fixes reached the
// 25 m threshold on a parked tracker and pinned the receiver on, which is the
// battery this feature exists to save. Ground speed comes from Doppler and
// carries no position scatter, so a stationary tracker reads 0 however much
// its reported position wanders.
//
// Sticky: only ever changed by a mature fix that actually carried a speed, so
// a missing reading leaves the last verdict standing instead of inventing
// "stationary". g_module_has_speed stays false on a receiver that never
// populates the field, and the old distance behaviour is kept for it rather
// than trusting a signal that is not there.
static bool g_speed_moving = false;
static bool g_module_has_speed = false;

// Consecutive over-threshold fixes required before the tracker is called
// moving, and it must be more than one.
//
// WHY. The mature-fix speed floor is NOT reliably zero. It measured 0 mm/s
// across 46 samples and 11 wakes in one run, then 345 mm/s on the next boot --
// against a 500 mm/s threshold, a margin of 1.45x, which is not a margin.
// Raising the threshold instead would walk back toward a dead zone, since a
// slow walk is only ~1400 mm/s.
//
// Two fixes costs ~1 s of onset latency at 1 Hz -- against the ~18 s the
// distance test used to cost -- and it is the difference that matters:
// receiver noise is independent between fixes, so an isolated spike almost
// never repeats, while real motion persists by definition.
static const uint8_t SPEED_VOTES_NEEDED = 2;
static uint8_t g_speed_votes = 0;
static uint32_t g_speed_vote_epoch = 0;
static uint8_t g_max_speed_votes = 0;   // how close noise ever came

// The GNSS receiver hangs off UART1. Portduino's HardwareSerial is abstract and
// takes no port number, so [env:native] gets a stub that is permanently silent
// and every call site below compiles unchanged. A desktop node has no receiver
// wired to it, so nothing is lost -- while the GNSS state machines themselves
// (NmeaParser, GnssDuty, TxPolicy) are pure and keep building here, which is
// where they are easiest to debug.
//
// Keeping this environment compiling is not cosmetic: making `pio run -e native`
// build is the entire purpose of patches/0001, and that patch cannot be
// exercised if the build dies in this file first.
//
// A Linux build that DOES have a receiver (a Pi with one on /dev/ttyS0) wants a
// real shim over a POSIX serial port here, not a fleshed-out stub -- the point
// of this one is that it is obviously inert.
#if defined(ESP32) || defined(ARDUINO_ARCH_ESP32)
static HardwareSerial g_gnss_uart(1);
#else
class MeshrelayNoUart {
  public:
    void begin(unsigned long, unsigned long = 0, int = -1, int = -1) {}
    void end() {}
    int available() { return 0; }
    int read() { return -1; }
    void flush() {}
    int printf(const char *, ...) { return 0; }
};
static MeshrelayNoUart g_gnss_uart;
#endif
static meshrelay::NmeaParser g_nmea;
static meshrelay::TxPolicy g_tx;
static meshrelay::GnssDuty g_duty;
// Provisioned, and OFF by default: duty-cycling trades movement
// responsiveness for battery and only the operator knows which they want.
static bool g_duty_enabled = false;
static int32_t g_duty_off_s = (int32_t)meshrelay::GNSS_OFF_S;
static meshrelay::GnssSleeper g_sleeper;
// HOW a sleep is taken. Default 0 = power cut, which is the behaviour already
// validated on this hardware. The better mechanisms stay opt-in until the
// numbers in GNSS_DUTY_CYCLE.md are filled in from a real run.
static int32_t g_sleep_mode = (int32_t)meshrelay::GNSS_SLEEP_POWER_CUT;
static uint32_t g_gnss_txt_lines = 0;
// Did the module ACTUALLY stop talking while it was supposed to be asleep?
//
// This guards against the measurement trap in the whole exercise: a standby
// pin that is not wired to anything leaves the module running, and the next
// wake then produces a ~1 s time-to-first-fix that is indistinguishable from
// a perfect hot start. The difference is what the UART heard meanwhile. A
// receiver that really slept leaves an empty buffer; one that never stopped
// leaves it full. (Power-cut sleeps stop the UART, so they read 0 here by
// construction and the figure means nothing for them.)
static uint32_t g_wake_bytes_waiting = 0;
static uint32_t g_sleeps_not_silent = 0;
// Ground speed, for choosing the movement test's threshold from evidence.
// On a tracker known to be parked, g_max_speed_mps IS the receiver's speed
// noise floor -- the number any "is it moving" threshold has to clear.
static float g_last_speed_mps = 0.0f;
static float g_max_speed_mps = 0.0f;
// The same figure restricted to MATURE fixes, and it is the one that decides
// whether speed can drive the movement test at all. A fix that arrived a
// moment ago has an unsettled velocity solution as well as an unsettled
// position: measured 2026-11-23, a parked tracker reported up to 1.013 m/s on
// freshly woken fixes, against ~1.4 m/s for a walking pace. That is not
// enough margin to put a threshold in. The question is what the floor looks
// like once the receiver has been tracking for a while, which is exactly the
// gate the movement test already applies.
static float g_max_speed_mature_mps = 0.0f;
static uint32_t g_fixes_with_speed = 0;
static uint32_t g_fixes_without_speed = 0;
static uint32_t g_positions_sent = 0;
static uint32_t g_last_fix_epoch = 0;

// Cut or restore power to the receiver, and -- the important half -- throw
// away the parsed fix either way.
//
// A fix from before a sleep is a position this tracker may have left minutes
// ago. Reporting it as current is the one failure a duty-cycled tracker must
// not have: it is worse than reporting nothing, because the map looks right.
// The UART is stopped too, so the receiver's dying output and the floating
// line afterwards cannot be parsed into anything.
static void gnss_rail(bool on) {
    digitalWrite(PIN_VGNSS_CTRL, on ? LOW : HIGH);   // VGNSS_Ctrl is active LOW
    if (on) {
        delay(50);
        g_gnss_uart.begin(9600, SERIAL_8N1, PIN_GNSS_RX, PIN_GNSS_TX);
    } else {
        g_gnss_uart.end();
    }
    g_nmea.invalidate_fix();
}

// Send a $P... command with the checksum the receiver expects: XOR of every
// character between '$' and '*'. (The CASIC BINARY protocol uses a 32-bit sum
// instead -- a different algorithm for a different framing, and mixing them up
// gets the command silently ignored.)
static void gnss_send_nmea(const char *body) {
    uint8_t cs = 0;
    for (const char *p = body; *p; p++) cs ^= (uint8_t)*p;
    g_gnss_uart.printf("$%s*%02X\r\n", body, cs);
    g_gnss_uart.flush();
}

// Put the receiver to sleep by the chosen mechanism.
//
// Only POWER_CUT touches the rail. The other two leave it up on purpose: the
// module's clock and orbit data live in RAM backed by that rail, and losing
// them is what made every wake a cold start (~65 s measured) instead of a hot
// one (~2 s expected).
static void gnss_sleep_by(meshrelay::GnssSleepMode m, double off_s) {
    switch (m) {
        case meshrelay::GNSS_SLEEP_STANDBY_PIN:
            digitalWrite(PIN_GNSS_STANDBY, LOW);
            break;
        case meshrelay::GNSS_SLEEP_COMMAND: {
            // $PCAS12,<sec>: sleep and wake yourself. Clamped to the field's
            // documented maximum; 0 would mean "no sleep at all", which would
            // look like a working mechanism while saving nothing.
            int32_t secs = (int32_t)(off_s + 0.5);
            if (secs < 1) secs = 1;
            if (secs > 65535) secs = 65535;
            char cmd[24];
            snprintf(cmd, sizeof(cmd), "PCAS12,%d", (int)secs);
            gnss_send_nmea(cmd);
            break;
        }
        case meshrelay::GNSS_SLEEP_POWER_CUT:
        case meshrelay::GNSS_SLEEP_ALTERNATE:
        default:
            gnss_rail(false);
            return;     // gnss_rail already invalidated the fix
    }
    // The rail stayed up, so the fix has to be dropped here instead. A
    // position from before the sleep is somewhere the tracker may have left
    // minutes ago: reporting it as current is the one failure a duty-cycled
    // tracker must not have, because the map looks right.
    g_nmea.invalidate_fix();
}

// Bring it back by the mechanism that put it to sleep.
static void gnss_wake_by(meshrelay::GnssSleepMode m) {
    switch (m) {
        case meshrelay::GNSS_SLEEP_STANDBY_PIN:
            digitalWrite(PIN_GNSS_STANDBY, HIGH);
            break;
        case meshrelay::GNSS_SLEEP_COMMAND:
            // It wakes itself after its timer. Nudge the UART anyway: a byte
            // costs nothing and some firmware wakes on serial activity.
            gnss_send_nmea("PCAS06,0");
            break;
        case meshrelay::GNSS_SLEEP_POWER_CUT:
        case meshrelay::GNSS_SLEEP_ALTERNATE:
        default:
            gnss_rail(true);
            break;
    }
}

// Apply the duty-cycle settings, and with them the movement threshold they
// imply. These belong together: duty cycling is exactly the condition under
// which consecutive fixes stop being consecutive observations of one solution,
// so a node that duty-cycles with the tracked-receiver threshold reports
// itself moving on scatter and then refuses to sleep. Keeping the two in one
// function is what stops them drifting apart.
static void duty_apply() {
    g_duty.configure(g_duty_enabled, (double)g_duty_off_s,
                     meshrelay::GNSS_ACQUIRE_TIMEOUT_S,
                     meshrelay::GNSS_HOLD_S);
    // 25 m whether or not we duty-cycle. The wider threshold a duty-cycled
    // node briefly used is retired: it bought battery with a dead zone, and
    // the sleep inhibit now has its own signal (see g_speed_moving).
    g_tx.set_min_distance_m(meshrelay::TX_MIN_DISTANCE_M);
}

static void gnss_begin() {
    pinMode(PIN_VEXT_CTRL, OUTPUT);
    digitalWrite(PIN_VEXT_CTRL, LOW);      // Vext is active LOW on Heltec
    pinMode(PIN_VGNSS_CTRL, OUTPUT);
    // The standby line is edge-triggered on this family, and Quectel's own
    // hardware note is to leave the controlling GPIO an INPUT until the module
    // has booted -- otherwise the edge the ESP32 produces on the way up can
    // latch the module into standby before it ever starts. Float it now, drive
    // it once the module is running.
    pinMode(PIN_GNSS_STANDBY, INPUT);
    gnss_rail(true);
    digitalWrite(PIN_GNSS_STANDBY, HIGH);
    pinMode(PIN_GNSS_STANDBY, OUTPUT);
    digitalWrite(PIN_GNSS_STANDBY, HIGH);  // HIGH = awake
    duty_apply();
    g_duty.reset(meshrelay_now());
    g_sleeper.configure((meshrelay::GnssSleepMode)g_sleep_mode);
    // Ask the module what it is. The reply arrives as a $G.TXT sentence and is
    // logged by the tap in gnss_pump(). Worth one command at boot: the sleep
    // mechanisms that work are a property of the module and its firmware
    // version, and until now nothing in this project recorded either.
    gnss_send_nmea("PCAS06,0");
    INFOF("[meshrelay] GNSS powered, UART1 rx=39 tx=38 @9600, duty cycle %s"
          " (off %ds), sleep via %s", g_duty_enabled ? "ON" : "off",
          (int)g_duty_off_s,
          meshrelay::gnss_sleep_mode_name(
              (meshrelay::GnssSleepMode)g_sleep_mode));
}

// Recover from a wake that did not bring the receiver back.
//
// A power cycle is the one mechanism that cannot fail, so that is what
// recovery is. The mechanism that failed is charged for it and, after two
// strikes, retired: a tracker that went dark to save power has failed at
// being a tracker, and no optimisation is worth that.
static void gnss_recover(double now_s) {
    INFOF("[gnss] silent %.0fs after a %s wake -- power cycling to recover",
          (double)meshrelay::GNSS_SLEEP_WAKE_GRACE_S,
          meshrelay::gnss_sleep_mode_name(g_sleeper.in_use()));
    g_sleeper.note_failure();
    // The elapsed time is a failure, not a time-to-first-fix.
    g_duty.abandon_ttff();
    if (g_sleeper.demoted(g_sleeper.in_use()))
        INFOF("[gnss] %s retired after %u failures -- falling back to power cut",
              meshrelay::gnss_sleep_mode_name(g_sleeper.in_use()),
              (unsigned)meshrelay::GNSS_SLEEP_MAX_FAILURES);
    // Leave the standby line awake whatever happens, or a demoted pin would
    // keep the module asleep through every later power-cut cycle.
    digitalWrite(PIN_GNSS_STANDBY, HIGH);
    gnss_rail(false);
    // Blocking, and deliberately short. The module's rail needs time to
    // discharge before a power cycle counts as one, but this runs on the same
    // loop as the radio, so a full second would stall the mesh. If 250 ms
    // turns out to be too short the recovery simply fails again and the
    // mechanism is retired -- which is self-correcting, if slower.
    delay(250);
    gnss_rail(true);
    g_sleeper.note_recovery_wake(now_s, g_nmea.sentences());
}

static void gnss_pump(double now_s) {
    // Decide the power state BEFORE reading, so a pass that has just cut
    // power does not then parse the UART's last bytes into a fresh-looking
    // fix.
    // Ground speed where the module provides it, the old distance-based flag
    // only where it does not.
    const bool inhibit_sleep =
        g_module_has_speed ? g_speed_moving : g_tx.moving();
    if (g_duty.update(now_s, g_nmea.fix().valid, inhibit_sleep)) {
        if (g_duty.powered()) {
            // Read the UART BEFORE waking: whatever is sitting there arrived
            // while the receiver was meant to be asleep. More than a sentence
            // or so means the sleep did not happen.
            const int waiting = g_gnss_uart.available();
            g_wake_bytes_waiting = waiting > 0 ? (uint32_t)waiting : 0;
            if (g_sleeper.in_use() != meshrelay::GNSS_SLEEP_POWER_CUT &&
                g_wake_bytes_waiting > 64) {
                g_sleeps_not_silent++;
                INFOF("[gnss] WARNING: %u bytes arrived during a %s sleep --"
                      " the receiver did not actually stop",
                      (unsigned)g_wake_bytes_waiting,
                      meshrelay::gnss_sleep_mode_name(g_sleeper.in_use()));
            }
            // Wake by whatever put it to sleep, and start the clock on
            // time-to-first-fix. The sentence count is captured here so
            // "has it spoken SINCE the wake" can be answered later; a bare
            // validity flag cannot answer it, because a receiver that is
            // awake with no fix yet is a working mechanism, not a failure.
            gnss_wake_by(g_sleeper.in_use());
            g_sleeper.set_wake_sentences(g_nmea.sentences());
            g_sleeper.note_wake(now_s);
        } else {
            gnss_sleep_by(g_sleeper.pick(), (double)g_duty_off_s);
        }
        INFOF("[gnss] receiver %s (%s) via %s, powered %u%% of elapsed time,"
              " %u sleeps",
              g_duty.powered() ? "ON" : "OFF",
              meshrelay::gnss_state_name(g_duty.state()),
              meshrelay::gnss_sleep_mode_name(g_sleeper.in_use()),
              (unsigned)g_duty.powered_percent(),
              (unsigned)g_duty.sleeps());
    }
    if (!g_duty.powered()) return;

    while (g_gnss_uart.available()) {
        int c = g_gnss_uart.read();
        if (c < 0) break;
        // Tap for $G.TXT, which is how the module answers $PCAS06,0 with its
        // hardware and firmware identity. Assembled separately rather than
        // teaching the NMEA parser a sentence it has no other use for.
        static char txt[96];
        static size_t txt_n = 0;
        if (c == '$') { txt_n = 0; txt[txt_n++] = '$'; }
        else if (txt_n) {
            if (c == '\r' || c == '\n') {
                txt[txt_n] = 0;
                // Rate-limited: an identity line is worth logging, a stream
                // of antenna-status TXT sentences is not.
                if (strstr(txt, "TXT") && g_gnss_txt_lines < 12) {
                    g_gnss_txt_lines++;
                    INFOF("[gnss-id] %s", txt);
                }
                txt_n = 0;
            } else if (txt_n < sizeof(txt) - 1) {
                txt[txt_n++] = (char)c;
            } else {
                txt_n = 0;
            }
        }
        g_nmea.feed((char)c);
    }

    // The measurement this whole change exists to produce. Collected once
    // per cycle and attributed to the mechanism that was in use, because an
    // average across mechanisms would hide exactly the effect being tested.
    double ttff_s = 0.0;
    if (g_duty.take_ttff(&ttff_s)) {
        g_sleeper.note_fix(ttff_s);
        const meshrelay::GnssTtffStats &st = g_sleeper.stats(g_sleeper.in_use());
        INFOF("[gnss] fix %.1fs after a %s wake (n=%u, mean %.1fs,"
              " min %.1fs, max %.1fs)",
              ttff_s, meshrelay::gnss_sleep_mode_name(g_sleeper.in_use()),
              (unsigned)st.fixes, st.mean_s(), st.min_s, st.max_s);
    }

    // Checked after feeding the UART, so the sentence count is current.
    if (g_sleeper.wake_failed(now_s, g_nmea.sentences())) gnss_recover(now_s);
    const meshrelay::Fix &f = g_nmea.fix();
    if (f.epoch) g_last_fix_epoch = f.epoch;

    // Only on a fix worth believing: speed from a receiver that has not got a
    // solution is not a noise floor, it is noise.
    //
    // COUNTED PER SENTENCE, NOT PER LOOP PASS. gnss_pump() runs every pass,
    // so incrementing here unconditionally measured the loop rate instead:
    // 1,048,509 "fixes" in 38 minutes. Exactly the bug that made
    // `Positions Suppressed` read 24,823,552, made twice now, which is why
    // every counter in this file has to say what its denominator is.
    static uint32_t s_last_speed_sentences = 0;
    if (f.valid && g_nmea.sentences() != s_last_speed_sentences) {
        s_last_speed_sentences = g_nmea.sentences();
        if (f.have_speed) {
            g_fixes_with_speed++;
            g_last_speed_mps = f.speed_mps;
            if (f.speed_mps > g_max_speed_mps) g_max_speed_mps = f.speed_mps;
        } else {
            g_fixes_without_speed++;
        }
    }

#ifdef MESHRELAY_GNSS_DUMP
    // Raw sentence next to what we parsed out of it. If the raw altitude and
    // the parsed msl disagree, the bug is here; if they agree and both are
    // implausible, the receiver's altitude solution is poor -- which indoors,
    // with a passive antenna, is entirely normal regardless of how good HDOP
    // looks (HDOP is HORIZONTAL dilution and says nothing about vertical).
    static uint32_t s_last_dump = 0;
    if (g_nmea.sentences() != s_last_dump) {
        s_last_dump = g_nmea.sentences();
        static uint32_t s_n = 0;
        if ((s_n++ % 10) == 0) {
            INFOF("[gnss-raw] %s", g_nmea.last_gga());
            INFOF("[gnss-parsed] q=%d sats=%d hdop=%.1f msl=%.1f geoid=%.1f hae=%.1f valid=%d",
                  (int)f.quality, (int)f.sats, (double)f.hdop,
                  (double)f.msl_m, (double)f.geoid_m, (double)f.hae_m,
                  (int)f.valid);
        }
    }
#endif

    // Gating. A position is only sent on a REAL fix with a REAL time: the
    // encoder refuses 0,0 and refuses a zero epoch, but the honest place to
    // stop is here, before anything is built.
    if (!f.valid) return;

    // Significance, not a timer. A tracker on a parked machine should not
    // spend airtime saying so; but it must still be findable by a node that
    // joins late, hence the heartbeat underneath. Movement ONSET is never
    // delayed -- that is the update that matters most.
    // Is this fix good enough to decide the tracker MOVED, as opposed to good
    // enough to report? A continuously powered receiver has been tracking for
    // minutes and the answer is yes. One that just woke from a duty-cycle
    // sleep has a poorer solution, and the scatter between two such fixes
    // beat the 25 m movement threshold on a desk: measured 2026-11-22, a
    // stationary tracker reported moving, which then (correctly) stopped the
    // duty cycler sleeping and cut the saving from a predicted ~17% powered to
    // a measured 47%.
    //
    // When duty cycling is OFF this is always true, so the default path keeps
    // exactly the behaviour already validated on hardware.
    const bool fix_mature =
        !g_duty.enabled() ||
        (f.sats >= MOVE_MIN_SATS && g_duty.held_s(now_s) >= MOVE_MIN_HELD_S);
    // The speed floor that actually matters, sampled at the same gate the
    // movement test uses.
    if (fix_mature && f.have_speed && f.speed_mps > g_max_speed_mature_mps)
        g_max_speed_mature_mps = f.speed_mps;

    // Only a mature fix carrying a real speed may change the verdict, and
    // only ONCE PER FIX. Gated on the epoch rather than run every loop pass:
    // voting at loop rate would reach the quorum off a single noisy fix and
    // defeat the point, which is the same trap that made `Positions
    // Suppressed` read 24,823,552 and `Fixes With Speed` read 1,048,509.
    if (fix_mature && f.have_speed) {
        g_module_has_speed = true;
        if (f.epoch && f.epoch != g_speed_vote_epoch) {
            g_speed_vote_epoch = f.epoch;
            if (f.speed_mps >= MOVE_SPEED_MPS) {
                if (g_speed_votes < 250) g_speed_votes++;
                if (g_speed_votes > g_max_speed_votes)
                    g_max_speed_votes = g_speed_votes;
            } else {
                g_speed_votes = 0;
            }
            g_speed_moving = g_speed_votes >= SPEED_VOTES_NEEDED;
        }
    }
    const bool speed_moving = g_speed_moving;

    // Speed is the authority once the receiver reports it; scatter in the
    // position must not make a parked tracker "move".
    g_tx.set_distance_counts(!g_module_has_speed);
    const meshrelay::TxReason why =
        g_tx.decide(f.lat_e7, f.lon_e7, now_s, fix_mature, speed_moving);
    if (why == meshrelay::TX_SUPPRESSED) {
        g_tx.note_suppressed(now_s);
        // This cycle is finished: the fix was good enough to decide with, and
        // the decision was "nothing worth saying". Keeping the receiver
        // powered for the balance of the hold would add nothing but draw.
        // Only on a MATURE fix -- an immature one has not earned a verdict on
        // movement and must keep tracking until it has.
        if (fix_mature) g_duty.note_cycle_done(now_s);
        return;
    }

    meshrelay::PositionIn in;
    memset(&in, 0, sizeof(in));
    in.type_index = (uint8_t)g_cot_type;
    in.how_index = 1;                  // HOW_TABLE "m-g" -- machine GPS, which
                                       // is more honest than a phone's.
    in.uid = g_uid;
    in.callsign = g_callsign;
    in.epoch = f.epoch;                // GNSS time, never the MCU's clock
    // Must outlast the SLOWEST report we make, or a stationary tracker's
    // marker expires between heartbeats and flickers off the map.
    in.stale_s = meshrelay::TxPolicy::stale_s();
    in.lat_e7 = f.lat_e7;
    in.lon_e7 = f.lon_e7;
    // Omit the altitude rather than send one we do not believe. cot_codec's
    // own rule, applied one layer up: a wrong value the far end trusts is
    // worse than an absent one it can see is absent. ATAK renders the marker
    // either way; only the height is missing.
    if (f.hae_trustworthy) {
        in.have_hae = true;
        in.hae_m = (int32_t)(f.hae_m + (f.hae_m >= 0 ? 0.5f : -0.5f));
    }
    // ce from HDOP. ~2.5 m per unit of HDOP is the usual rule of thumb for a
    // consumer receiver; cot_codec drops ce outside its bounds, so a wild
    // HDOP during acquisition would silently lose the field rather than lie.
    if (f.hdop > 0.0f && f.hdop < 50.0f) {
        in.have_ce = true;
        in.ce_m = (uint32_t)(f.hdop * 2.5f + 0.5f);
    }

    uint8_t frame[128];
    const size_t n = meshrelay::encode_position(in, frame, sizeof(frame));
    if (!n) { INFO("[meshrelay] position refused by the encoder"); return; }

    // originate() stamps the hop cap from the frame's own type nibble, so a
    // T_COMPACT position gets HOPS_POSITION and can travel multi-hop. This is
    // why a position must NOT ride only on a beacon: beacons get HOPS_BEACON
    // (zero) and are never relayed.
    uint8_t wrapped[meshrelay::MAX_FRAME + meshrelay::OVERHEAD];
    size_t wn = 0;
    if (!g_relay.originate(frame, n, now_s, wrapped, sizeof(wrapped), &wn)) return;
    meshrelay_transmit(wrapped, wn);
    // Committed only once the frame has actually gone out, so a refusal
    // further down cannot advance the policy's state.
    g_tx.commit(f.lat_e7, f.lon_e7, now_s, fix_mature, speed_moving);
    // The receiver has done its job for this cycle: there is nothing left to
    // wait for, so this is the moment the off period should start from.
    g_duty.note_report(now_s);
    g_positions_sent++;
    INFOF("[meshrelay] position sent (%s): %d sats, hdop %.1f, hae %.0fm, %u bytes",
          meshrelay::tx_reason_name(why), (int)f.sats, (double)f.hdop,
          (double)f.hae_m, (unsigned)wn);
    // Why a position went out, in numbers: the speed the receiver reported,
    // whether the speed vote said moving, and the fix itself, so the distance
    // from the previous send can be worked out from two lines. Added to tell
    // receiver scatter from real travel on a parked bench tracker.
    INFOF("[meshrelay]   speed %.2f m/s, speed-vote %s, lat %ld lon %ld (e7)",
          (double)f.speed_mps, speed_moving ? "moving" : "still",
          (long)f.lat_e7, (long)f.lon_e7);
}

void meshrelay_register_provisioning() {
    using namespace RNS::Provisioning;
    Provisioner::instance()
      .register_namespace("Mesh Relay", PROV_NS_MESHRELAY)
        .field_bool("Relay Enabled", PROV_MESHRELAY_ENABLED,
                    FF_REBOOT_REQUIRED, g_enabled,
          [](const Value& v) { g_enabled = v.as_bool(); return true; },
          []() { return g_enabled; })
        // FF_SECRET keeps it out of GET_STATE responses, so the key can be
        // written but never read back off a node. FF_REBOOT_REQUIRED because
        // re-deriving costs seconds and swapping the key mid-flight would
        // orphan every peer's session at an unpredictable moment.
        .field_string("Network Passphrase", PROV_MESHRELAY_PASSPHRASE,
                      FF_SECRET | FF_REBOOT_REQUIRED,
                      g_passphrase, sizeof(g_passphrase) - 1,
          [](const Value& v) {
              strncpy(g_passphrase, v.as_string().c_str(),
                      sizeof(g_passphrase) - 1);
              g_passphrase[sizeof(g_passphrase) - 1] = '\0';
              return true;
          },
          []() { return g_passphrase; })
        .field_string("Callsign", 4, FF_LIVE_APPLY,
                      g_callsign, sizeof(g_callsign) - 1,
          [](const Value& v) {
              strncpy(g_callsign, v.as_string().c_str(), sizeof(g_callsign) - 1);
              g_callsign[sizeof(g_callsign) - 1] = '\0'; return true; },
          []() { return g_callsign; })
        .field_int("CoT Type Index", 5, FF_LIVE_APPLY, g_cot_type,
          [](const Value& v) { g_cot_type = v.as_int(); return true; },
          []() { return g_cot_type; })
        // Kept for visibility; the transmit policy decides the real cadence
        // (onset immediate, moving capped to 60 s, heartbeat 300 s).
        .field_int("Report Interval s", 6, FF_LIVE_APPLY, g_report_s,
          [](const Value& v) { g_report_s = v.as_int(); return true; },
          []() { return g_report_s; })
        .field_bool("GNSS Enabled", 7, FF_REBOOT_REQUIRED, g_gnss_enabled,
          [](const Value& v) { g_gnss_enabled = v.as_bool(); return true; },
          []() { return g_gnss_enabled; })
        // Duty cycling, LIVE_APPLY so it can be turned on and off while
        // watching the map rather than over a reboot. OFF by default: it buys
        // battery with movement responsiveness, and the receiver cannot see
        // movement while it is unpowered.
        .field_bool("GNSS Duty Cycle", 8, FF_LIVE_APPLY, g_duty_enabled,
          [](const Value& v) {
              g_duty_enabled = v.as_bool();
              duty_apply();
              return true;
          },
          []() { return g_duty_enabled; })
        // How long the receiver stays unpowered between fixes. This is also
        // the worst-case delay on noticing that the tracker has started
        // moving, so it is the one number an operator actually has to choose.
        .field_int("GNSS Off s", 9, FF_LIVE_APPLY, g_duty_off_s,
          [](const Value& v) {
              g_duty_off_s = v.as_int();
              duty_apply();
              return true;
          },
          []() { return g_duty_off_s; })
        // HOW the receiver is put to sleep. 0 = cut its power, 1 = hold the
        // module's standby pin, 2 = $PCAS12, 3 = alternate 0 and 1 for a
        // bench comparison.
        //
        // This is the setting that decides whether duty cycling is worth
        // having. Cutting the power loses the module's clock and orbit data,
        // so every wake is a COLD start -- measured at ~65 s here, against a
        // 30 s hold, which is why the saving came out at 38% powered instead
        // of the ~13% the arithmetic promised. Modes 1 and 2 leave the rail up
        // so the wake is a hot start. Default stays 0: it is the mechanism
        // already validated on this hardware, and the others earn the default
        // by measurement, not by argument.
        .field_int("GNSS Sleep Mode", 10, FF_LIVE_APPLY, g_sleep_mode,
          [](const Value& v) {
              const int32_t m = v.as_int();
              if (m < 0 || m > 3) return false;   // refuse, do not clamp
              g_sleep_mode = m;
              // Reconfiguring clears any demotion: that verdict was about the
              // old setting, and the operator may have reconnected the
              // hardware since.
              g_sleeper.configure((meshrelay::GnssSleepMode)g_sleep_mode);
              return true;
          },
          []() { return g_sleep_mode; })
        .field_string("Node Name", PROV_MESHRELAY_NODE_NAME,
                      FF_REBOOT_REQUIRED,
                      g_node_name, sizeof(g_node_name) - 1,
          [](const Value& v) {
              strncpy(g_node_name, v.as_string().c_str(),
                      sizeof(g_node_name) - 1);
              g_node_name[sizeof(g_node_name) - 1] = '\0';
              return true;
          },
          []() { return g_node_name; })
        // Raw LoRa frames: see g_lora_raw_tx. LIVE so step 2 of the rollout
        // is a re-provision, not a reflash or a reboot.
        .field_bool("LoRa Raw TX", PROV_MESHRELAY_LORA_RAW_TX, FF_LIVE_APPLY,
                    g_lora_raw_tx,
          [](const Value& v) { g_lora_raw_tx = v.as_bool(); return true; },
          []() { return g_lora_raw_tx; })
      .end();   // close "Mesh Relay"

    // Not configuration: the derived group key, kept so a boot does not pay the
    // KDF. In its own namespace so that storing it never marks the config
    // namespace as needing a reboot. FF_SECRET keeps it out of GET_STATE.
    // Writing it by hand achieves nothing -- a record whose tag does not match
    // the passphrase in force is ignored -- and erasing it costs one slow boot.
    Provisioner::instance()
      .register_namespace("Mesh Relay Cache", PROV_NS_MESHRELAY_CACHE)
        // FF_REBOOT_REQUIRED is not about needing a reboot: it is what makes
        // Codec::persist_value() save ns.working() -- the value just
        // committed -- instead of ns.effective(), which asks the live getter.
        // Without it the record was never written, measured over two boots.
        // It is also the right semantics: a cache must be loaded at boot and
        // never applied live, and the passphrase field next door is declared
        // the same way for the same reason.
        .field_bytes("Key Cache", PROV_MR_CACHE_RECORD,
                     FF_SECRET | FF_REBOOT_REQUIRED,
                     fbytes_t(), meshrelay::KEY_CACHE_BYTES,
          [](const Value& v) {
              const fbytes_t& b = v.as_bytes();
              // Anything but an exact-length record is treated as absent; the
              // record's own checks then never see a short buffer.
              g_key_cache_len =
                  (b.size() == meshrelay::KEY_CACHE_BYTES) ? b.size() : 0;
              if (g_key_cache_len > 0) {
                  memcpy(g_key_cache, b.data(), g_key_cache_len);
              }
              INFOF("[meshrelay] key cache setter: %u bytes offered, %u kept",
                    (unsigned)b.size(), (unsigned)g_key_cache_len);
              return true;
          },
          []() { return fbytes_t(g_key_cache, g_key_cache_len); })
        // The origin and transmit counter. Not secret, but flagged the same
        // way as the key cache for the same persistence reason. Losing it is
        // safe by construction: the next boot takes a NEW origin.
        .field_bytes("Identity", PROV_MR_IDENTITY_RECORD,
                     FF_REBOOT_REQUIRED,
                     fbytes_t(), meshrelay::IDENTITY_BYTES,
          [](const Value& v) {
              const fbytes_t& b = v.as_bytes();
              g_identity_len =
                  (b.size() == meshrelay::IDENTITY_BYTES) ? b.size() : 0;
              if (g_identity_len > 0) memcpy(g_identity, b.data(), g_identity_len);
              return true;
          },
          []() { return fbytes_t(g_identity, g_identity_len); })
        .field_bytes("Peer Floors", PROV_MR_PEER_FLOORS,
                     FF_REBOOT_REQUIRED,
                     fbytes_t(), meshrelay::PEER_FLOORS_RECORD_MAX,
          [](const Value& v) {
              const fbytes_t& b = v.as_bytes();
              g_floors_len = b.size() <= sizeof(g_floors_rec) ? b.size() : 0;
              if (g_floors_len > 0) memcpy(g_floors_rec, b.data(), g_floors_len);
              return true;
          },
          []() { return fbytes_t(g_floors_rec, g_floors_len); })
      .end();   // close "Mesh Relay Cache"

    // Read-only counterparts. The FINGERPRINT is the important one: it is how
    // an operator confirms two nodes hold the same key WITHOUT the key being
    // readable anywhere. Provisioning a shared secret by reading it off one
    // screen and typing it into another is exactly where a silent typo turns
    // into "the radios are broken", because a wrong passphrase and a dead
    // link look identical -- nothing arrives either way.
    Provisioner::instance()
      .register_namespace("Mesh Relay Metrics", PROV_NS_MESHRELAY_METRICS)
        .metric_string("Key Fingerprint", PROV_MR_METRIC_FP,
          []() { return g_fingerprint; })
        .metric_string("Node Origin", PROV_MR_METRIC_ORIGIN,
          []() { return g_origin_hex; })
        .metric_int("Neighbours", PROV_MR_METRIC_NEIGHBOURS,
          []() { return (int)g_relay.neighbours().connected(meshrelay_now()); })
        .metric_int("Relays Sent", PROV_MR_METRIC_RELAYED,
          []() { return (int)g_relay.stats().relays_sent; })
        .metric_int("Duplicates Dropped", PROV_MR_METRIC_DUPES,
          []() { return (int)g_relay.stats().duplicates; })
        .metric_int("Unauthenticated", PROV_MR_METRIC_UNAUTH,
          []() { return (int)g_relay.stats().unauthenticated; })
        .metric_int("Replays Refused", PROV_MR_METRIC_REPLAYED,
          []() { return (int)g_relay.stats().replayed; })
        // Non-zero means a peer still runs frame format 1 and must be
        // updated: the two formats cannot hear each other.
        .metric_int("Old-Format Frames", PROV_MR_METRIC_LEGACY,
          []() { return (int)g_relay.stats().legacy_frames; })
        .metric_bool("TX Stopped", PROV_MR_METRIC_TX_STOPPED,
          []() { return g_relay.tx_stopped(); })
        .metric_int("Transmit Epoch", PROV_MR_METRIC_EPOCH,
          []() { return (int)g_relay.epoch(); })
        // True means this node will not transmit until it is given a real
        // passphrase: the placeholder's key is public.
        .metric_bool("Placeholder Passphrase", PROV_MR_METRIC_PLACEHOLDER,
          []() { return g_placeholder_key; })
        // Arrivals by wire format. Once every node sends raw, the RNS count
        // stops moving -- that is how step 2 is confirmed from one node.
        .metric_int("LoRa Raw Frames Heard", PROV_MR_METRIC_RX_RAW,
          []() { return (int)g_rx_raw; })
        .metric_int("LoRa RNS Frames Heard", PROV_MR_METRIC_RX_RNS,
          []() { return (int)g_rx_rns; })
        .metric_int("Positions Sent", 7, []() { return (int)g_positions_sent; })
        .metric_int("GNSS Satellites", 8, []() { return (int)g_nmea.fix().sats; })
        .metric_int("GNSS Fix Quality", 9, []() { return (int)g_nmea.fix().quality; })
        .metric_int("GNSS Sentences", 10, []() { return (int)g_nmea.sentences(); })
        .metric_int("Positions Suppressed", 11, []() { return (int)g_tx.suppressed(); })
        .metric_bool("Moving", 12, []() { return g_tx.moving(); })
        // MEASURED powered time, not an assumed duty. Nothing on this bench
        // can measure current, so the honest figure to export is the one that
        // can be measured; a battery claim is then arithmetic over a datasheet
        // number and should be labelled as such.
        .metric_int("GNSS Powered %", 13,
          []() { return (int)g_duty.powered_percent(); })
        .metric_int("GNSS Sleeps", 14, []() { return (int)g_duty.sleeps(); })
        .metric_int("GNSS Acquire Timeouts", 15,
          []() { return (int)g_duty.acquire_timeouts(); })
        .metric_string("GNSS Duty State", 16,
          []() { return meshrelay::gnss_state_name(g_duty.state()); })
        // The SNR plumbing, made observable. "with" climbing alongside
        // received frames is the proof that the relay ordering has a real
        // reading to sort on; "without" staying at zero says no frame fell
        // back to the middle of the window.
        .metric_int("Frames With SNR", 17,
          []() { return (int)g_frames_with_snr; })
        .metric_int("Frames Without SNR", 18,
          []() { return (int)g_frames_without_snr; })
        .metric_int("Last RX SNR dB x10", 19,
          []() { return (int)(g_last_snr_db * 10.0f +
                              (g_last_snr_db >= 0 ? 0.5f : -0.5f)); })
        // Time-to-first-fix, per sleep mechanism, in milliseconds. These are
        // the numbers the sleep-mechanism change lives or dies by: a power
        // cut should read tens of seconds and a standby-pin wake a couple,
        // and if they read the same then the pin is doing nothing on this
        // board. Kept separate because an average over both would hide the
        // very difference being measured.
        .metric_string("GNSS Sleep Mode", 20,
          []() { return meshrelay::gnss_sleep_mode_name(
                     (meshrelay::GnssSleepMode)g_sleep_mode); })
        .metric_int("TTFF PowerCut Mean ms", 21,
          []() { return (int)(g_sleeper.stats(
                     meshrelay::GNSS_SLEEP_POWER_CUT).mean_s() * 1000.0); })
        .metric_int("TTFF PowerCut Samples", 22,
          []() { return (int)g_sleeper.stats(
                     meshrelay::GNSS_SLEEP_POWER_CUT).fixes; })
        .metric_int("TTFF StandbyPin Mean ms", 23,
          []() { return (int)(g_sleeper.stats(
                     meshrelay::GNSS_SLEEP_STANDBY_PIN).mean_s() * 1000.0); })
        .metric_int("TTFF StandbyPin Samples", 24,
          []() { return (int)g_sleeper.stats(
                     meshrelay::GNSS_SLEEP_STANDBY_PIN).fixes; })
        .metric_int("TTFF Pcas12 Mean ms", 25,
          []() { return (int)(g_sleeper.stats(
                     meshrelay::GNSS_SLEEP_COMMAND).mean_s() * 1000.0); })
        .metric_int("TTFF Pcas12 Samples", 26,
          []() { return (int)g_sleeper.stats(
                     meshrelay::GNSS_SLEEP_COMMAND).fixes; })
        // A wake that produced no NMEA at all, by mechanism. Non-zero against
        // a mechanism means it does not work on this board; the firmware has
        // already recovered by power cycling and, past two, retired it.
        .metric_int("Wake Failures StandbyPin", 27,
          []() { return (int)g_sleeper.stats(
                     meshrelay::GNSS_SLEEP_STANDBY_PIN).failures; })
        .metric_int("Wake Failures Pcas12", 28,
          []() { return (int)g_sleeper.stats(
                     meshrelay::GNSS_SLEEP_COMMAND).failures; })
        .metric_int("GNSS Recoveries", 29,
          []() { return (int)g_sleeper.recoveries(); })
        // The honesty check on the two numbers above it. If a standby-pin
        // sleep reports a 1-2 s time-to-first-fix AND this is near zero, the
        // module really slept and really hot-started. If this is in the
        // hundreds, the pin did nothing: the module never stopped, nothing
        // was saved, and the fast "wake" is an artefact.
        .metric_int("Wake Bytes Waiting", 30,
          []() { return (int)g_wake_bytes_waiting; })
        .metric_int("Sleeps Not Silent", 31,
          []() { return (int)g_sleeps_not_silent; })
        // The evidence for the movement threshold, rather than an assertion
        // about it. On a bench where the tracker is known to be stationary,
        // `Max Move Seen m` IS the scatter between independently acquired
        // fixes, and the threshold has to sit above it. If `Moving` ever reads
        // True on a parked tracker, compare these two before touching
        // anything else.
        .metric_int("Move Threshold m", 32,
          []() { return (int)(g_tx.min_distance_m() + 0.5); })
        .metric_int("Max Move Seen m", 33,
          []() { return (int)g_tx.max_move_m(); })
        // Ground speed, in mm/s so it survives an integer metric.
        //
        // WHY THIS MATTERS MORE THAN THE DISTANCE: speed comes from Doppler,
        // not from differencing two positions, so it does not carry the
        // position scatter that made a parked tracker claim to be moving.
        // `Max Speed mm/s` on a tracker known to be stationary is the
        // receiver's noise floor, and therefore the only honest basis for a
        // movement threshold. `Fixes Without Speed` must stay at 0, or the
        // field is not being populated and this whole approach is unavailable
        // on this module.
        .metric_int("Speed mm/s", 34,
          []() { return (int)(g_last_speed_mps * 1000.0f + 0.5f); })
        .metric_int("Max Speed mm/s", 35,
          []() { return (int)(g_max_speed_mps * 1000.0f + 0.5f); })
        .metric_int("Fixes With Speed", 36,
          []() { return (int)g_fixes_with_speed; })
        .metric_int("Fixes Without Speed", 37,
          []() { return (int)g_fixes_without_speed; })
        // The decisive number. If this stays near zero on a parked tracker
        // while `Max Speed mm/s` does not, then speed is usable as the
        // movement signal PROVIDED it is read from a mature fix -- and the
        // movement test already only runs on those.
        .metric_int("Max Speed Mature mm/s", 38,
          []() { return (int)(g_max_speed_mature_mps * 1000.0f + 0.5f); })
        // What the duty cycler is actually acting on. `Speed Moving` False on
        // a parked tracker while `Moving` flickers True is the whole fix
        // working: the report may chatter on scatter, the battery no longer
        // pays for it.
        .metric_bool("Speed Moving", 39, []() { return g_speed_moving; })
        .metric_bool("Module Has Speed", 40,
          []() { return g_module_has_speed; })
        // How close receiver noise ever came to the quorum on a parked
        // tracker. 1 means no spike ever repeated and two votes is ample;
        // reaching SPEED_VOTES_NEEDED means noise cleared the bar twice in a
        // row and the quorum, or the threshold, is too low.
        .metric_int("Max Speed Votes", 41,
          []() { return (int)g_max_speed_votes; })
        // Whether this boot used the cached key or paid the KDF. Without it
        // there is no way from outside to tell that caching does anything.
        .metric_bool("Key From Cache", PROV_MR_METRIC_CACHED,
          []() { return g_key_from_cache; })
      .end();   // close "Mesh Relay Metrics"
}

#ifdef MESHRELAY_PAIR_TEST
// ---------------------------------------------------------------------------
// Pair-spacing bench. AN INSTRUMENT, NOT PRODUCTION -- built behind a flag so
// it cannot reach a real node.
//
// WHAT IT MEASURES. How far apart two of this node's OWN transmissions have to
// be for a receiver to get both. Production emits a position and then a beacon
// in the SAME loop pass whenever their timers coincide, and the receiver only
// ever gets one of the two: on 2026-11-22 the phone logged 17 losses and in
// 17 of 17 the missing mesh sequence number was the one immediately before a
// beacon. A 0.4 s separation was observed working once. Nothing between those
// two points has ever been measured, and this is what fills that in.
//
// HOW THE RECEIVER KNOWS WHICH CELL A FRAME BELONGS TO. It does not need a
// clock agreement with us, because this mode emits NOTHING else -- no GNSS
// positions, no scheduled beacons, no relays. Mesh sequence number s is
// therefore pair s/2, gap PAIR_GAPS_MS[(s/2) % PAIR_GAPS_N], and an even s is
// the position while an odd s is the beacon. That mapping IS the instrument:
// adding any other transmission to this mode silently destroys it.
//
// The parity is also the probe's own calibration. The receiver logs the type
// of every frame it decodes, so "even = position, odd = beacon" holding across
// the whole run is independent evidence that the numbering never slipped.
//
// INTERLEAVED BY CONSTRUCTION. One pair per gap per round, never a block of
// pairs at one gap -- otherwise a bad patch lasting minutes lands entirely on
// whichever cell happened to be running, which is the shape that has produced
// retractions on this bench before.
//
// The gap is measured from the START of the first send, so a gap under the
// first frame's ~99 ms of air time means the second frame is queued while the
// first is still going out. 0 ms reproduces the production bug exactly.
static const uint16_t PAIR_GAPS_MS[] = { 0, 100, 150, 200, 300, 400, 800 };
static const uint32_t PAIR_GAPS_N = sizeof(PAIR_GAPS_MS) / sizeof(PAIR_GAPS_MS[0]);
// 800 ms is a POSITIVE CONTROL, not a candidate: a cell that must pass, so a
// run where everything fails is visibly a dead link rather than a floor at
// infinity.

// One pair every 8 s: 2 frames of ~99 ms and ~77 ms is 2.2% of the channel,
// well under the 10% ceiling but far above normal traffic. Bench only.
static const uint32_t PAIR_PERIOD_MS = 8000;
// Long enough for the radio, the key derivation and the first GNSS chatter to
// be out of the way, so round 1 is not measuring the boot.
static const uint32_t PAIR_SETTLE_MS = 20000;

// Fixed SYNTHETIC coordinates (Greenwich), never the real fix: a bench log is
// a publishable artefact and a real position is not. Fixed also keeps every
// frame the same size, which is the point -- the cell must vary the spacing
// and nothing else.
static const int32_t PAIR_LAT_E7 = 514779000;
static const int32_t PAIR_LON_E7 =   -15000;

static uint32_t g_pair_idx = 0;
static uint32_t g_pair_started_ms = 0;
static uint32_t g_pair_next_ms = 0;
static uint16_t g_pair_gap_ms = 0;
static bool     g_pair_b_pending = false;

static bool pair_send_position(double now_s) {
    meshrelay::PositionIn in;
    memset(&in, 0, sizeof(in));
    in.type_index = (uint8_t)g_cot_type;
    in.how_index  = 1;
    in.uid        = g_uid;
    in.callsign   = g_callsign;
    // Advanced per pair so no two frames are byte-identical, which would put
    // the receiver's duplicate cache in the measurement. The encoder carries
    // only the low 3 bytes of the time, so the size does not move.
    in.epoch      = 1795000000u + g_pair_idx;
    in.stale_s    = meshrelay::TxPolicy::stale_s();
    in.lat_e7     = PAIR_LAT_E7;
    in.lon_e7     = PAIR_LON_E7;
    in.have_hae   = true;
    in.hae_m      = 42;
    in.have_ce    = true;
    in.ce_m       = 5;

    uint8_t frame[128];
    const size_t n = meshrelay::encode_position(in, frame, sizeof(frame));
    if (!n) return false;
    uint8_t wrapped[meshrelay::MAX_FRAME + meshrelay::OVERHEAD];
    size_t wn = 0;
    if (!g_relay.originate(frame, n, now_s, wrapped, sizeof(wrapped), &wn))
        return false;
    meshrelay_transmit(wrapped, wn);
    INFOF("[pair] A pair=%lu gap=%ums %u bytes",
          (unsigned long)g_pair_idx, (unsigned)g_pair_gap_ms, (unsigned)wn);
    return true;
}

static bool pair_send_beacon(double now_s) {
    uint8_t out[meshrelay::MAX_FRAME + meshrelay::OVERHEAD];
    size_t len = 0;
    if (!g_relay.build_beacon_now(now_s, out, sizeof(out), &len)) return false;
    meshrelay_transmit(out, len);
    INFOF("[pair] B pair=%lu gap=%ums %u bytes",
          (unsigned long)g_pair_idx, (unsigned)g_pair_gap_ms, (unsigned)len);
    return true;
}

static void pair_test_loop(double now_s) {
    const uint32_t now_ms = millis();

    if (g_pair_b_pending) {
        // Unsigned difference, so the millis() rollover at 49.7 days does not
        // park the second frame of a pair for another 49.7 days.
        if (now_ms - g_pair_started_ms < g_pair_gap_ms) return;
        pair_send_beacon(now_s);
        g_pair_b_pending = false;
        g_pair_idx++;
        g_pair_next_ms = now_ms + PAIR_PERIOD_MS;
        return;
    }

    if ((int32_t)(now_ms - g_pair_next_ms) < 0) return;
    // Read the gap BEFORE sending: the log line and the receiver's
    // seq -> gap mapping must agree on which cell this pair is.
    g_pair_gap_ms = PAIR_GAPS_MS[g_pair_idx % PAIR_GAPS_N];
    if (!pair_send_position(now_s)) {
        // Nothing was wrapped, so no sequence number was consumed and the
        // mapping is still intact. Try the same pair again next period.
        g_pair_next_ms = now_ms + PAIR_PERIOD_MS;
        return;
    }
    g_pair_started_ms = now_ms;
    g_pair_b_pending = true;
}
#endif  // MESHRELAY_PAIR_TEST


// Persist the derived key so the next boot skips the KDF. Failing to store it
// is not fatal: the node runs on the key it just derived and pays the rounds
// again next boot, which is exactly the behaviour before the cache existed.
static void meshrelay_store_key_cache(const uint8_t key[meshrelay::KEY_BYTES]) {
    using namespace RNS::Provisioning;
    meshrelay::key_cache_build(g_passphrase, key, g_key_cache);
    g_key_cache_len = meshrelay::KEY_CACHE_BYTES;
    auto& prov = Provisioner::instance();
    const bool drafted = prov.field(PROV_NS_MESHRELAY_CACHE, PROV_MR_CACHE_RECORD,
                                    Value(fbytes_t(g_key_cache,
                                                   meshrelay::KEY_CACHE_BYTES)));
    const bool committed = drafted && prov.commit(PROV_NS_MESHRELAY_CACHE);
    // Both are logged, not just the failure: commit() reports the result of
    // SAVING the namespace and ignores whether the field was promoted, so
    // "true" here does not by itself mean the record will come back.
    INFOF("[meshrelay] key cache store: drafted=%d committed=%d (%u bytes)",
          (int)drafted, (int)committed, (unsigned)meshrelay::KEY_CACHE_BYTES);
}


// Draft and commit one field of the cache namespace, then prove it took.
//
// commit() reports whether the namespace was SAVED and ignores whether the
// field's draft was promoted (see meshrelay_store_key_cache), so "true" is
// not enough for the transmit counter: a record that silently did not stick
// means the next boot claims this epoch again and reuses its nonces. The
// namespace's working map -- exactly what save_namespace() writes, and not
// the field's getter, which only echoes our own buffer -- must now hold
// these bytes.
static bool meshrelay_persist_cache_field(uint8_t field, const uint8_t *p,
                                          size_t n) {
    using namespace RNS::Provisioning;
    auto& prov = Provisioner::instance();
    const Value want(fbytes_t(p, n));
    const bool drafted = prov.field(PROV_NS_MESHRELAY_CACHE, field, want);
    const bool committed = drafted && prov.commit(PROV_NS_MESHRELAY_CACHE);
    const Namespace *ns = prov.registry().find(PROV_NS_MESHRELAY_CACHE);
    const bool stuck = committed && ns && ns->working(field) == want;
    if (committed && !stuck)
        INFOF("[meshrelay] cache field %u committed but not promoted",
              (unsigned)field);
    return stuck;
}

// A seq wrap moved to a new epoch mid-run. Persisted the same way as a boot
// claim, so the next boot starts above it; false stops transmission.
static bool meshrelay_persist_epoch(uint32_t epoch) {
    meshrelay::identity_build(g_origin, epoch, g_identity);
    g_identity_len = meshrelay::IDENTITY_BYTES;
    const bool ok = meshrelay_persist_cache_field(
        PROV_MR_IDENTITY_RECORD, g_identity, g_identity_len);
    INFOF("[meshrelay] epoch %lu saved=%d", (unsigned long)epoch, (int)ok);
    return ok;
}

static void meshrelay_random_bytes(uint8_t *out, size_t n) {
    for (size_t i = 0; i < n; i++) {
#if defined(ESP32) || defined(ARDUINO_ARCH_ESP32)
        out[i] = (uint8_t)(esp_random() & 0xFF);
#else
        out[i] = (uint8_t)random(0, 256);
#endif
    }
}

static void meshrelay_save_floors_if_due() {
    if (!g_floors.dirty()) return;
    const unsigned long now = millis();
    if (g_floors_saved_ms && now - g_floors_saved_ms < FLOORS_SAVE_INTERVAL_MS)
        return;
    g_floors_len = g_floors.serialize(g_floors_rec, sizeof(g_floors_rec));
    const bool ok = g_floors_len &&
        meshrelay_persist_cache_field(PROV_MR_PEER_FLOORS, g_floors_rec,
                                      g_floors_len);
    g_floors_saved_ms = now ? now : 1;
    // Cleared even on failure: retrying every loop pass would hammer a store
    // that just refused. The next advance tries again.
    g_floors.clear_dirty();
    INFOF("[meshrelay] peer floors saved=%d (%u peers)", (int)ok,
          (unsigned)g_floors.size());
}

void meshrelay_setup() {
    if (g_ready) return;
    if (!g_enabled) {
        INFO("[meshrelay] disabled by provisioning");
        return;
    }
    if (op_mode != kRoleTnc) {
        // Not an error and not a fault: this board is somebody's radio.
        // Boot into standalone mode (rnodeconf --tnc) to make it a tracker.
        INFO("[meshrelay] host-controlled radio: relay, beacons and GNSS stay off");
        return;
    }

    uint8_t key[meshrelay::KEY_BYTES];
    // 200k PBKDF2 rounds is seconds on an ESP32-S3, paid at boot and never on a
    // per-frame path. The cached record carries a tag for the passphrase it was
    // built for, so a changed passphrase, a wiped store fallen back to the
    // placeholder, and a corrupt record are all misses that derive again --
    // which is what made caching safe to do at last (src/key_cache.h).
    INFOF("[meshrelay] key cache at setup: %u bytes held",
          (unsigned)g_key_cache_len);
    g_key_from_cache = meshrelay::key_cache_load(g_key_cache, g_key_cache_len,
                                                 g_passphrase, key);
    if (g_key_from_cache) {
        meshrelay::key_fingerprint(key, g_fingerprint);
        INFOF("[meshrelay] key from cache, fingerprint %s", g_fingerprint);
    } else {
        const unsigned long t0 = millis();
        meshrelay::derive_key(g_passphrase, key);
        meshrelay::key_fingerprint(key, g_fingerprint);
        INFOF("[meshrelay] key derived in %lu ms, fingerprint %s",
              millis() - t0, g_fingerprint);
        meshrelay_store_key_cache(key);
    }

    // The mesh origin must be STABLE across reboots: it is this node's flood
    // identity and what every peer's duplicate cache and neighbour digest are
    // keyed on. It is stored WITH the transmit counter, and this boot claims
    // the next counter value (src/node_identity.h). A missing record -- first
    // boot on frame format 2, or a wipe -- gives a new random origin from 0,
    // which is a fresh nonce space rather than a reused one.
    // A new origin when one is needed: random, but hashed together with this
    // board's unique id and the boot time, so a weak or unseeded generator
    // still cannot hand two boards the same origin (which would be shared
    // nonces under the group key), while a wiped board still gets a new one.
    uint8_t fresh[meshrelay::ORIGIN_LEN];
    {
        uint8_t noise[16];
        meshrelay_random_bytes(noise, sizeof(noise));
        const uint32_t t = (uint32_t)micros();
        SHA256 h;
        uint8_t d[32];
        h.reset();
        h.update("atakrns-origin-v2", 17);
        h.update(device_uid, DEVICE_UID_LEN_MESHRELAY);
        h.update(noise, sizeof(noise));
        h.update(&t, sizeof(t));
        h.finalize(d, sizeof(d));
        memcpy(fresh, d, sizeof(fresh));
    }
    meshrelay::BootClaim claim;
    meshrelay::identity_claim_boot(g_identity, g_identity_len, fresh, &claim);
    memcpy(g_identity, claim.record, meshrelay::IDENTITY_BYTES);
    g_identity_len = meshrelay::IDENTITY_BYTES;
    const bool claim_saved = meshrelay_persist_cache_field(
        PROV_MR_IDENTITY_RECORD, g_identity, g_identity_len);
    static const char *const REASONS[] = {"continued", "new (no record)",
                                          "new (counter used up)"};
    INFOF("[meshrelay] identity %s, epoch %lu, saved=%d",
          REASONS[claim.reason], (unsigned long)claim.counter,
          (int)claim_saved);
    // Not saved means the next boot could claim this epoch again, i.e. reuse
    // its nonces. Receive and relay nothing of our own until it is fixed:
    // EPOCH_SPACE is out of range, so the relay starts with transmit stopped.
    const uint32_t epoch = claim_saved ? claim.counter : meshrelay::EPOCH_SPACE;
    if (!claim_saved)
        INFO("[meshrelay] TRANSMIT STOPPED: cannot save the transmit counter");
    uint8_t origin[meshrelay::ORIGIN_LEN];
    memcpy(origin, claim.origin, meshrelay::ORIGIN_LEN);
    memcpy(g_origin, origin, meshrelay::ORIGIN_LEN);

    // Peer floors belong to one key; the fingerprint's two bytes say which.
    uint8_t key_tag[2] = {0, 0};
    for (int i = 0; i < 4; i++) {
        const char ch = g_fingerprint[i];
        const uint8_t v = (ch >= '0' && ch <= '9') ? ch - '0'
                        : (ch >= 'a' && ch <= 'f') ? ch - 'a' + 10 : 0;
        key_tag[i / 2] = (uint8_t)((key_tag[i / 2] << 4) | v);
    }
    g_floors.load(g_floors_rec, g_floors_len, key_tag);
    INFOF("[meshrelay] %u peer floors loaded", (unsigned)g_floors.size());
    g_relay.set_peer_floors(&g_floors);
    g_relay.set_epoch_persist_fn(meshrelay_persist_epoch);

    g_relay.set_airtime_fn(meshrelay_airtime);
    g_relay.set_jitter_fn(meshrelay_jitter);
    meshrelay::node_id_hex(origin, g_origin_hex);
    if (!g_uid[0]) snprintf(g_uid, sizeof(g_uid), "RTAK-%s", g_origin_hex);
    g_relay.begin(key, origin, g_node_name, meshrelay_now(), epoch);
    g_placeholder_key = !g_passphrase[0] ||
                        strcmp(g_passphrase, MESHRELAY_PLACEHOLDER) == 0;
    g_relay.set_tx_blocked(g_placeholder_key);
    if (g_placeholder_key)
        INFO("[meshrelay] TRANSMIT BLOCKED: still on the placeholder passphrase, "
             "whose key is public. Provision a real one.");

    // One destination serves both directions, as rtak's bridge does:
    // RNS.Packet(_destination, sealed).send() sends on the same object the
    // receive callback is registered against.
    g_dest = RNS::Destination(
        {RNS::Type::NONE},
        RNS::Type::Destination::IN,
        RNS::Type::Destination::PLAIN,
        MESHRELAY_APP_NAME,
        MESHRELAY_ASPECTS);
    g_dest.set_packet_callback(meshrelay_on_packet);

    if (g_gnss_enabled) gnss_begin();

    g_ready = true;
#ifdef MESHRELAY_PAIR_TEST
    g_pair_next_ms = millis() + PAIR_SETTLE_MS;
    INFOF("[pair] PAIR TEST BUILD -- %lu gap cells, one pair per %lu ms, "
          "first pair in %lu ms. No GNSS positions, no scheduled beacons, "
          "no relays.",
          (unsigned long)PAIR_GAPS_N, (unsigned long)PAIR_PERIOD_MS,
          (unsigned long)PAIR_SETTLE_MS);
#endif
    INFOF("[meshrelay] ready as %02x%02x%02x on %s.%s",
          origin[0], origin[1], origin[2],
          MESHRELAY_APP_NAME, MESHRELAY_ASPECTS);
}

void meshrelay_loop() {
#ifdef MESHRELAY_GNSS_PROBE
    gnss_probe_loop();
#endif
    if (!g_ready) return;
#ifdef MESHRELAY_PAIR_TEST
    // The instrument owns the radio completely. No GNSS positions, no
    // scheduled beacons, no relays -- see the note on PAIR_GAPS_MS.
    pair_test_loop(meshrelay_now());
    return;
#else
    if (g_gnss_enabled) gnss_pump(meshrelay_now());
    meshrelay_save_floors_if_due();
    uint8_t out[meshrelay::MAX_FRAME + meshrelay::OVERHEAD];
    size_t len = 0;
    if (!g_relay.poll(meshrelay_now(), out, sizeof(out), &len)) return;
    meshrelay_transmit(out, len);
#endif
}

bool meshrelay_ready() { return g_ready; }

const char *meshrelay_display_warning() {
    if (!g_ready) return nullptr;
    if (g_placeholder_key) return "NO KEY - NOT SENDING";
    if (g_relay.tx_stopped()) return "TX STOPPED";
    return nullptr;
}

#else   // !HAS_RNS

void meshrelay_register_provisioning() {}
void meshrelay_setup() {}
void meshrelay_loop() {}
bool meshrelay_ready() { return false; }
const char *meshrelay_display_warning() { return nullptr; }

#endif
