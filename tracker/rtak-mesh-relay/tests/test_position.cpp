// Phase 2 steps 1-3: NMEA parsing, fix gating, and the position encoder.
#include "vectors.h"
#include "../src/nmea.h"
#include "../src/cot_position.h"
#include "../src/tx_policy.h"
#include <cstdio>
#include <cstring>
#include <string>

using namespace meshrelay;
static int failures = 0, checks = 0;
static void ok(bool c, const char *what, const std::string &d = "") {
    checks++;
    if (!c) { failures++; printf("  FAIL  %s%s%s\n", what, d.empty()?"":" -- ", d.c_str()); }
}
static std::string hex(const uint8_t *b, size_t n) {
    static const char *h="0123456789abcdef"; std::string s;
    for (size_t i=0;i<n;i++){ s+=h[b[i]>>4]; s+=h[b[i]&0xF]; } return s;
}
static void feed(NmeaParser &p, const char *s) { while (*s) p.feed(*s++); }

static void test_coord() {
    printf("ddmm.mmmm -> decimal degrees\n");
    // 5128.3900 N = 51 deg + 28.39/60 = 51.4731667
    ok(nmea_coord_to_e7("5128.3900", 'N', false) == 514731667, "lat N",
       std::to_string(nmea_coord_to_e7("5128.3900",'N',false)));
    ok(nmea_coord_to_e7("5128.3900", 'S', false) == -514731667, "lat S");
    // 00008.7000 W = 0 deg + 8.7/60 = 0.1450000  (3 degree digits for lon)
    ok(nmea_coord_to_e7("00008.7000", 'W', true) == -1450000, "lon W",
       std::to_string(nmea_coord_to_e7("00008.7000",'W',true)));
    ok(nmea_coord_to_e7("11210.1878", 'W', true) == -1121697967, "lon 3-digit W",
       std::to_string(nmea_coord_to_e7("11210.1878",'W',true)));
    // the classic bug: treating the whole field as degrees would give 5128.39
    ok(nmea_coord_to_e7("5128.3900",'N',false) < 520000000, "not read as 5128 degrees");
}

static void test_nmea_gating() {
    printf("fix gating -- nothing is valid until GGA and RMC agree\n");
    NmeaParser p;
    // No fix: quality 0, RMC void. This is what the bench saw before lock.
    feed(p, "$GNGGA,004451.000,,,,,0,00,25.5,,,,,,*7E\r\n");
    ok(!p.fix().valid, "no fix with quality 0");
    feed(p, "$GNRMC,004451.000,V,,,,,,,231126,,,N,V*28\r\n");
    ok(!p.fix().valid, "still invalid with RMC void");
    ok(p.sentences() == 2, "two sentences parsed", std::to_string(p.sentences()));
    ok(p.bad_checksums() == 0, "checksums good");

    // A bad checksum must be rejected, not parsed.
    NmeaParser q;
    feed(q, "$GNGGA,004451.000,,,,,0,00,25.5,,,,,,*00\r\n");
    ok(q.bad_checksums() == 1, "bad checksum counted");
    ok(q.sentences() == 0, "bad sentence not counted as parsed");

    // Now a real fix, with geoid separation.
    NmeaParser r;
    feed(r, "$GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V*13\r\n");
    feed(r, "$GNGGA,004625.000,5128.3900,N,00008.7000,W,1,07,4.1,350.3,M,-30.1,M,,*76\r\n");
    const Fix &f = r.fix();
    ok(f.quality == 1, "quality 1");
    ok(f.sats == 7, "7 satellites");
    ok(f.lat_e7 == 514731667, "lat", std::to_string(f.lat_e7));
    ok(f.lon_e7 == -1450000, "lon", std::to_string(f.lon_e7));
    // THE ALTITUDE TRAP: hae = msl + geoid separation
    ok(f.msl_m > 350.2f && f.msl_m < 350.4f, "msl 350.3");
    ok(f.geoid_m < -30.0f && f.geoid_m > -30.2f, "geoid -30.1");
    ok(f.hae_m > 320.1f && f.hae_m < 320.3f, "hae = msl + geoid = 320.2",
       std::to_string(f.hae_m));
    ok(f.have_date, "date from RMC");
    ok(f.valid, "fix is valid once both agree");
    // 2026-11-23 00:46:25 UTC
    ok(f.epoch == 1795394785u, "epoch", std::to_string(f.epoch));
}

static void test_weak_fix_gating() {
    printf("weak fixes -- a fix that exists is not a fix worth sending\n");
    NmeaParser p;
    // 3 satellites: below MIN_SATS, so not a usable 3D solution.
    feed(p, "$GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V*13\r\n");
    feed(p, "$GNGGA,004625.000,5128.3900,N,00008.7000,W,1,03,2.0,350.3,M,-30.1,M,,*75\r\n");
    ok(!p.fix().valid, "3 satellites is not enough");

    // 5 satellites: position usable, altitude not yet.
    NmeaParser q;
    feed(q, "$GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V*13\r\n");
    feed(q, "$GNGGA,004625.000,5128.3900,N,00008.7000,W,1,05,2.0,350.3,M,-30.1,M,,*73\r\n");
    ok(q.fix().valid, "5 satellites is a usable position");
    ok(!q.fix().hae_trustworthy, "but not a trustworthy altitude");

    // 10 satellites at HDOP 1.2 -- the real bench reading once settled.
    NmeaParser r;
    feed(r, "$GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V*13\r\n");
    feed(r, "$GNGGA,004625.000,5128.3900,N,00008.7000,W,1,10,1.2,367.9,M,-30.1,M,,*78\r\n");
    ok(r.fix().valid, "10 satellites is valid");
    ok(r.fix().hae_trustworthy, "and its altitude is trustworthy");
    ok(r.fix().hae_m > 337.7f && r.fix().hae_m < 337.9f, "hae 337.8",
       std::to_string(r.fix().hae_m));

    // A huge HDOP must fail even with satellites.
    NmeaParser t;
    feed(t, "$GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V*13\r\n");
    feed(t, "$GNGGA,004625.000,5128.3900,N,00008.7000,W,1,08,25.5,350.3,M,-30.1,M,,*4E\r\n");
    ok(!t.fix().valid, "HDOP 25.5 is refused");
}

static void test_varints() {
    printf("varints\n");
    uint8_t b[16]; size_t n;
    n = put_uvarint(0, b, sizeof(b));      ok(n==1 && b[0]==0x00, "uvarint 0");
    n = put_uvarint(127, b, sizeof(b));    ok(n==1 && b[0]==0x7f, "uvarint 127");
    n = put_uvarint(128, b, sizeof(b));    ok(n==2 && b[0]==0x80 && b[1]==0x01, "uvarint 128");
    n = put_svarint(120, b, sizeof(b));    ok(n==2 && b[0]==0xf0 && b[1]==0x01, "svarint 120",
       hex(b,n));
    n = put_svarint(-1, b, sizeof(b));     ok(n==1 && b[0]==0x01, "svarint -1");
    n = put_svarint(0, b, sizeof(b));      ok(n==1 && b[0]==0x00, "svarint 0");
}

static void test_encoder() {
    printf("position encoder, byte-exact (%zu cases)\n", vec::POSITIONS_N);
    ok(CTRL_COMPACT_POS == vec::PY_CTRL_COMPACT, "ctrl byte");
    for (size_t i = 0; i < vec::POSITIONS_N; i++) {
        const vec::PosCase &c = vec::POSITIONS[i];
        PositionIn in;
        memset(&in, 0, sizeof(in));
        in.type_index = (uint8_t)c.type_index;
        in.how_index  = (uint8_t)c.how_index;
        in.uid = c.uid; in.callsign = c.callsign;
        in.epoch = c.epoch; in.stale_s = c.stale_s;
        in.lat_e7 = c.lat_e7; in.lon_e7 = c.lon_e7;
        in.have_hae = c.has_hae != 0; in.hae_m = c.hae;
        in.have_ce = c.has_ce != 0;   in.ce_m = (uint32_t)c.ce;
        in.have_battery = c.has_bat != 0; in.battery_pct = (uint8_t)c.bat;
        uint8_t out[256];
        const size_t n = encode_position(in, out, sizeof(out));
        ok(n == c.frame_len && memcmp(out, c.frame, n) == 0, "frame bytes",
           std::string(c.label) + "\n        got  " + hex(out, n) +
           "\n        want " + hex(c.frame, c.frame_len));
    }
}

static void test_refusals() {
    printf("refusals -- never put a believable wrong position on the air\n");
    uint8_t out[256];
    PositionIn in; memset(&in, 0, sizeof(in));
    in.uid = "T1"; in.epoch = 1795394785u; in.stale_s = 120;
    in.type_index = 1; in.how_index = 1;
    in.lat_e7 = 514731667; in.lon_e7 = -1450000;
    ok(encode_position(in, out, sizeof(out)) > 0, "a good position encodes");

    PositionIn bad = in; bad.epoch = 0;
    ok(encode_position(bad, out, sizeof(out)) == 0, "refuses with no GNSS time");
    bad = in; bad.uid = 0;
    ok(encode_position(bad, out, sizeof(out)) == 0, "refuses with no uid");
    bad = in; bad.lat_e7 = 910000000;
    ok(encode_position(bad, out, sizeof(out)) == 0, "refuses lat out of range");
    bad = in; bad.lon_e7 = -1810000000;
    ok(encode_position(bad, out, sizeof(out)) == 0, "refuses lon out of range");
    ok(encode_position(in, out, 4) == 0, "refuses when it will not fit");
}

static void test_tx_policy() {
    printf("transmit policy -- quiet when still, instant when it starts moving\n");
    // ~1 m of latitude is 1e-5 degrees * ... use metres directly via helper.
    const int32_t LAT = 514731667, LON = -1450000;
    // 25 m north is about 2.25e-6 degrees of latitude per metre -> 25 m ~ 2250 e-7
    const int32_t LAT_25M = LAT + 2250;
    const int32_t LAT_5M  = LAT + 450;

    ok(tx_distance_m(LAT, LON, LAT_25M, LON) > 20.0 &&
       tx_distance_m(LAT, LON, LAT_25M, LON) < 30.0, "25 m step measures ~25 m",
       std::to_string(tx_distance_m(LAT, LON, LAT_25M, LON)));
    ok(tx_distance_m(LAT, LON, LAT_5M, LON) < 10.0, "5 m step is inside GPS jitter");

    TxPolicy p;
    double t = 1000.0;
    ok(p.decide(LAT, LON, t) == TX_FIRST_FIX, "first fix always goes");
    p.commit(LAT, LON, t);

    // Stationary, well inside the heartbeat: silence.
    t += 60.0;
    ok(p.decide(LAT, LON, t) == TX_SUPPRESSED, "stationary at +60s is suppressed");
    t += 60.0;
    ok(p.decide(LAT_5M, LON, t) == TX_SUPPRESSED, "GPS jitter does not retrigger");

    // Heartbeat eventually fires so a late joiner can find it.
    t = 1000.0 + TX_HEARTBEAT_S + 1.0;
    ok(p.decide(LAT, LON, t) == TX_HEARTBEAT, "heartbeat fires when still");

    // Movement onset is immediate, even seconds after the last report.
    TxPolicy q;
    double u = 2000.0;
    q.commit(LAT, LON, u);
    u += 5.0;
    ok(q.decide(LAT_25M, LON, u) == TX_ONSET, "onset is NOT rate-limited");
    q.commit(LAT_25M, LON, u);
    ok(q.moving(), "now considered moving");

    // While moving, further reports are capped.
    u += 5.0;
    const int32_t LAT_50M = LAT + 4500;
    ok(q.decide(LAT_50M, LON, u) == TX_SUPPRESSED, "moving reports are rate-capped");
    u += TX_MOVING_INTERVAL_S;
    ok(q.decide(LAT_50M, LON, u) == TX_MOVING, "and go once the interval is up");

    // A teleport is reported but must not be read as movement.
    TxPolicy r;
    r.commit(LAT, LON, 3000.0);
    ok(r.decide(LAT + 20000000, LON, 3005.0) == TX_SUPPRESSED,
       "an implausible jump is not an onset");

    // A receiver that reports ground speed is the authority: scatter in the
    // position must not make a parked tracker move (bench, 2026-12-10: 20-45 m
    // of drift a minute at HDOP ~1.3 with the speed reading 0.00).
    TxPolicy w;
    w.set_distance_counts(false);
    w.commit(LAT, LON, 4000.0, true, false);
    ok(w.decide(LAT_50M, LON, 4060.0, true, false) == TX_SUPPRESSED,
       "50 m of scatter with speed 0 is not movement");
    w.commit(LAT_50M, LON, 4060.0, true, false);
    ok(!w.moving(), "and does not latch the moving flag");
    ok(w.decide(LAT_50M, LON, 4065.0, true, true) == TX_ONSET,
       "real speed still starts movement at once");
    TxPolicy x;                       // a receiver with no speed keeps the old test
    x.commit(LAT, LON, 5000.0);
    ok(x.decide(LAT_25M, LON, 5005.0) == TX_ONSET,
       "without speed, distance still counts");

    // The stale time must outlast the slowest report we make.
    ok((double)TxPolicy::stale_s() > TX_HEARTBEAT_S,
       "stale time covers the heartbeat", std::to_string(TxPolicy::stale_s()));
}


// ---------------------------------------------------------------------------
// Speed over ground (RMC field 7). This is the signal that answers "am I
// moving", because it comes from Doppler rather than from differencing two
// positions, so a stationary receiver reads ~0 however much its reported
// position scatters.
// ---------------------------------------------------------------------------

// Build a sentence with a COMPUTED checksum. Hand-written NMEA checksums have
// been wrong twice on this bench, so the body is the only thing stated here
// and the checksum is derived.
static void feed_nmea(NmeaParser &p, const std::string &body) {
    uint8_t cs = 0;
    for (char c : body) cs ^= (uint8_t)c;
    char tail[8];
    snprintf(tail, sizeof(tail), "*%02X\r\n", cs);
    feed(p, ("$" + body + tail).c_str());
}

static void test_rmc_speed_parsed() {
    printf("speed -- parsed from RMC, in m/s, absence distinguishable\n");
    NmeaParser p;
    // Known-good sentence, stationary: field 7 is "0.0".
    feed(p, "$GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V*13\r\n");
    ok(p.fix().have_speed, "a present field is reported as present");
    ok(p.fix().speed_mps < 0.01f, "standing still reads ~0",
       std::to_string(p.fix().speed_mps));

    // ~2.7 knots is a walking pace: 1.389 m/s.
    NmeaParser w;
    feed_nmea(w, "GNRMC,004625.000,A,5128.3900,N,00008.7000,W,2.7,0.0,231126,,,A,V");
    ok(w.fix().have_speed, "walking fix has speed");
    ok(w.fix().speed_mps > 1.38f && w.fix().speed_mps < 1.40f,
       "2.7 knots is ~1.389 m/s", std::to_string(w.fix().speed_mps));

    // An EMPTY field is not zero. A caller that read it as 0.0 would call a
    // moving tracker stationary, which is the failure that matters.
    NmeaParser e;
    feed_nmea(e, "GNRMC,004625.000,A,5128.3900,N,00008.7000,W,,,231126,,,A,V");
    ok(!e.fix().have_speed, "an absent field is absent, not zero");

    // A wild value is a parse that went wrong, not a fast tracker.
    NmeaParser b;
    feed_nmea(b, "GNRMC,004625.000,A,5128.3900,N,00008.7000,W,2000.0,0.0,231126,,,A,V");
    ok(!b.fix().have_speed, "an absurd speed is refused rather than believed");
}

static void test_gga_satellites_are_not_speed() {
    printf("speed -- GGA field 7 is the SATELLITE COUNT, never speed\n");
    // REGRESSION. The speed parser was briefly duplicated into handle_gga,
    // where field 7 is the number of satellites rather than knots. With 10
    // satellites that reads as 10 knots, so a tracker sitting on a desk would
    // have reported 5.1 m/s -- exactly inverting the fix it was part of.
    NmeaParser p;
    feed(p, "$GNGGA,004625.000,5128.3900,N,00008.7000,W,1,10,1.2,367.9,M,-30.1,M,,*78\r\n");
    ok(p.fix().sats == 10, "satellites parsed", std::to_string(p.fix().sats));
    ok(!p.fix().have_speed, "GGA must not claim a speed");
    ok(p.fix().speed_mps < 0.01f, "and must not leave one behind",
       std::to_string(p.fix().speed_mps));
}

static void test_invalidate_clears_speed() {
    printf("speed -- a stale speed is dropped with the stale fix\n");
    NmeaParser p;
    feed_nmea(p, "GNRMC,004625.000,A,5128.3900,N,00008.7000,W,2.7,0.0,231126,,,A,V");
    ok(p.fix().have_speed, "speed in hand");
    const uint32_t sentences = p.sentences();
    p.invalidate_fix();
    ok(!p.fix().have_speed, "speed dropped on invalidate");
    ok(p.fix().speed_mps < 0.01f, "and zeroed");
    // The lifetime counters survive: they are the only evidence the receiver
    // is wired up at all.
    ok(p.sentences() == sentences, "sentence count survives invalidate_fix");
}

// "$" body "*XX\r\n" with the right checksum, so a malformed FIELD is what
// is being tested, not a malformed sentence.
static std::string nmea(const std::string &body) {
    unsigned char c = 0;
    for (char ch : body) c ^= (unsigned char)ch;
    char tail[8];
    snprintf(tail, sizeof(tail), "*%02X\r\n", c);
    return "$" + body + tail;
}

static void test_garbage_is_refused() {
    printf("malformed GPS input is refused, never converted (finding 24)\n");
    int32_t v = 0;
    ok(nmea_coord_to_e7_checked("5128.3900", 'N', false, &v) && v == 514731667,
       "a good latitude");
    const char *bad_lat[] = {"51x8.39", "5161.0", "9100.0", "5128..39",
                             "51281e999", "5", "", "5128.39-", "5128.1234567890123"};
    for (const char *f : bad_lat)
        ok(!nmea_coord_to_e7_checked(f, 'N', false, &v), "bad latitude", f);
    ok(!nmea_coord_to_e7_checked("18100.0000", 'E', true, &v), "longitude past 180");
    ok(!nmea_coord_to_e7_checked("5128.3900", 'X', false, &v), "unknown hemisphere");
    ok(!nmea_coord_to_e7_checked("5128.3900", 'E', false, &v), "E on a latitude");
    ok(nmea_coord_to_e7("51281e999", 'N', false) == 0, "unchecked form gives 0");

    // A garbled latitude voids the fix instead of putting it on the equator.
    NmeaParser p;
    feed(p, nmea("GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V").c_str());
    feed(p, nmea("GNGGA,004625.000,51z8.3900,N,00008.7000,W,1,10,1.2,350.3,M,-30.1,M,,").c_str());
    ok(!p.fix().valid, "garbled latitude: no fix");
    ok(p.fix().lat_e7 == 0 && p.fix().lon_e7 == 0, "and nothing half-written");

    // A nonsense date is ignored, not run through the calendar arithmetic.
    NmeaParser q;
    feed(q, nmea("GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,991399,,,A,V").c_str());
    ok(!q.fix().have_date, "month 13 day 99 is not a date");
    NmeaParser r;
    feed(r, nmea("GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,2311x6,,,A,V").c_str());
    ok(!r.fix().have_date, "a non-digit date is not a date");

    // A time of day past 23:59:60 is ignored.
    NmeaParser t;
    feed(t, nmea("GNRMC,256199.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V").c_str());
    feed(t, nmea("GNGGA,256199.000,5128.3900,N,00008.7000,W,1,10,1.2,350.3,M,-30.1,M,,").c_str());
    ok(!t.fix().valid, "hour 25 gives no epoch, so no valid fix");

    // The good sentences built the same way still work.
    NmeaParser g;
    feed(g, nmea("GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V").c_str());
    feed(g, nmea("GNGGA,004625.000,5128.3900,N,00008.7000,W,1,10,1.2,350.3,M,-30.1,M,,").c_str());
    ok(g.fix().valid && g.fix().epoch == 1795394785u, "control case still valid");

    // The zigzag encoder on the most negative values (was a negative shift).
    uint8_t buf[16];
    ok(put_svarint(INT64_MIN, buf, sizeof(buf)) == 10, "INT64_MIN encodes");
    ok(put_svarint(-1, buf, sizeof(buf)) == 1 && buf[0] == 1, "-1 is zigzag 1");
}

int main() {
    test_garbage_is_refused();
    test_rmc_speed_parsed();
    test_gga_satellites_are_not_speed();
    test_invalidate_clears_speed();
    test_tx_policy();
    test_coord();
    test_nmea_gating();
    test_weak_fix_gating();
    test_varints();
    test_encoder();
    test_refusals();
    printf("\n%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
