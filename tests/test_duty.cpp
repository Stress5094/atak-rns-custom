// GNSS duty-cycling, and the report-slot accounting the transmit policy uses.
#include "../src/gnss_duty.h"
#include "../src/gnss_sleep.h"
#include "../src/tx_policy.h"
#include "../src/nmea.h"
#include <cstdio>
#include <cstring>
#include <string>

using namespace meshrelay;
static int failures = 0, checks = 0;
static void ok(bool c, const char *what, const std::string &d = "") {
    checks++;
    if (!c) { failures++; printf("  FAIL  %s%s%s\n", what, d.empty()?"":" -- ", d.c_str()); }
}
static void feed(NmeaParser &p, const char *s) { while (*s) p.feed(*s++); }

static void test_disabled_stays_powered() {
    printf("disabled -- the receiver never goes off\n");
    GnssDuty d;
    d.configure(false, 10.0, 20.0, 1.0);
    d.reset(0.0);
    ok(d.powered(), "powered at reset");
    // Well past every timeout, with and without a fix. The acquire timeout
    // must NOT fire when duty-cycling is off: it is a timed state, and a
    // version that let it expire slept a receiver meant to stay up.
    for (int i = 1; i <= 200; i++) d.update(i * 5.0, i > 10, false);
    ok(d.powered(), "still powered after 1000 s");
    ok(d.state() == GNSS_ON_HOLD, "holds once it has a fix");
    ok(d.sleeps() == 0, "never slept");
    ok(d.powered_percent() == 100, "100% powered",
       std::to_string(d.powered_percent()));
}

static void test_stationary_cycle() {
    printf("stationary -- acquire, hold, sleep, wake\n");
    GnssDuty d;
    d.configure(true, 100.0, 90.0, 10.0);
    d.reset(0.0);
    ok(d.state() == GNSS_ON_ACQUIRE, "starts acquiring");

    // No fix yet: stays up, well inside the acquire timeout.
    d.update(30.0, false, false);
    ok(d.state() == GNSS_ON_ACQUIRE, "still acquiring at 30 s");

    // Fix arrives -> hold.
    bool changed = d.update(40.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "holds on first valid fix");
    ok(!changed, "hold is still powered, so no power change");

    // Hold expires at +10 s -> off, and the caller is told.
    d.update(45.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "holds for the full hold window");
    changed = d.update(50.0, true, false);
    ok(d.state() == GNSS_OFF, "sleeps when the hold expires");
    ok(changed, "power change reported so the caller can cut the pin");
    ok(d.sleeps() == 1, "one sleep counted");

    // Off for the full off period, then back to acquire.
    d.update(140.0, false, false);
    ok(d.state() == GNSS_OFF, "still off before the off period elapses");
    changed = d.update(150.0, false, false);
    ok(d.state() == GNSS_ON_ACQUIRE, "wakes after the off period");
    ok(changed, "power change reported on wake");
}

static void test_acquire_timeout() {
    printf("no fix coming -- give up rather than burn the battery\n");
    GnssDuty d;
    d.configure(true, 100.0, 30.0, 10.0);
    d.reset(0.0);
    d.update(29.0, false, false);
    ok(d.state() == GNSS_ON_ACQUIRE, "still trying at 29 s");
    d.update(30.0, false, false);
    ok(d.state() == GNSS_OFF, "gives up at the acquire timeout");
    ok(d.acquire_timeouts() == 1, "timeout counted separately from a normal sleep");
    ok(d.sleeps() == 1, "and counted as a sleep too");
}

static void test_moving_never_sleeps() {
    printf("moving -- never blind, and wakes immediately if it was asleep\n");
    GnssDuty d;
    d.configure(true, 100.0, 90.0, 1.0);
    d.reset(0.0);
    // Sit still long enough to be asleep.
    d.update(1.0, true, false);
    d.update(5.0, true, false);
    ok(d.state() == GNSS_OFF, "asleep while still");
    // Movement is reported while asleep: wake at once.
    bool changed = d.update(6.0, false, true);
    ok(d.state() == GNSS_ON_ACQUIRE, "wakes the instant it is known to move");
    ok(changed, "power change reported");
    // And now it must stay up no matter how long, hold window or not.
    for (int i = 1; i <= 100; i++) d.update(6.0 + i * 5.0, true, true);
    ok(d.powered(), "stays powered for as long as it is moving");
    ok(d.state() == GNSS_ON_HOLD, "holding a fix while moving");
}

static void test_note_report_sleeps() {
    printf("a report went out -- this cycle is done\n");
    GnssDuty d;
    d.configure(true, 60.0, 90.0, 300.0);   // long hold; the report is the cue
    d.reset(0.0);
    d.update(10.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "holding");
    d.note_report(11.0);
    ok(d.state() == GNSS_OFF, "sleeps as soon as the position is away");
    ok(d.sleeps() == 1, "counted");
    // note_report while already asleep must not double-count or wake it.
    d.note_report(12.0);
    ok(d.state() == GNSS_OFF, "still off");
    ok(d.sleeps() == 1, "no double count from a stale report");
}

static void test_powered_fraction() {
    printf("measured powered time, not an assumed duty\n");
    GnssDuty d;
    d.configure(true, 90.0, 90.0, 0.0);
    d.reset(0.0);
    // Fix at 10 s, hold 0 so it sleeps at once, 90 s off, repeat.
    double t = 0.0;
    for (int cycle = 0; cycle < 10; cycle++) {
        for (int i = 0; i < 10; i++) { t += 1.0; d.update(t, i >= 9, false); }
        for (int i = 0; i < 90; i++) { t += 1.0; d.update(t, false, false); }
    }
    const uint32_t pct = d.powered_percent();
    // 10 s powered in every 100 s. Allow a point either side for where the
    // state change lands inside a one-second step.
    ok(pct >= 9 && pct <= 12, "about 10% powered", std::to_string(pct));
    ok(d.sleeps() == 10, "ten cycles", std::to_string(d.sleeps()));
}

static void test_configure_guards() {
    printf("provisioned values are guarded, not trusted\n");
    GnssDuty d;
    d.configure(true, 0.0, 0.0, -5.0);
    d.reset(0.0);
    // A zero hold means "sleep as soon as there is a fix", which costs one
    // extra loop pass: the fix is seen in one call, the expired hold in the
    // next. Microseconds apart, and asserted so a refactor cannot turn it
    // into a state the receiver never leaves.
    d.update(1.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "fix seen");
    d.update(1.0, true, false);
    ok(d.state() == GNSS_OFF, "slept on the next pass (hold floored at 0)");
    // A zero off period would make the receiver oscillate on the power pin,
    // so configure() floors it above zero.
    d.update(1.5, false, false);
    ok(d.state() == GNSS_OFF, "off period floored above zero, so not instant");
    d.update(2.5, false, false);
    ok(d.state() == GNSS_ON_ACQUIRE, "wakes after the floored off period");
}

static void test_stale_fix_is_dropped() {
    printf("waking must not report where the tracker used to be\n");
    NmeaParser p;
    // Copied from test_position's known-good pair rather than invented: a
    // hand-written NMEA checksum has been wrong twice on this bench, and the
    // parser is right to reject it, so the test fails for the wrong reason.
    feed(p, "$GNRMC,004625.000,A,5128.3900,N,00008.7000,W,0.0,0.0,231126,,,A,V*13\r\n");
    feed(p, "$GNGGA,004625.000,5128.3900,N,00008.7000,W,1,07,4.1,350.3,M,-30.1,M,,*76\r\n");
    const bool was_valid = p.fix().valid;
    const uint32_t sentences = p.sentences();
    ok(was_valid, "a fix was parsed");
    p.invalidate_fix();
    ok(!p.fix().valid, "fix dropped on wake");
    ok(p.fix().lat_e7 == 0 && p.fix().lon_e7 == 0, "and the coordinates with it");
    // The counters are the only evidence the receiver is wired up at all, so
    // invalidate_fix must not be reset() in disguise.
    ok(p.sentences() == sentences, "sentence count kept",
       std::to_string(p.sentences()));
}

static void test_suppressed_counts_slots() {
    printf("suppressed reports, counted as slots rather than as loop passes\n");
    TxPolicy tx;
    tx.reset();
    const int32_t lat = 514779000, lon = -15000;
    // First fix goes out.
    ok(tx.decide(lat, lon, 1000.0) == TX_FIRST_FIX, "first fix sends");
    tx.commit(lat, lon, 1000.0);
    ok(tx.sent() == 1, "one sent");

    // Now the real shape: decide() runs on every fix, ~1 Hz from the receiver
    // and far faster from the loop. Ten thousand suppressed calls inside one
    // slot must count ONCE, not ten thousand times -- the bug that made a
    // node report 24,823,552 suppressed positions.
    for (int i = 0; i < 10000; i++) {
        const double t = 1000.5 + i * 0.001;
        ok(tx.decide(lat, lon, t) == TX_SUPPRESSED, i ? "" : "suppressed while still");
        checks--;                       // only the first of those is a check
        tx.note_suppressed(t);
    }
    checks++;
    ok(tx.suppressed() == 0, "the slot the send consumed is not also suppressed",
       std::to_string(tx.suppressed()));

    // One slot later, one count.
    tx.note_suppressed(1061.0);
    ok(tx.suppressed() == 1, "one slot, one count", std::to_string(tx.suppressed()));
    for (int i = 0; i < 500; i++) tx.note_suppressed(1061.0 + i * 0.01);
    ok(tx.suppressed() == 1, "still one inside the same slot",
       std::to_string(tx.suppressed()));
    tx.note_suppressed(1122.0);
    ok(tx.suppressed() == 2, "next slot counts", std::to_string(tx.suppressed()));

    // sent + suppressed should track the number of elapsed slots, which is
    // what makes the pair usable as an airtime ratio.
    ok(tx.sent() + tx.suppressed() == 3, "slots partition the timeline",
       std::to_string(tx.sent() + tx.suppressed()));
}

static void test_immature_fix_cannot_claim_movement() {
    printf("a just-acquired fix may report, but may never claim movement\n");
    TxPolicy tx;
    tx.reset();
    const int32_t lat = 514779000, lon = -15000;
    tx.commit(lat, lon, 1000.0);                 // a settled starting point

    // ~55 m away: comfortably past TX_MIN_DISTANCE_M, which is what
    // post-reacquisition scatter managed on a desk on 2026-11-22.
    const int32_t lat2 = lat + 5000;

    // Immature: this must NOT read as movement. It is still inside the
    // heartbeat window, so nothing is due at all.
    ok(tx.decide(lat2, lon, 1010.0, /*fix_mature=*/false) == TX_SUPPRESSED,
       "immature displacement is scatter, not onset");
    // ...and once the heartbeat is due it reports as a HEARTBEAT, so the
    // marker still refreshes. Being wrong about movement must not make the
    // tracker invisible.
    ok(tx.decide(lat2, lon, 1400.0, false) == TX_HEARTBEAT,
       "immature fix still heartbeats");

    // Committing an immature fix must not set the moving flag -- moving() is
    // what stops the duty cycler sleeping, so one bad comparison would pin
    // the receiver on and cost the whole saving.
    tx.commit(lat2, lon, 1400.0, false);
    ok(!tx.moving(), "immature commit leaves moving() false");

    // The same displacement from a MATURE fix is onset, immediately.
    TxPolicy ty;
    ty.reset();
    ty.commit(lat, lon, 1000.0);
    ok(ty.decide(lat2, lon, 1010.0, true) == TX_ONSET,
       "mature displacement is onset, and not rate-limited");
    ty.commit(lat2, lon, 1010.0, true);
    ok(ty.moving(), "mature commit sets moving()");
}

static void test_held_s() {
    printf("how long the present fix has been held\n");
    GnssDuty d;
    d.configure(true, 100.0, 90.0, GNSS_HOLD_S);
    d.reset(0.0);
    ok(d.held_s(5.0) == 0.0, "nothing held while still acquiring");
    d.update(10.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "holding");
    ok(d.held_s(10.0) == 0.0, "zero at the instant the fix arrives");
    ok(d.held_s(30.0) == 20.0, "counts up while held",
       std::to_string(d.held_s(30.0)));
    // The hold window must be long enough for a fix to become mature at all,
    // or duty cycling could never report movement again.
    ok(GNSS_HOLD_S >= 20.0, "hold window leaves room for maturity",
       std::to_string(GNSS_HOLD_S));
    // Asleep: nothing is held, so nothing can be called mature.
    while (d.state() != GNSS_OFF) d.update(45.0, true, false);
    ok(d.held_s(50.0) == 0.0, "nothing held while asleep");
}

// ---------------------------------------------------------------------------
// Time-to-first-fix measurement. The 65 s re-acquisition that motivated the
// whole sleep-mechanism change was ARITHMETIC -- derived from sleeps and
// powered time. These cover the code that turns it into an observation.
// ---------------------------------------------------------------------------
static void test_ttff_measured_on_wake() {
    printf("ttff -- measured from wake to first usable fix\n");
    GnssDuty d;
    d.configure(true, 100.0, 90.0, 10.0);
    d.reset(0.0);
    double t = 0.0;

    // Boot acquisition is NOT timed: it is a cold start by definition and
    // would flatter whichever mechanism happened to be set at power-on.
    d.update(1.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "boot fix holds");
    ok(!d.take_ttff(&t), "boot acquisition is not reported as a ttff");

    // Hold expires -> sleep.
    d.update(12.0, true, false);
    ok(d.state() == GNSS_OFF, "slept after hold");

    // Off period expires -> wake. Now it is being timed.
    d.update(113.0, false, false);
    ok(d.state() == GNSS_ON_ACQUIRE, "woke");
    ok(d.measuring_ttff(), "timing the wake");
    ok(!d.take_ttff(&t), "nothing to collect until a fix arrives");

    // Fix arrives 7 s after the wake.
    d.update(120.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "holds the new fix");
    ok(d.take_ttff(&t), "ttff available");
    ok(t > 6.99 && t < 7.01, "ttff is 7 s", std::to_string(t));
    // One-shot: a value read twice would be counted twice by the caller.
    ok(!d.take_ttff(&t), "ttff is handed over exactly once");
}

static void test_ttff_not_manufactured() {
    printf("ttff -- never invented for a hold that was not a wake\n");
    // Disabled: continuously powered, enters HOLD on its first fix. That is
    // not a duty-cycle wake and must not produce a measurement.
    GnssDuty d;
    d.configure(false, 100.0, 90.0, 10.0);
    d.reset(0.0);
    double t = -1.0;
    d.update(5.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "disabled receiver holds");
    ok(!d.take_ttff(&t), "no ttff when duty cycling is off");

    // Moving forces a wake and a hold. The wake IS a real wake, so that one
    // does count -- but a hold entered while moving without having slept
    // must not.
    GnssDuty m;
    m.configure(true, 100.0, 90.0, 10.0);
    m.reset(0.0);
    m.update(1.0, true, false);
    m.update(12.0, true, false);           // sleeps
    ok(m.state() == GNSS_OFF, "slept");
    m.update(20.0, false, true);           // moving wakes it early
    ok(m.state() == GNSS_ON_ACQUIRE, "moving woke it");
    ok(m.measuring_ttff(), "a wake is a wake however it was triggered");
    m.update(23.0, true, true);
    ok(m.take_ttff(&t), "ttff recorded for a movement wake");
    ok(t > 2.99 && t < 3.01, "ttff is 3 s", std::to_string(t));
}

static void test_ttff_abandoned_on_sleep() {
    printf("ttff -- a wake that never found a fix reports nothing\n");
    GnssDuty d;
    d.configure(true, 100.0, 20.0, 10.0);
    d.reset(0.0);
    double t = -1.0;
    d.update(1.0, true, false);
    d.update(12.0, true, false);                 // sleep
    d.update(113.0, false, false);                // wake
    ok(d.measuring_ttff(), "timing");
    // Acquire times out without ever seeing a fix.
    d.update(134.0, false, false);
    ok(d.state() == GNSS_OFF, "gave up and slept");
    ok(!d.measuring_ttff(), "stopped timing");
    ok(!d.take_ttff(&t), "a failed acquisition is not a ttff");
    // And the next wake's measurement must not include the sleep.
    d.update(235.0, false, false);
    d.update(240.0, true, false);
    ok(d.take_ttff(&t), "next wake measured");
    ok(t > 4.99 && t < 5.01, "ttff is 5 s, not 5+sleep",
       std::to_string(t));

    // abandon_ttff() does the same explicitly, for the recovery path.
    d.update(251.0, true, false);                 // sleep (hold expired)
    d.update(352.0, false, false);                // wake
    ok(d.measuring_ttff(), "timing again");
    d.abandon_ttff();
    ok(!d.measuring_ttff(), "abandoned");
    d.update(355.0, true, false);
    ok(!d.take_ttff(&t), "abandoned wake reports nothing");
}

// ---------------------------------------------------------------------------
// GnssSleeper: which mechanism, and retiring the ones that do not work.
// ---------------------------------------------------------------------------
static void test_sleeper_picks_configured_mode() {
    printf("sleeper -- uses the mechanism it was told to\n");
    GnssSleeper s;
    s.configure(GNSS_SLEEP_STANDBY_PIN);
    ok(s.mode() == GNSS_SLEEP_STANDBY_PIN, "mode set");
    ok(s.pick() == GNSS_SLEEP_STANDBY_PIN, "picks standby pin");
    ok(s.in_use() == GNSS_SLEEP_STANDBY_PIN, "in_use follows pick");

    GnssSleeper c;
    c.configure(GNSS_SLEEP_POWER_CUT);
    ok(c.pick() == GNSS_SLEEP_POWER_CUT, "picks power cut");
}

static void test_sleeper_alternates() {
    printf("sleeper -- alternate interleaves, it does not block\n");
    GnssSleeper s;
    s.configure(GNSS_SLEEP_ALTERNATE);
    // Sky conditions drift over hours. Blocking the two mechanisms into
    // first-half / second-half would confound the comparison with the
    // weather, so they must alternate sleep by sleep.
    GnssSleepMode seq[6];
    for (int i = 0; i < 6; i++) seq[i] = s.pick();
    ok(seq[0] == GNSS_SLEEP_POWER_CUT, "first is power cut");
    ok(seq[1] == GNSS_SLEEP_STANDBY_PIN, "second is standby pin");
    ok(seq[2] == GNSS_SLEEP_POWER_CUT, "third is power cut");
    ok(seq[3] == GNSS_SLEEP_STANDBY_PIN, "fourth is standby pin");
    ok(seq[4] == GNSS_SLEEP_POWER_CUT, "fifth is power cut");
    ok(seq[5] == GNSS_SLEEP_STANDBY_PIN, "sixth is standby pin");
}

static void test_sleeper_wake_failure_detection() {
    printf("sleeper -- silence after a wake is a failure, a fix is not\n");
    GnssSleeper s;
    s.configure(GNSS_SLEEP_STANDBY_PIN);
    s.pick();
    s.set_wake_sentences(100);
    s.note_wake(10.0);
    // Within the grace period, silence is not yet a verdict.
    ok(!s.wake_failed(11.0, 100), "silence inside the grace period is ok");
    ok(!s.wake_failed(10.0 + GNSS_SLEEP_WAKE_GRACE_S - 0.1, 100),
       "still ok just before the grace period ends");
    // Past it, with no new sentence, the module did not come back.
    ok(s.wake_failed(10.0 + GNSS_SLEEP_WAKE_GRACE_S, 100),
       "silence past the grace period is a failure");
    // A single new sentence proves it is running, whatever the fix says.
    // This is why the sentence COUNT is compared and not a validity flag:
    // a receiver that is awake but has no fix yet is a success for the
    // mechanism and a failure for nothing.
    ok(!s.wake_failed(100.0, 101), "one sentence clears it");

    // No wake in progress -> nothing to fail.
    GnssSleeper idle;
    idle.configure(GNSS_SLEEP_STANDBY_PIN);
    ok(!idle.wake_failed(1000.0, 0), "no pending wake cannot fail");
}

static void test_sleeper_demotes_after_failures() {
    printf("sleeper -- a mechanism that does not work is retired\n");
    GnssSleeper s;
    s.configure(GNSS_SLEEP_STANDBY_PIN);
    ok(s.pick() == GNSS_SLEEP_STANDBY_PIN, "tries standby pin");
    s.note_failure();
    ok(!s.demoted(GNSS_SLEEP_STANDBY_PIN),
       "one failure is not enough -- could be a bad fix attempt");
    ok(s.pick() == GNSS_SLEEP_STANDBY_PIN, "tries again");
    s.note_failure();
    ok(s.demoted(GNSS_SLEEP_STANDBY_PIN),
       "twice means it is not wired up");
    // And from then on it falls back to the mechanism that cannot fail.
    ok(s.pick() == GNSS_SLEEP_POWER_CUT, "falls back to power cut");
    ok(s.pick() == GNSS_SLEEP_POWER_CUT, "stays fallen back");
    ok(s.recoveries() == 2, "both failures counted as recoveries",
       std::to_string(s.recoveries()));
    ok(s.stats(GNSS_SLEEP_STANDBY_PIN).failures == 2, "failures recorded");

    // Power cut can never be demoted: there is nothing behind it.
    GnssSleeper c;
    c.configure(GNSS_SLEEP_POWER_CUT);
    for (int i = 0; i < 10; i++) { c.pick(); c.note_failure(); }
    ok(!c.demoted(GNSS_SLEEP_POWER_CUT), "power cut is never demoted");
    ok(c.pick() == GNSS_SLEEP_POWER_CUT, "still picked");
    ok(c.recoveries() == 0, "its failures are not recoveries",
       std::to_string(c.recoveries()));

    // Alternate must skip a demoted mechanism rather than keep burning
    // battery on it.
    GnssSleeper a;
    a.configure(GNSS_SLEEP_ALTERNATE);
    a.pick();                       // power cut
    a.pick(); a.note_failure();     // standby pin, fails
    a.pick();                       // power cut
    a.pick(); a.note_failure();     // standby pin, fails again -> demoted
    ok(a.demoted(GNSS_SLEEP_STANDBY_PIN), "demoted under alternate");
    ok(a.pick() == GNSS_SLEEP_POWER_CUT, "alternate stops trying it");
    ok(a.pick() == GNSS_SLEEP_POWER_CUT, "and keeps not trying it");
}

static void test_sleeper_stats_are_per_mechanism() {
    printf("sleeper -- statistics kept per mechanism, never pooled\n");
    GnssSleeper s;
    s.configure(GNSS_SLEEP_ALTERNATE);
    // The whole point of the change is that the mechanisms differ. An average
    // across both would hide exactly the effect being measured.
    s.pick(); s.note_fix(60.0);     // power cut: cold start
    s.pick(); s.note_fix(2.0);      // standby pin: hot start
    s.pick(); s.note_fix(70.0);     // power cut
    s.pick(); s.note_fix(3.0);      // standby pin

    const GnssTtffStats &cut = s.stats(GNSS_SLEEP_POWER_CUT);
    const GnssTtffStats &pin = s.stats(GNSS_SLEEP_STANDBY_PIN);
    ok(cut.fixes == 2, "two power-cut fixes");
    ok(pin.fixes == 2, "two standby-pin fixes");
    ok(cut.min_s > 59.9 && cut.min_s < 60.1, "power cut min 60");
    ok(cut.max_s > 69.9 && cut.max_s < 70.1, "power cut max 70");
    ok(cut.mean_s() > 64.9 && cut.mean_s() < 65.1, "power cut mean 65",
       std::to_string(cut.mean_s()));
    ok(pin.mean_s() > 2.49 && pin.mean_s() < 2.51, "standby pin mean 2.5",
       std::to_string(pin.mean_s()));
    ok(pin.last_s > 2.99 && pin.last_s < 3.01, "standby pin last 3");
    ok(cut.mean_s() > pin.mean_s() * 10.0,
       "the difference the change exists to produce is visible");

    GnssSleeper e;
    e.configure(GNSS_SLEEP_POWER_CUT);
    ok(e.stats(GNSS_SLEEP_POWER_CUT).mean_s() == 0.0,
       "mean of no samples is 0, not a division by zero");
    ok(e.stats(GNSS_SLEEP_POWER_CUT).fixes == 0, "no fixes yet");
}

static void test_sleeper_recovery_is_attributed_to_power_cut() {
    printf("sleeper -- a recovery power cycle is not charged to the pin twice\n");
    GnssSleeper s;
    s.configure(GNSS_SLEEP_STANDBY_PIN);
    s.pick();
    s.set_wake_sentences(50);
    s.note_wake(0.0);
    ok(s.wake_failed(GNSS_SLEEP_WAKE_GRACE_S, 50), "the pin wake failed");
    s.note_failure();
    ok(s.stats(GNSS_SLEEP_STANDBY_PIN).failures == 1, "charged to the pin");

    // The caller power-cycles. If THAT also fails, the module is broken --
    // which is not evidence about the pin, so it must not take the pin to
    // its second strike and demote it on one event.
    s.note_recovery_wake(10.0, 50);
    ok(s.in_use() == GNSS_SLEEP_POWER_CUT, "the recovery wake is a power cut");
    ok(s.wake_failed(10.0 + GNSS_SLEEP_WAKE_GRACE_S, 50),
       "and it can fail too");
    s.note_failure();
    ok(s.stats(GNSS_SLEEP_STANDBY_PIN).failures == 1,
       "the pin was not charged again",
       std::to_string(s.stats(GNSS_SLEEP_STANDBY_PIN).failures));
    ok(s.stats(GNSS_SLEEP_POWER_CUT).failures == 1,
       "the power cut was charged instead");
    ok(!s.demoted(GNSS_SLEEP_STANDBY_PIN),
       "one real pin failure does not demote it");

    // A recovery that works records a fix against power cut, not the pin.
    GnssSleeper t;
    t.configure(GNSS_SLEEP_STANDBY_PIN);
    t.pick();
    t.note_wake(0.0);
    t.note_failure();
    t.note_recovery_wake(10.0, 0);
    t.note_fix(61.0);
    ok(t.stats(GNSS_SLEEP_POWER_CUT).fixes == 1,
       "recovery fix counted as a power cut");
    ok(t.stats(GNSS_SLEEP_STANDBY_PIN).fixes == 0,
       "and not as a standby-pin fix");
}

static void test_sleeper_configure_resets() {
    printf("sleeper -- reconfiguring clears stale verdicts\n");
    GnssSleeper s;
    s.configure(GNSS_SLEEP_STANDBY_PIN);
    s.pick(); s.note_failure();
    s.pick(); s.note_failure();
    ok(s.demoted(GNSS_SLEEP_STANDBY_PIN), "demoted");
    // An operator changing the setting is entitled to a fresh trial: the
    // demotion was a verdict on the old configuration, and the hardware may
    // have been reconnected since.
    s.configure(GNSS_SLEEP_STANDBY_PIN);
    ok(!s.demoted(GNSS_SLEEP_STANDBY_PIN), "demotion cleared");
    ok(s.stats(GNSS_SLEEP_STANDBY_PIN).failures == 0, "stats cleared");
    ok(s.recoveries() == 0, "recoveries cleared");
    ok(s.pick() == GNSS_SLEEP_STANDBY_PIN, "tries it again");
}

static void test_cycle_done_on_suppression() {
    printf("a suppressed decision ends the cycle too\n");
    // With re-acquisition measured at ~6 s, the HOLD became the dominant cost
    // of duty cycling: 30 s of roughly 36 s powered per cycle. A stationary
    // tracker spends that hold having already decided it has nothing to say.
    GnssDuty d;
    d.configure(true, 100.0, 90.0, 30.0);
    d.reset(0.0);
    d.update(1.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "holding a fix");

    // 21 s in: mature (held_s >= 20) and suppressed. The cycle is over.
    d.update(22.0, true, false);
    ok(d.state() == GNSS_ON_HOLD, "still holding at 21 s -- hold is 30 s");
    ok(d.held_s(22.0) > 20.9 && d.held_s(22.0) < 21.1, "held 21 s",
       std::to_string(d.held_s(22.0)));
    d.note_cycle_done(22.0);
    ok(d.state() == GNSS_OFF, "sleeps as soon as the verdict is in");
    ok(d.sleeps() == 1, "counted as a sleep");

    // And the off period is measured from THAT moment, not from hold expiry.
    d.update(121.0, false, false);
    ok(d.state() == GNSS_OFF, "still off 99 s later (off is 100 s)");
    d.update(123.0, false, false);
    ok(d.state() == GNSS_ON_ACQUIRE, "wakes 101 s after the verdict");
}

static void test_cycle_done_ignored_without_a_fix() {
    printf("a cycle cannot be finished by a receiver with nothing to say\n");
    GnssDuty d;
    d.configure(true, 100.0, 90.0, 30.0);
    d.reset(0.0);
    // Acquiring, no fix yet. An immature or absent fix has earned no verdict,
    // so this must not sleep the receiver -- that is the difference between
    // "decided not to send" and "could not tell".
    ok(d.state() == GNSS_ON_ACQUIRE, "acquiring");
    d.note_cycle_done(5.0);
    ok(d.state() == GNSS_ON_ACQUIRE, "ignored while acquiring");
    ok(d.sleeps() == 0, "no sleep");

    // Already off: nothing to end.
    d.update(10.0, true, false);
    d.note_cycle_done(11.0);
    ok(d.state() == GNSS_OFF, "slept from hold");
    const uint32_t n = d.sleeps();
    d.note_cycle_done(12.0);
    ok(d.sleeps() == n, "cannot sleep twice for one cycle",
       std::to_string(d.sleeps()));

    // And with duty cycling off it is a no-op: a receiver meant to stay up
    // must not be slept by a report.
    GnssDuty off;
    off.configure(false, 100.0, 90.0, 30.0);
    off.reset(0.0);
    off.update(1.0, true, false);
    off.note_cycle_done(2.0);
    ok(off.powered(), "disabled receiver stays powered");
    ok(off.sleeps() == 0, "and never sleeps");
}

static void test_note_report_still_works() {
    printf("note_report keeps working -- it is the same event\n");
    GnssDuty d;
    d.configure(true, 100.0, 90.0, 30.0);
    d.reset(0.0);
    d.update(1.0, true, false);
    d.note_report(5.0);
    ok(d.state() == GNSS_OFF, "a sent position still ends the cycle");
    ok(d.sleeps() == 1, "counted once");
}

// ---------------------------------------------------------------------------
// The movement threshold has to match the quality of the comparison.
// Synthetic coordinates throughout (Greenwich), never bench positions.
// ---------------------------------------------------------------------------
static void test_sleep_threshold_rejects_scatter() {
    printf("movement -- the threshold is configurable and respected\n");
    // ~0.0111 m per 1e-7 degree of latitude, so 3600 units is ~40 m.
    //
    // NOTE ON WHAT THIS NO LONGER CLAIMS: a 75 m threshold was briefly used
    // for duty-cycled nodes. That is retired -- it bought battery with a dead
    // zone a tracker could walk most of. This now only checks that the
    // threshold is honoured when set, which the API still needs to do.
    const int32_t lat0 = 0, lon0 = 0;
    const int32_t lat40 = 3600;

    TxPolicy tracked;
    tracked.reset();
    ok(tracked.min_distance_m() > 24.9 && tracked.min_distance_m() < 25.1,
       "default is the tracked-receiver threshold",
       std::to_string(tracked.min_distance_m()));
    tracked.commit(lat0, lon0, 0.0, true);
    tracked.commit(lat40, lon0, 100.0, true);
    ok(tracked.moving(), "~40 m IS movement for a tracked receiver");

    TxPolicy duty;
    duty.reset();
    duty.set_min_distance_m(75.0);
    ok(duty.min_distance_m() > 74.9 && duty.min_distance_m() < 75.1,
       "raised threshold in force", std::to_string(duty.min_distance_m()));
    duty.commit(lat0, lon0, 0.0, true);
    duty.commit(lat40, lon0, 100.0, true);
    ok(!duty.moving(), "~40 m is scatter for a duty-cycled one");

    // And a real move still registers at the wider threshold: ~133 m.
    duty.commit(12000, lon0, 200.0, true);
    ok(duty.moving(), "a genuine move still registers");

    // decide() must agree with commit(): the two read the same threshold, or
    // the node would report positions it does not consider movement.
    TxPolicy d2;
    d2.reset();
    d2.set_min_distance_m(75.0);
    d2.commit(lat0, lon0, 0.0, true);
    ok(d2.decide(lat40, lon0, 1.0, true) != TX_ONSET,
       "decide() does not call scatter an onset");
    ok(d2.decide(12000, lon0, 1.0, true) == TX_ONSET,
       "decide() does call a real move an onset");
}

static void test_max_move_is_recorded_before_the_threshold() {
    printf("movement -- the scatter is measured, not assumed\n");
    // This figure is the evidence for the threshold. It has to record what
    // the threshold is being asked to REJECT, so it is taken before the
    // comparison, not after.
    TxPolicy p;
    p.reset();
    p.set_min_distance_m(75.0);
    ok(p.max_move_m() == 0, "nothing seen yet");
    p.commit(0, 0, 0.0, true);
    p.commit(3600, 0, 100.0, true);        // ~40 m, below the threshold
    ok(!p.moving(), "rejected as scatter");
    ok(p.max_move_m() >= 39 && p.max_move_m() <= 41,
       "but still recorded, ~40 m", std::to_string(p.max_move_m()));
    // A smaller later move must not lower the maximum.
    p.commit(3610, 0, 200.0, true);
    ok(p.max_move_m() >= 39 && p.max_move_m() <= 41, "maximum is a maximum",
       std::to_string(p.max_move_m()));
    // An immature fix contributes nothing: it has earned no verdict.
    p.commit(50000, 0, 300.0, false);
    ok(p.max_move_m() >= 39 && p.max_move_m() <= 41,
       "an immature fix is not evidence", std::to_string(p.max_move_m()));
    // An implausible jump is excluded, same rule as the movement test.
    p.commit(0, 1700000000, 400.0, true);
    ok(p.max_move_m() < 100000, "an implausible jump is not recorded",
       std::to_string(p.max_move_m()));
}

static void test_max_move_tracked_by_decide() {
    printf("movement -- scatter is recorded where the comparison happens\n");
    // The metric read 0 after 18 real cycles because commit() only runs when
    // a position goes out, and skips the distance for an immature heartbeat.
    // decide() runs every cycle, so that is where it has to be recorded.
    TxPolicy p;
    p.reset();
    p.set_min_distance_m(75.0);
    p.commit(0, 0, 0.0, true);
    ok(p.max_move_m() == 0, "nothing judged yet");

    // A decision alone -- no commit, nothing sent -- must record it.
    (void)p.decide(3600, 0, 10.0, true);           // ~40 m
    ok(p.max_move_m() >= 39 && p.max_move_m() <= 41,
       "decide() recorded ~40 m without a commit",
       std::to_string(p.max_move_m()));

    // Idempotent: decide() runs thousands of times per second on the same
    // fix, and a maximum must not drift the way a counter would.
    for (int i = 0; i < 10000; i++) (void)p.decide(3600, 0, 10.0, true);
    ok(p.max_move_m() >= 39 && p.max_move_m() <= 41,
       "10,000 calls on one fix leave it unchanged",
       std::to_string(p.max_move_m()));

    // An immature fix still contributes nothing: it has earned no verdict.
    (void)p.decide(50000, 0, 20.0, false);
    ok(p.max_move_m() <= 41, "an immature fix is not evidence",
       std::to_string(p.max_move_m()));
    // Nor does an implausible jump.
    (void)p.decide(0, 1700000000, 30.0, true);
    ok(p.max_move_m() < 100000, "an implausible jump is not recorded");
}

static void test_min_distance_guarded_and_reset() {
    printf("movement -- the threshold is guarded, and reset restores it\n");
    TxPolicy p;
    p.reset();
    p.set_min_distance_m(0.0);
    ok(p.min_distance_m() >= 1.0,
       "zero is floored -- it would make every fix a move",
       std::to_string(p.min_distance_m()));
    p.set_min_distance_m(-5.0);
    ok(p.min_distance_m() >= 1.0, "negative is floored");
    p.set_min_distance_m(75.0);
    p.reset();
    ok(p.min_distance_m() > 24.9 && p.min_distance_m() < 25.1,
       "reset() restores the default, so set_min_distance_m must follow it",
       std::to_string(p.min_distance_m()));
    ok(p.max_move_m() == 0, "reset() clears the observed maximum");
}

// ---------------------------------------------------------------------------
// Ground speed as the movement signal. This is what removes the dead zone:
// "am I moving" stops being a question about accumulated distance.
// ---------------------------------------------------------------------------
static void test_speed_triggers_onset_with_no_distance() {
    printf("speed -- onset fires on motion, not on distance travelled\n");
    TxPolicy p;
    p.reset();
    p.commit(0, 0, 0.0, true);

    // Standing on the spot: the tracker has gone nowhere, so the distance
    // test says nothing. Speed says it is moving, and onset is the one
    // update this policy exists not to delay.
    ok(p.decide(0, 0, 1.0, true, true) == TX_ONSET,
       "moving with zero displacement is still an onset");
    // Without the speed signal the same fix is silent until the heartbeat.
    ok(p.decide(0, 0, 1.0, true, false) == TX_SUPPRESSED,
       "and without it, nothing is reported yet");

    // 18 s of walking is ~25 m: that is how long the dead zone used to be at
    // 25 m, and ~55 s at 75 m. Speed removes the wait entirely.
    ok(p.decide(2250, 0, 1.0, true, true) == TX_ONSET,
       "still an onset part-way through the old dead zone");
}

static void test_speed_sustains_and_rate_limits() {
    printf("speed -- a moving tracker is rate-limited, not re-announced\n");
    TxPolicy p;
    p.reset();
    p.commit(0, 0, 0.0, true);
    ok(p.decide(0, 0, 1.0, true, true) == TX_ONSET, "onset");
    // Committing with the speed signal marks it moving, so the NEXT report is
    // capped rather than treated as a fresh onset -- otherwise a walking
    // tracker would send an un-rate-limited onset on every fix.
    p.commit(0, 0, 1.0, true, true);
    ok(p.moving(), "speed sets the moving flag");
    ok(p.decide(0, 0, 2.0, true, true) == TX_SUPPRESSED,
       "a tracker already moving is capped");
    ok(p.decide(0, 0, 1.0 + TX_MOVING_INTERVAL_S, true, true) == TX_MOVING,
       "and reports again when the cap lifts");

    // Stopping clears it, so the next departure is an onset again.
    p.commit(0, 0, 100.0, true, false);
    ok(!p.moving(), "stopping clears the moving flag");
    ok(p.decide(0, 0, 101.0, true, true) == TX_ONSET, "next departure is an onset");
}

static void test_speed_still_needs_a_mature_fix() {
    printf("speed -- an immature fix cannot claim motion either\n");
    // A freshly woken fix has an unsettled VELOCITY solution as well as an
    // unsettled position: measured up to 1013 mm/s on a parked tracker,
    // against ~1400 for walking. So the maturity gate applies to speed too,
    // or this signal would be worse than the one it replaces.
    TxPolicy p;
    p.reset();
    p.commit(0, 0, 0.0, true);
    ok(p.decide(0, 0, 1.0, false, true) != TX_ONSET,
       "immature + moving is not an onset");
    p.commit(0, 0, 1.0, false, true);
    ok(!p.moving(), "and cannot set the moving flag");
}

static void test_speed_or_distance() {
    printf("speed -- either signal will do, so a slow creep is still caught\n");
    TxPolicy p;
    p.reset();
    p.commit(0, 0, 0.0, true);
    // Below the speed threshold the caller passes false, but a creep that
    // ends up 40 m away must still be reported: that is why the two are OR'd
    // rather than the distance test being replaced.
    ok(p.decide(3600, 0, 1.0, true, false) == TX_ONSET,
       "a slow creep past the distance threshold is still an onset");
    p.commit(3600, 0, 1.0, true, false);
    ok(p.moving(), "distance alone still sets moving");
}

int main() {
    test_immature_fix_cannot_claim_movement();
    test_held_s();
    test_disabled_stays_powered();
    test_stationary_cycle();
    test_acquire_timeout();
    test_moving_never_sleeps();
    test_note_report_sleeps();
    test_powered_fraction();
    test_configure_guards();
    test_stale_fix_is_dropped();
    test_suppressed_counts_slots();
    test_ttff_measured_on_wake();
    test_ttff_not_manufactured();
    test_ttff_abandoned_on_sleep();
    test_sleeper_picks_configured_mode();
    test_sleeper_alternates();
    test_sleeper_wake_failure_detection();
    test_sleeper_demotes_after_failures();
    test_sleeper_stats_are_per_mechanism();
    test_sleeper_recovery_is_attributed_to_power_cut();
    test_sleeper_configure_resets();
    test_cycle_done_on_suppression();
    test_cycle_done_ignored_without_a_fix();
    test_note_report_still_works();
    test_sleep_threshold_rejects_scatter();
    test_max_move_is_recorded_before_the_threshold();
    test_max_move_tracked_by_decide();
    test_speed_triggers_onset_with_no_distance();
    test_speed_sustains_and_rate_limits();
    test_speed_still_needs_a_mature_fix();
    test_speed_or_distance();
    test_min_distance_guarded_and_reset();
    printf("\n%d checks, %d failures\n", checks, failures);
    return failures ? 1 : 0;
}
