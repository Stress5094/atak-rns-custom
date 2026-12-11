// The native daemon's WebSocket origin rule (review finding 6).
#include "WsOrigin.h"   // from $(FW), via -I in the Makefile
#include <cstdio>
#include <cstring>
#include <string>

static int failures = 0, checks = 0;
static void ok(bool c, const char *what) {
    checks++;
    if (!c) { failures++; printf("  FAIL  %s\n", what); }
}
static bool allow(const char *origin, const char *extra = nullptr) {
    return ws_origin::allowed((const uint8_t *)origin, strlen(origin), extra);
}

int main() {
    printf("websocket origin policy\n");
    ok(ws_origin::allowed(nullptr, 0, nullptr), "no Origin (not a browser) is allowed");
    ok(allow("http://127.0.0.1:8000"), "loopback with a port");
    ok(allow("http://localhost"), "localhost");
    ok(allow("HTTPS://LocalHost:443"), "case does not matter");
    ok(allow("http://[::1]:9000"), "IPv6 loopback");

    ok(!allow("https://evil.example"), "another site is refused");
    ok(!allow("http://evil.example:47814"), "a DNS-rebinding page is refused");
    ok(!allow("http://localhost.evil.example"), "a lookalike host is refused");
    ok(!allow("http://127.0.0.1.evil.example"), "a lookalike IP is refused");
    ok(!allow("http://127.0.0.1@evil.example"), "userinfo tricks are refused");
    ok(!allow("http://127.0.0.1:80x"), "a junk port is refused");
    ok(!allow("http://[::1"), "an unterminated v6 host is refused");
    ok(!allow("null"), "null (file:// or a sandboxed iframe) is refused by default");
    ok(!allow(""), "an empty Origin is refused");
    ok(!allow("ws://127.0.0.1"), "only http and https schemes count as loopback");

    ok(allow("null", "null"), "null when the operator lists it");
    ok(allow("https://console.example.org", " null , https://console.example.org "),
       "a listed origin, list trimmed");
    ok(!allow("https://console.example.org.evil", "https://console.example.org"),
       "listing is exact, not a prefix");
    ok(!allow("https://evil.example", ""), "an empty list allows nothing extra");

    printf("\n%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
