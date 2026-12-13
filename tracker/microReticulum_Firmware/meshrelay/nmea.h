// NMEA 0183 parsing for the Heltec V4's GNSS module.
//
// The module is multi-constellation (GPS + BeiDou), so sentences arrive with
// $GN (combined), $GP and $BD talker ids. Only GGA and RMC are needed: GGA
// carries the fix, altitude and geoid separation, RMC the date and the
// validity flag.
//
// WHY GEOID SEPARATION MATTERS: GGA reports altitude above MEAN SEA LEVEL
// plus a separate geoid separation. CoT's `hae` is height above the
// ELLIPSOID, so hae = msl + separation. Measured on this bench the separation
// is -30.1 m, so dropping it puts every marker 30 m out vertically -- wrong in
// a way that looks entirely plausible on a map.
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace meshrelay {

// Gating thresholds. A fix that merely EXISTS is not a fix worth sending:
// on 2026-11-22 this bench transmitted a position whose altitude was ~300 m
// wrong, from a receiver reporting quality=1 and a healthy-looking HDOP. HDOP
// is HORIZONTAL dilution and says nothing about the vertical solution, so a
// good HDOP cannot be used to trust an altitude.
static const uint8_t MIN_SATS = 4;        // below this, no 3D solution at all
static const float   MAX_HDOP = 10.0f;    // beyond this, horizontal is junk too
static const uint8_t MIN_SATS_FOR_HAE = 6;  // altitude needs more than position

struct Fix {
    bool valid;            // quality, satellites, HDOP and RMC all agree
    bool hae_trustworthy;  // enough satellites to believe the altitude
    int32_t lat_e7;        // 1e-7 degrees, the scale ATAK and Meshtastic use
    int32_t lon_e7;
    float hae_m;           // msl + geoid separation
    float msl_m;
    float geoid_m;
    float hdop;
    uint8_t sats;
    uint8_t quality;       // GGA field 6
    uint32_t epoch;        // from RMC date + GGA/RMC time, 0 until both seen
    bool have_date;
    // Speed over ground, from RMC field 7. THE RIGHT SIGNAL FOR "AM I
    // MOVING", and the reason is that it does not come from differencing
    // positions: the receiver derives it from Doppler shift, which is far
    // less noisy than the pseudo-range the position comes from. A stationary
    // receiver reports ~0 here however much its reported position scatters.
    //
    // Differencing two positions, by contrast, measures the scatter as well
    // as the travel, which is what made a parked tracker claim to be moving
    // in 30 of 128 samples.
    float speed_mps;
    bool have_speed;       // the field was present and parsed
};

class NmeaParser {
 public:
    NmeaParser() { reset(); }
    void reset();

    // Drop the current fix and any half-received sentence, but KEEP the
    // lifetime counters. Used when the receiver is powered down and back up:
    // a fix from before the sleep is a position this tracker may have left
    // minutes ago, and reporting it as current is the one failure a
    // duty-cycled tracker must not have. reset() would also zero
    // sentences()/bad_checksums(), which are the only evidence that the
    // receiver is wired up at all.
    void invalidate_fix();

    // Feed one byte. Returns true when a complete, checksum-valid sentence
    // was just consumed (whether or not it changed the fix).
    bool feed(char c);

    const Fix &fix() const { return fix_; }

    // Counters, for a status line that can tell "no antenna" from "no data".
    uint32_t sentences() const { return sentences_; }
    uint32_t bad_checksums() const { return bad_checksums_; }

    // The last GGA seen, verbatim. Diagnostic only: comparing this against
    // the parsed Fix is what separates a receiver reporting a bad altitude
    // from this code reading the wrong field.
    const char *last_gga() const { return last_gga_; }

 private:
    bool handle(const char *s, size_t n);
    bool handle_gga(char *s);
    bool handle_rmc(char *s);

    char buf_[128];
    size_t n_;
    bool in_sentence_;
    Fix fix_;
    uint32_t sentences_, bad_checksums_;
    char last_gga_[128];
    uint32_t tod_;         // seconds since midnight UTC, from GGA/RMC
    bool have_tod_;
    uint32_t days_;        // days since epoch, from RMC date
};

// ddmm.mmmm -> 1e-7 degrees. The classic bug is treating the whole field as
// degrees; the first two (or three, for longitude) digits are degrees and the
// rest is minutes.
// The same, but false for anything that is not a coordinate: a wrong
// hemisphere letter, non-digits, minutes outside 0-60, or a value past 90/180
// degrees. The parser uses this one, so a garbled sentence voids the fix.
bool nmea_coord_to_e7_checked(const char *field, char hemi, bool is_lon,
                              int32_t *out);
int32_t nmea_coord_to_e7(const char *field, char hemi, bool is_lon);  // 0 when invalid

}  // namespace meshrelay
