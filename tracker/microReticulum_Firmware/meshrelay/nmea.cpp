#include "nmea.h"
#include <string.h>
#include <stdlib.h>

namespace meshrelay {
namespace {

bool is_digit(char c) { return c >= '0' && c <= '9'; }

int hexval(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

// Split on commas in place. Returns the field count.
size_t split(char *s, char **out, size_t max) {
    size_t n = 0;
    out[n++] = s;
    for (char *p = s; *p && n < max; p++) {
        if (*p == ',') { *p = '\0'; out[n++] = p + 1; }
    }
    return n;
}

// Days since 1970-01-01 from a civil date. Avoids <time.h> so the same code
// runs on the device, where timegm() is not dependable.
uint32_t days_from_civil(int y, int m, int d) {
    y -= m <= 2;
    const int era = (y >= 0 ? y : y - 399) / 400;
    const unsigned yoe = (unsigned)(y - era * 400);
    const unsigned doy = (153u * (unsigned)(m + (m > 2 ? -3 : 9)) + 2u) / 5u + (unsigned)d - 1u;
    const unsigned doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    return (uint32_t)((int64_t)era * 146097 + (int64_t)doe - 719468);
}

}  // namespace

bool nmea_coord_to_e7_checked(const char *field, char hemi, bool is_lon,
                              int32_t *out) {
    if (!field || !*field) return false;
    if (is_lon ? (hemi != 'E' && hemi != 'W') : (hemi != 'N' && hemi != 'S'))
        return false;
    const int deg_digits = is_lon ? 3 : 2;
    int i = 0;
    int32_t deg = 0;
    for (; i < deg_digits; i++) {
        if (!is_digit(field[i])) return false;   // ddmm / dddmm, always padded
        deg = deg * 10 + (field[i] - '0');
    }
    // Minutes, as a float: ddmm.mmmm leaves mm.mmmm here. Only digits and one
    // point: atof would otherwise take "1e999" to infinity, and converting
    // that to an integer below is undefined behaviour (review finding 24).
    int points = 0, digits = 0;
    for (const char *p = field + i; *p; p++) {
        if (*p == '.') { if (++points > 1) return false; }
        else if (is_digit(*p)) { if (++digits > 12) return false; }
        else return false;
    }
    if (!digits) return false;
    const double minutes = atof(field + i);
    if (!(minutes >= 0.0 && minutes < 60.0)) return false;
    double v = (double)deg + minutes / 60.0;
    if (v > (is_lon ? 180.0 : 90.0)) return false;
    if (hemi == 'S' || hemi == 'W') v = -v;
    *out = (int32_t)(v * 1e7 + (v >= 0 ? 0.5 : -0.5));
    return true;
}

int32_t nmea_coord_to_e7(const char *field, char hemi, bool is_lon) {
    int32_t v = 0;
    return nmea_coord_to_e7_checked(field, hemi, is_lon, &v) ? v : 0;
}

// hhmmss[.sss] -> seconds of the day, or false for anything that is not a
// time of day.
static bool parse_tod(const char *f, uint32_t *out) {
    for (int k = 0; k < 6; k++) if (!is_digit(f[k])) return false;
    const int hh = (f[0] - '0') * 10 + (f[1] - '0');
    const int mi = (f[2] - '0') * 10 + (f[3] - '0');
    const int ss = (f[4] - '0') * 10 + (f[5] - '0');
    if (hh > 23 || mi > 59 || ss > 60) return false;   // 60: a leap second
    *out = (uint32_t)(hh * 3600 + mi * 60 + ss);
    return true;
}

void NmeaParser::reset() {
    n_ = 0; in_sentence_ = false;
    sentences_ = 0; bad_checksums_ = 0;
    tod_ = 0; have_tod_ = false; days_ = 0;
    last_gga_[0] = '\0';
    memset(&fix_, 0, sizeof(fix_));
}

void NmeaParser::invalidate_fix() {
    n_ = 0; in_sentence_ = false;
    tod_ = 0; have_tod_ = false; days_ = 0;
    last_gga_[0] = '\0';
    memset(&fix_, 0, sizeof(fix_));
}

bool NmeaParser::feed(char c) {
    if (c == '$') { in_sentence_ = true; n_ = 0; return false; }
    if (!in_sentence_) return false;
    if (c == '\r' || c == '\n') {
        in_sentence_ = false;
        if (!n_) return false;
        buf_[n_] = '\0';
        const bool ok = handle(buf_, n_);
        n_ = 0;
        return ok;
    }
    if (n_ < sizeof(buf_) - 1) buf_[n_++] = c;
    else { in_sentence_ = false; n_ = 0; }   // overlong: drop it
    return false;
}

bool NmeaParser::handle(const char *s, size_t n) {
    // Checksum is the XOR of everything between '$' and '*'.
    const char *star = 0;
    for (size_t i = 0; i < n; i++) if (s[i] == '*') { star = s + i; break; }
    if (!star || (size_t)(star - s) + 2 >= n) return false;
    uint8_t sum = 0;
    for (const char *p = s; p < star; p++) sum ^= (uint8_t)*p;
    const int hi = hexval(star[1]), lo = hexval(star[2]);
    if (hi < 0 || lo < 0) return false;
    if (sum != (uint8_t)((hi << 4) | lo)) { bad_checksums_++; return false; }
    sentences_++;

    char work[128];
    const size_t body = (size_t)(star - s);
    if (body >= sizeof(work)) return false;
    memcpy(work, s, body);
    work[body] = '\0';

    // Talker id is 2 chars (GP, GN, BD, GA...); the sentence type is the next 3.
    if (body < 5) return false;
    const char *type = work + 2;
    if (!strncmp(type, "GGA", 3)) {
        // Keep a verbatim copy BEFORE split() chops it into fields.
        size_t keep = body < sizeof(last_gga_) - 1 ? body : sizeof(last_gga_) - 1;
        memcpy(last_gga_, s, keep);
        last_gga_[keep] = '\0';
        return handle_gga(work);
    }
    if (!strncmp(type, "RMC", 3)) return handle_rmc(work);
    return true;
}

bool NmeaParser::handle_gga(char *s) {
    char *f[16];
    const size_t n = split(s, f, 16);
    if (n < 10) return true;
    // 1 time, 2 lat, 3 N/S, 4 lon, 5 E/W, 6 quality, 7 sats, 8 hdop,
    // 9 alt MSL, 10 units, 11 geoid sep
    if (*f[1] && parse_tod(f[1], &tod_)) have_tod_ = true;
    fix_.quality = (uint8_t)atoi(f[6]);
    fix_.sats = (uint8_t)atoi(f[7]);
    fix_.hdop = (float)atof(f[8]);
    int32_t lat = 0, lon = 0;
    // A garbled coordinate voids the fix rather than becoming 0 on one axis
    // (a marker on the equator or the prime meridian).
    const bool coords_ok = *f[2] && *f[4] &&
        nmea_coord_to_e7_checked(f[2], f[3][0], false, &lat) &&
        nmea_coord_to_e7_checked(f[4], f[5][0], true, &lon);
    if (fix_.quality > 0 && *f[2] && *f[4] && !coords_ok) fix_.quality = 0;
    if (fix_.quality > 0 && coords_ok) {
        fix_.lat_e7 = lat;
        fix_.lon_e7 = lon;
        fix_.msl_m = (float)atof(f[9]);
        fix_.geoid_m = (n > 11) ? (float)atof(f[11]) : 0.0f;
        // CoT wants height above the ELLIPSOID, not mean sea level.
        fix_.hae_m = fix_.msl_m + fix_.geoid_m;
    }
    if (have_tod_ && days_) fix_.epoch = days_ * 86400u + tod_;
    fix_.hae_trustworthy = fix_.sats >= MIN_SATS_FOR_HAE;
    fix_.valid = fix_.quality > 0 && fix_.sats >= MIN_SATS &&
                 fix_.hdop > 0.0f && fix_.hdop <= MAX_HDOP &&
                 fix_.have_date && fix_.epoch != 0;
    return true;
}

bool NmeaParser::handle_rmc(char *s) {
    char *f[16];
    const size_t n = split(s, f, 16);
    if (n < 10) return true;
    // 1 time, 2 status A/V, 3 lat, 4 N/S, 5 lon, 6 E/W, 7 speed, 8 course, 9 date
    const bool active = f[2][0] == 'A';
    if (*f[9] && strlen(f[9]) >= 6) {
        bool digits = true;
        for (int k = 0; k < 6; k++) digits = digits && is_digit(f[9][k]);
        const int dd = (f[9][0] - '0') * 10 + (f[9][1] - '0');
        const int mm = (f[9][2] - '0') * 10 + (f[9][3] - '0');
        const int yy = (f[9][4] - '0') * 10 + (f[9][5] - '0');
        // A date that is not a date is ignored, not converted: the civil-day
        // arithmetic assumes a real month and day.
        if (digits && mm >= 1 && mm <= 12 && dd >= 1 && dd <= 31) {
            days_ = days_from_civil(2000 + yy, mm, dd);
            fix_.have_date = true;
        }
    }
    if (*f[1] && parse_tod(f[1], &tod_)) have_tod_ = true;
    if (have_tod_ && days_) fix_.epoch = days_ * 86400u + tod_;
    // Speed over ground, in KNOTS per NMEA 0183. Some receivers leave the
    // field empty rather than send a zero, so absence has to be
    // distinguishable from standing still -- a caller that read an empty
    // field as 0.0 would call a moving tracker stationary.
    if (*f[7]) {
        const double kn = atof(f[7]);
        // Negative is meaningless and a wild value is a parse that went
        // wrong; 1000 knots is ~514 m/s, well past anything this rides on.
        if (kn >= 0.0 && kn < 1000.0) {
            fix_.speed_mps = (float)(kn * 0.514444);
            fix_.have_speed = true;
        }
    } else {
        fix_.have_speed = false;
    }
    // Both must agree. RMC 'V' means the receiver does not trust the fix even
    // if GGA still reports a quality, which happens while it is losing lock.
    fix_.valid = active && fix_.quality > 0 && fix_.sats >= MIN_SATS &&
                 fix_.hdop > 0.0f && fix_.hdop <= MAX_HDOP &&
                 fix_.have_date && fix_.epoch != 0;
    return true;
}

}  // namespace meshrelay
