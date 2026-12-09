// A millisecond clock that does not wrap.
//
// Arduino's millis() is 32 bits and wraps after 49.7 days. The module's
// clock used to be millis() / 1000.0, so at the wrap "now" jumped back to
// zero: every "now - last >= interval" test went negative and stayed there,
// beacons stopped, neighbours never expired, and a GNSS receiver asleep at
// that moment was never woken (review finding 4). This extends millis() to 64
// bits by counting wraps. It must be fed at least once per 49.7 days, which a
// main loop does thousands of times a second.
#pragma once
#include <stdint.h>

namespace meshrelay {

class WrapClock {
 public:
    WrapClock() : last_(0), high_(0) {}
    // Feed the current 32-bit reading; get the 64-bit one.
    uint64_t extend(uint32_t now_ms) {
        if (now_ms < last_) high_ += (uint64_t)1 << 32;
        last_ = now_ms;
        return high_ + now_ms;
    }
 private:
    uint32_t last_;
    uint64_t high_;
};

// A double-seconds time as the 32-bit millisecond stamp the duplicate cache
// keeps. Wraps modulo 2^32 on purpose (the cache compares by unsigned
// difference); going through uint64_t keeps the conversion defined past 49.7
// days, where a direct (uint32_t) cast of the double is undefined behaviour.
inline uint32_t ms32(double now_s) {
    if (now_s <= 0.0) return 0;
    return (uint32_t)(uint64_t)(now_s * 1000.0);
}

}  // namespace meshrelay
