# GNSS duty cycling: what was actually wrong

## Correction first

This work started from a claim that turned out to be **wrong**, and the wrong
claim is left standing here because it is the useful part of the story.

The claim was: duty cycling saved far less than predicted (38% powered against
~13%) because cutting `VGNSS_Ctrl` removes the receiver's power entirely,
losing its clock and orbit data, so **every wake is a cold start costing
~65 s**. The AT6558 datasheet supports the mechanism -- with no backup supply
the RTC and backup RAM do stop -- and the arithmetic seemed to agree: ~97 s of
powered time per cycle against a 30 s hold leaves ~65 s unaccounted for.

**Measured, it is not true.** Time-to-first-fix after a power cut on this board
is **~5-7 s**, not ~65 s. A real cold start on this chip is 40 s or more, so
the receiver is plainly *not* cold-starting: the Heltec V4's GNSS connector
evidently keeps the module's backup domain alive across a `VGNSS_Ctrl` cut.

### So where did the 38% come from

`GNSS Powered %` is cumulative since reset, and the sample it came from was
17 minutes long with only 4 sleeps in it. The boot acquisition -- which *is* a
genuine cold start, because nothing was retained because nothing was there to
retain -- dominated that average and it had not converged. Watching the same
figure decay live from 83% to 44% over eight minutes of this run is the same
effect in motion.

The honest version: **duty cycling was already working.** The number was a
transient, and the ~65 s re-acquisition was an artefact of dividing
non-converged counters. The lesson is the one the measurement-discipline rule
already states and this exercise ignored: a cumulative figure is not a rate,
and it must be allowed to converge before it is divided by anything.

## What the change is worth anyway

The investigation was wrong about the cause and still produced the things that
were missing.

### 1. Time-to-first-fix is now measured, not derived

`GnssDuty` times every wake to its first usable fix and hands the figure over
once, and `GnssSleeper` keeps it **per mechanism**. The ~65 s claim could only
ever have been caught by measuring the thing directly, and nothing in this
firmware measured it. Boot acquisition is deliberately excluded: it is a cold
start by definition and would flatter whichever mechanism happened to be set
at power-on.

### 2. The sleep mechanism is now a choice, and the alternatives are verified

| # | mechanism | how | verdict on this board |
|---|---|---|---|
| 0 | **power cut** | `VGNSS_Ctrl` high, rail down | **~5-7 s** to refix. Default. |
| 1 | **standby pin** | GPIO40 low = asleep, high = awake; rail stays up | **works** -- 0 wake failures, module genuinely silent. **~5-6 s**, no advantage. |
| 2 | **`$PCAS12,<sec>`** | NMEA timed standby, auto-wake, max 65535 s | implemented, untested; reported missing on some L76K firmware |
| 3 | **alternate** | interleaves 0 and 1 sleep by sleep | bench only |

**The standby pin works but buys nothing here**, because the mechanism it was
meant to beat is not losing anything. Power cut stays the default, and is
probably the better one for current anyway: the module is off rather than
drawing its ~20 uA standby.

Mode 1 is kept because it is verified working and costs nothing to keep, and
because on a board that does *not* back up the GNSS domain it would be the
right answer. Mode 2 is kept because it is the only option if neither of the
others is wired.

### 3. A mechanism that does not work cannot strand the tracker

If a wake produces no NMEA within `GNSS_SLEEP_WAKE_GRACE_S`, the module did not
come back. The firmware power-cycles to recover -- the one mechanism that
cannot fail -- charges the failure to the mechanism that was in use, and after
two strikes retires it and says so in a metric. A tracker that went dark to
save power has failed at being a tracker.

The sentence COUNT is what is compared, not the fix validity flag: a receiver
that is awake with no fix yet is a working mechanism and must not be scored as
a failure.

### 4. The trap that would have hidden a null result

A standby pin wired to nothing leaves the module running, and the next wake
then reports a ~1 s time-to-first-fix that is **indistinguishable from a
perfect hot start**. `Wake Bytes Waiting` and `Sleeps Not Silent` separate the
two by asking what the UART heard while the receiver was supposed to be
asleep: a receiver that really slept leaves an empty buffer. Both read clean
here, which is what makes "the pin works" a measurement rather than a hope.
(Power-cut sleeps stop the UART, so the figure means nothing for them.)

### Why not GNSS aiding

Injecting time and last-known position after a cold start (CASIC `AID-INI`,
class 0x0B id 0x01) moves a cold start from ~41 s to ~37 s on the one published
measurement -- about 4 s, on three runs of one unit. The large win there (~6 s)
needs a downloaded ephemeris file, which a standalone tracker with no internet
cannot get. Not worth it, and recorded only so nobody re-derives it.

## What actually governs the saving

With re-acquisition cheap, the steady state is just:

```
powered fraction ~= (ttff + hold) / (ttff + hold + off)
```

The hold, not the wake, is now the dominant cost: 30 s of roughly 36 s of
powered time per cycle. **And a stationary tracker spends that hold having
already decided it has nothing to say** -- it reaches maturity at 20 s,
suppresses the position, and then sits powered for the remaining 10 s.

So a suppressed decision now ends the cycle, exactly as a sent position does
(`GnssDuty::note_cycle_done`). A decision not to send is still a decision,
provided the fix was good enough to make it; an **immature** fix is different
and must keep tracking, because it has not earned a verdict on movement yet.
That drops the powered time per cycle from ~36 s to ~26 s:

| off period | powered, hold to expiry | powered, cycle ends on the verdict | worst-case delay on noticing movement |
|---|---|---|---|
| 60 s | ~37% | ~30% | ~66 s |
| 240 s (default) | ~13% | **~10%** | ~246 s |
| 600 s | ~6% | ~4% | ~606 s |

The 20 s floor underneath that is real, not a guess: `MOVE_MIN_HELD_S` is 20 s,
and a tracker that slept sooner could never call a fix mature, so it could
never notice movement at all. Cutting the hold below the maturity threshold
would not be an optimisation, it would be a regression to the false-movement
bug this gate was added to fix.

So **the off period is the only knob that matters**, it is provisioned, and it
trades battery against exactly one thing: how long a parked tracker can be
moving before anyone sees it. Duty cycling itself stays **off** by default for
that reason -- a sleeping receiver cannot see movement start, and that trade
belongs to whoever is looking at the map.

## Measured results

### Phase A -- interleaved A/B, `off = 60 s`, 128 min, 69 wakes

Power-cut and standby-pin sleeps alternating sleep by sleep, so the two are
compared within one run rather than across hours of drifting sky.

| | power cut | standby pin |
|---|---|---|
| time to first fix, mean | **5.74 s** (n=30) | **4.71 s** (n=39) |
| wake failures | 0 | 0 |
| sleeps where the module never went quiet | n/a | **14 of 39 (36%)** |

0 acquire timeouts, 0 recoveries.

**Neither mechanism cold-starts**, which is the headline: a cold start on this
chip is 40 s+. And the standby pin's apparent 1 s advantage is not real --
`Sleeps Not Silent` says **36% of its sleeps did not happen at all**, and a
wake from a module that never slept returns a fix immediately. So the pin is
both no faster and unreliable. Power cut stays the default on both counts.

### Phase A2 -- `$PCAS12`, `off = 60 s`, 24 min, 16 wakes

| | `$PCAS12` |
|---|---|
| time to first fix, mean | 0.92 s (n=16) |
| sleeps where the module never went quiet | **16 of 16 (100%)** |

**`$PCAS12` does nothing on this module.** Every single wake found the UART
buffer saturated at 256 bytes -- the ESP32's RX buffer cap, i.e. the receiver
had been talking the whole time. The 0.92 s "time to first fix" is exactly the
artefact `Wake Bytes Waiting` was added to catch: without it this would have
been written up as the best mechanism of the three. It matches the third-party
report that `$PCAS12` is absent from some L76K firmware. The mode stays in the
code because it costs nothing and is correct on hardware that implements it;
it must not be used here.

### The defect Phase A exposed

Phase A converged to **51% powered** where the arithmetic says ~37%, and the
reason is in the same data: **`Moving = True` in 30 of 128 samples (23%)**,
on a tracker sitting still on a desk.

`moving()` is what (correctly) stops the duty cycler sleeping, so every false
positive pins the receiver on and spends the battery this feature exists to
save. Phase A2 is the control: with `$PCAS12` failing to sleep the module, the
receiver tracked continuously, every fix was a continuation of one converged
solution, and `Moving` read False for all 25 samples. **The scatter is between
independently acquired fixes, not within a tracked one.**

The fix-maturity gate added earlier (`sats >= 7 && held >= 20 s`) reduced this
but did not remove it, because it makes each fix individually good without
making two fixes minutes apart comparable at 25 m.

### The first attempt was wrong: a wider threshold (RETIRED)

The first fix raised the threshold to 75 m whenever duty cycling was on. It
worked -- 0 false positives in 64 samples -- and it was still the wrong answer.
**75 m is a dead zone a tracker could walk most of**, and movement onset is the
one update this system exists not to delay. It bought battery with the thing
the tracker is for.

The real defect was never the number. It was that **one flag, measured by
differencing two positions, drove both the report trigger and the GNSS sleep
inhibit.** Those want opposite properties: the report wants sensitivity (a
false positive costs one frame), the sleep inhibit wants to be unfoolable (a
false positive costs the battery). No single threshold serves both.

Meshtastic confirms the architecture rather than the number: its
`broadcast_smart_minimum_distance` (default 100 m) only triggers *extra*
position sends and "complements broadcast interval (doesn't override that
setting)". GPS power there is a separate, purely time-based concern
(`gps_mode`, `gps_update_interval`). **It never couples the two**, so jitter on
a parked Meshtastic node costs one frame and can never pin the GPS on.

### The actual fix: a second SIGNAL, not a second threshold

Ground speed, from RMC field 7, which the receiver derives from Doppler rather
than by differencing positions -- so it carries none of the position scatter.
Standard practice for stationary detection, and the field was already being
parsed past and discarded.

| | |
|---|---|
| reporting threshold | back to **25 m** -- dead zone gone |
| report onset | fires on **speed OR 25 m** -- motion is detected with no distance to accumulate |
| GNSS sleep inhibit | **speed only**, with the old distance flag kept as fallback for a module that does not report speed |

A scatter-triggered report now costs one frame, rate-limited to one per 60 s
slot. Scatter can no longer touch the battery, because position error produces
no Doppler.

### The speed threshold had to be measured too, and it bit twice

- On continuously tracked fixes, parked: **0 mm/s over 727 fixes.**
- On **freshly woken** fixes: up to **1013 mm/s** one run, **550** the next --
  a just-acquired fix has an unsettled velocity solution as well as an
  unsettled position. So speed is read only from a MATURE fix, the same gate
  the distance test uses. Read at the first fix it would have been *worse*
  than what it replaced.
- On mature fixes: **0 mm/s across 46 samples and 11 wakes** -- and then
  **345 mm/s** on the next boot. So the mature floor is **not reliably zero**
  either, and 345 against a 500 threshold is a 1.45x margin, which is not a
  margin.

Raising the threshold would walk back toward a dead zone (a slow walk is only
~1400 mm/s), so instead the tracker requires **two consecutive over-threshold
fixes** (`SPEED_VOTES_NEEDED`). Receiver noise is independent between fixes so
a spike rarely repeats; real motion persists by definition. Cost: ~1 s of onset
latency at 1 Hz, against the ~18 s the distance test used to cost.

`Max Speed Votes` is the check: **1 means no noise spike ever repeated and two
votes is ample; 2 means the quorum or the threshold is too low.**

**STATUS: running, NOT yet validated.** The floor has been seen at 0 and at
345, so neither is trusted as a worst case, and everything so far is good sky
(12-16 satellites) on a desk. Poor sky and tree cover are untested.

### Phase B vs C -- the production setting, before and after the fix

Both at `off = 240 s`, power cut, same tracker, stationary.

| | **B: before** | **C: after** |
|---|---|---|
| `Moving` on a parked tracker | **True in 5 of 42 samples** | **False in 38 of 38** |
| `GNSS Powered %` (converged) | **23%** | **8%** |
| time to first fix, mean | 3.65 s (n=18) | 0.99 s (n=17) |
| acquire timeouts / recoveries | 0 / 0 | 0 / 0 |
| powered per cycle | ~63 s | ~21 s |

**~2.9x less GNSS-on time**, and the false movement is gone.

### What is and is not attributable

- **The `Moving` result is attributable to the threshold.** Nothing else in
  Phase C touches movement detection, and 5/42 -> 0/38 is the whole effect.
- **The powered-time drop has three contributors and this run cannot separate
  them**: no false movement (which previously pinned the receiver on for whole
  cycles), the cycle now ending at maturity (~20 s rather than a 30 s hold),
  and a time to first fix that measured 3.65 s in B and 0.99 s in C. That last
  difference has no cause in the change -- nothing in it touches acquisition --
  so it is most likely sky conditions between 02:53-04:15 and 04:21-05:36.
- **B and C are a two-cell BLOCK comparison, not an interleaved one.** They ran
  back to back rather than alternating, so drifting sky is confounded with the
  change. Phase A was interleaved because it compared mechanisms; this pair
  could not be, because the change is a firmware build. Trust the mechanism and
  the size of the effect, not the precision of the numbers.

### `Max Move Seen m` never justified the 75 m threshold

It reads **0** after 18 cycles, and that is a limitation of the metric rather
than a measurement of the scatter. `max_move_m_` is updated inside `commit()`,
which runs only when a position actually goes out -- 9 times here -- and only
computes a displacement when the fix is mature, so an immature heartbeat send
skips it entirely. It has had almost no opportunity to record anything.

**So the 75 m figure was never derived, only chosen** -- which is part of why
it is now retired in favour of a signal that does not need a wide threshold at
all. Kept here because the metric itself is still the right way to price any
distance threshold, and because `Max Move Seen m` read 7 m and then 6 m once
fixed, i.e. the scatter is usually small with an occasional long tail -- which
is exactly the shape that defeats a single threshold.

**The fix:** track the maximum in `decide()`, which is where the comparison
actually happens on every cycle, with `max_move_m_` made `mutable` so the
method can stay `const`. A maximum is idempotent, so being called on every
loop pass with the same fix is harmless -- unlike a counter, which is the trap
that made `Positions Suppressed` read 24,823,552 once already.

## Final state

The bench node is left **duty cycling at `off = 240 s`** with power-cut sleeps,
a 25 m reporting threshold, and speed-based sleep inhibition.
The compile-time default remains **off**: a sleeping receiver still cannot see
movement start, and that trade belongs to whoever is looking at the map. One
command turns it off:

    provision.py --port /dev/ttyACM0 set 'Mesh Relay/GNSS Duty Cycle=false' --commit
