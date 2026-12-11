// Which browser origins may open the KISS-over-WebSocket console.
//
// The WebSocket endpoint speaks the Provisioning protocol: whoever holds the
// connection can change the mesh passphrase and the radio settings. Browsers
// let ANY page open a WebSocket to 127.0.0.1 and do not apply CORS to it, so
// without this check a page open in the operator's browser could reprovision
// the native daemon. The browser does always say who is asking, in Origin.
//
// Allowed:
//   - no Origin header at all: not a browser (a script, websocat, ...)
//   - http(s) origins whose host is loopback: 127.0.0.1, localhost, [::1],
//     i.e. the console served from this machine
//   - anything listed in kiss_ws_allowed_origins (comma-separated, compared
//     case-insensitively and exactly). "null" -- what a browser sends for a
//     page opened from disk -- is only allowed if listed there, because a
//     sandboxed iframe on a hostile page sends "null" too.
//
// Header-only and dependency-free so it can be tested on the host.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

namespace ws_origin {

inline char lower(char c) { return (c >= 'A' && c <= 'Z') ? (char)(c - 'A' + 'a') : c; }

inline bool ieq(const char *a, size_t an, const char *b, size_t bn) {
    if (an != bn) return false;
    for (size_t i = 0; i < an; i++)
        if (lower(a[i]) != lower(b[i])) return false;
    return true;
}

inline bool listed(const char *o, size_t n, const char *csv) {
    if (!csv) return false;
    const char *p = csv;
    while (*p) {
        while (*p == ' ' || *p == '\t' || *p == ',') p++;
        const char *start = p;
        while (*p && *p != ',') p++;
        const char *end = p;
        while (end > start && (end[-1] == ' ' || end[-1] == '\t')) end--;
        if (end > start && ieq(o, n, start, (size_t)(end - start))) return true;
    }
    return false;
}

inline bool loopback(const char *o, size_t n) {
    size_t i;
    if (n >= 7 && ieq(o, 7, "http://", 7)) i = 7;
    else if (n >= 8 && ieq(o, 8, "https://", 8)) i = 8;
    else return false;
    const char *host = o + i;
    size_t h;
    if (i < n && o[i] == '[') {                       // [v6]
        const char *close = (const char *)memchr(host, ']', n - i);
        if (!close) return false;
        h = (size_t)(close - host) + 1;
    } else {
        h = 0;
        while (i + h < n && host[h] != ':' && host[h] != '/') h++;
    }
    // Only a port or nothing may follow the host: "localhost.evil.example"
    // and "127.0.0.1@evil" are not loopback.
    const size_t rest = i + h;
    if (rest < n && o[rest] != ':') return false;
    for (size_t k = rest + 1; k < n; k++)
        if (o[k] < '0' || o[k] > '9') return false;
    return ieq(host, h, "127.0.0.1", 9) || ieq(host, h, "localhost", 9) ||
           ieq(host, h, "[::1]", 5);
}

// `origin` is the Origin header's value (not NUL-terminated), or null when
// the request had none.
inline bool allowed(const uint8_t *origin, size_t len, const char *extra_csv) {
    if (!origin) return true;
    const char *o = (const char *)origin;
    return listed(o, len, extra_csv) || loopback(o, len);
}

}  // namespace ws_origin
