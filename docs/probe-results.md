# YD7010 capability probe — hardware results

- Command station: YaMoRC YD7010, XpressNet **4.0**, command station id **0x12** (Z21 family)
- Port: `/dev/cu.usbmodem7010A00011943` (LI-USB `FF FE` framing required)
- Decoder: ZIMO MS450P22, address 3. **On the main track** for the R1 / POM section; moved
  to the **programming track** for the R2 / R4 service-mode section below.
- Run: 2026-08-04; power-state section added 2026-08-05

> **Added 2026-10-14.** The port name above is the macOS bench's. The same station on Linux
> enumerates the same three CDC functions under different numbers, and one failure was found
> there that has no macOS counterpart — see "Linux enumerates the same three CDC functions under
> different numbers" and "The first exchange after a fresh usbipd attach answers 61 80" at the end
> of this file. Nothing above is withdrawn.

## Settled

| Question | Answer | Evidence |
| --- | --- | --- |
| Port map | `…41` LocoNet (silent), `…43` XpressNet, `…45` YD.Control telemetry | passive listen |
| Port map on Linux | `-if00` LocoNet, `-if02` XpressNet, `-if04` telemetry — the same three functions | `/dev/serial/by-id` + dmesg + handshake, 2026-10-14 |
| macOS acceptance port shape | `/dev/cu.usbmodem…1` / `…3` / `…5`, confirmed by a live handshake rather than inferred from this file | M4 acceptance, 3 passed, 2026-11-10 |
| Telemetry stream cadence | one 7-byte `YD.Q:V\r` every **15.3084 s**, reproduced on a second kernel; the banner is no part of the stream but is still emitted | 300 s raw listen macOS + nine runs Linux, 2026-11-10 |
| Identity | XpressNet 4.0, id `0x12` | `63 21 40 12` |
| R5 — single function `E4 F8` | **works** | `E4 F8 00 03 40` accepted, headlight lit |
| Function groups 4 and 5 (F13–F28) | **work** | `E4 23` / `E4 28` accepted |
| Speed step mode | **128** | ident byte `0000 B100` |
| F13–F28 state readable | **yes**, `E3 09` → `E3 52 D1 D2` | closes the blind-clear side effect |
| Start mode | **automatic** — locos resume last speed on power-up | status bit 2 |
| Status byte bits 0 and 1 | **swapped vs Lenz** — bit 0 emergency stop, bit 1 emergency off | `62 22 05` after `80 80` |
| Service mode, all three encodings | **work** — direct, Z21 and extended | doctor D5/D6/D7, 2026-08-06 |
| Service mode with the track **unpowered** | **works** — the read needs no track power | 4 reads of CV8, 2026-08-06 |
| Decoder identity | ZIMO **MS**: `CV1=3 CV7=5 CV8=145 CV250=6 CV28=3 CV29=14` | doctor D9, 2026-08-06 |
| Decoder firmware | **5.15** — `CV7=5` main, `CV65=15` sub-version | service read, 2026-08-06 |
| RailCom **in the decoder** | **enabled** — `CV29` bit 3 set, `CV28=3` | doctor D8, 2026-08-06 |
| Broadcasts | `61 00`, `61 01`, `81 00` arrive **unsolicited**, three times each | `Station.events()`, 2026-08-06 |
| `80 80` **before** energising | does **nothing** — the loco resumes exactly as without it | 2026-08-09, control vs test |
| `80 80` **after** energising | **holds** the layout; caught the loco before it moved at steps 15 and 80 | 2026-08-09 |
| Emergency stop and the refresh buffer | **holds, never clears** — releasing resumes the stored speed | 2026-08-09, `loco_info` still read 80 |
| Decoder acceleration | **several seconds** to reach step 80 — why a 0.5 s window showed no motion | 2026-08-09, watched |
| `in_use_by_other` | set once **any** device has driven the loco, including an earlier railctl run | 2026-08-09, loco 3 vs loco 5 |

The speed step question was one of the five left open in the design. It is answered:
this locomotive runs 128 steps.

## Status byte: bits 0 and 1 are the reverse of the Lenz spec — SETTLED 2026-08-05

The `62 22 S` status byte does not follow Lenz XpressNet 2.1.7 on this station. Measured with
the locomotive on the rollers and the owner reading the front-panel Track Out LED, whose three
states the YD7010 manual defines: green steady = voltage on, green **flashing** = emergency stop
*"(track voltage ON)"*, red steady = voltage off.

| sent | reply | bit set | LED | track voltage |
| --- | --- | --- | --- | --- |
| `21 81` | `62 22 04` | none | green steady | **on** |
| `80 80` | `62 22 05` | bit 0 | green **flashing** | **on** |
| `21 80` | `62 22 06` | bit 1 | red | **off** |
| `80 80` then `21 80` | `62 22 07` | both | red | off |

The state after plugging the USB in is **not a constant**. An earlier note here implied `62 22 07`
was the power-up value; measured on 2026-08-06, the station comes back in whatever state it was
left in — unplugged at `62 22 06`, it reappeared at `62 22 06`. The earlier `0x07` was a latched
emergency stop from before the disconnection, not a power-up default.

So **bit 0 is emergency stop and bit 1 is emergency off** — the order the German 23151 manual
gives, not the one in Lenz 2.1.7.

### Why the earlier runs could not have caught it

The two states this bench sits in almost all the time are `0x04` and `0x07`. Neither
distinguishes the orders: `0x04` has neither bit and `0x07` has both. Only a state with exactly
one of them decides, and the way to reach one on purpose is `80 80` — which the Lenz spec itself
makes decisive, because 2.2.4 states *"The DCC track power remains switched on"*. The command
whose effect the spec pins down is the one worth sending when two documents disagree.

### What it broke

`track_power` was `not emergency_off`, so `0x06` read as **powered**. Consequences:

- `power_off()` cut the voltage and then always raised `TrackPowerError`. The command worked;
  the check did not.
- Doctor D3 would have read a dead track as "already on", skipped the power-up, and run D4 (POM
  read) and D10 (address band) on an unpowered track — and the doctor is what writes
  `capabilities.json`.

Three M5 acceptance runs missed it because the test only called `power_off()` when it found the
power already off. It found it on, took the "leave as found" branch, and the power-off path had
never executed on hardware. The test now calls it unconditionally and restores the found state
afterwards.

### What another implementation does

JMRI decodes this byte in the **Lenz order** — `java/src/jmri/jmrix/lenz/XNetPowerManager.java`
reads bit 0 as emergency off and bit 1 as emergency stop — with no per-station override anywhere.
On this hardware that inverts both states: at `62 22 06`, where the red LED says the track is
dead, JMRI would report `IDLE`, its state meaning "track power is ON, but all locomotives are
stopped"; at `62 22 05`, where the track is live, it would report `OFF`.

That is not evidence against the measurement — JMRI follows the same specification we followed,
and nothing suggests anyone has run it against a YD7010. It is worth recording for the opposite
reason: a reader who checks our claim against the best-known open implementation will find it
disagrees, and should know that was checked rather than missed.

**An absent override is not an absent mechanism — checked 2026-11-11.** JMRI's `lenz/` package
holds fourteen subdirectories: three are station-specific (`hornbyelite`, `ztc640` with its own
packetizer, `lzv200`), seven are interface adapters (`li100`, `li100f`, `li101`, `liusb`,
`liusbethernet`, `liusbserver`, `xntcp`) and four are shared infrastructure. There is an
established place to encode a station's departures from the Lenz specification, and JMRI uses it
when a station departs.

The SHAPE of that mechanism matters more here than its size.
`lenz/hornbyelite/HornbyEliteCommandStation.java` extends `LenzCommandStation` and overrides
exactly one method — `isOpsModePossible()`. That is a CAPABILITY override on the command-station
class, which is the same kind of statement as this document's POM-read verdict and its status-bit
order: one station answers differently from the specification, and the difference is expressed by
subclassing the station rather than by editing the protocol. Hornby's Elite goes further than the
one method, replacing the programmer, throttle, throttle manager, turnout, turnout manager and
connection memo — eight `Elite*` classes in a directory of eleven.

Neither the YD7010 nor its predecessor the Digikeijs DR5000 has any of this. `grep -ri yamorc`
returns nothing, and the DR5000 appears exactly once, as a javadoc example of a station without
turnout feedback (`lenz/xnetsimulator/XNetSimulatorAdapter.java:543`). Both greps ran over a
checkout sparse to `java/src/jmri/jmrix`, which is where every connection implementation lives;
nothing outside that path was read, and these are negative results, so the scope is part of the
claim. Neither station needs a connection type of its own, because both emulate LocoNet,
XpressNet and Z21 — JMRI would drive this one through the generic Lenz package — so this
establishes that nobody encoded a deviation for this hardware family, NOT that JMRI cannot talk
to it. Our bit order is a deviation that would require exactly the `isOpsModePossible()` move to
express.

### The order is now a measured capability, not a constant

Issue #13. The reading above is still the reading, and it is still the DEFAULT the tool applies
when nothing has measured the attached station (`xbus/dialect.py`, `DEFAULT_STATUS_BIT_ORDER =
LENZ_23151`). What changed is that it is no longer a claim about XpressNet: the two documented
orders are named data, `capabilities.status_bit_order` records which one a station was measured
to use, and **`railctl doctor --measure-status-bits` (check D13) is the instrument** - it repeats
the experiment above, one `80 80` and one status read, and records the order whose emergency-stop
bit moved.

D13 is opt-in because the experiment holds the whole layout and then releases it, and the release
is when a locomotive with a stored speed starts moving (run 5, 2026-08-09). It also refuses to
measure unless the track is live with neither disputed bit already set, because a bit that was
already set is a bit the stop cannot be credited with. `null` in the capabilities file means
nobody ran it - never that the station uses the default.

#### The tool reproduces the hand measurement - ACCEPTANCE PASSED 2026-08-20

Run at the bench with the main track empty and the locomotive on the programming track, from
`0x04` (live, nothing held). `tests/hardware/test_issue13_acceptance.py`, two stages, both passed.

Stage 1, a plain `railctl doctor --no-programming-track`: D13 `skip`, `status_bit_order` stays
`null`, and the layout block reads `hold_applied: false, held: false, must_leave_held: false` -
the run did not touch the layout, and "nobody asked" is recorded as `null` rather than as the
default.

Stage 2, the same run with `--measure-status-bits`:

    62 22 04   before, live and released
    80 80      the hold
    62 22 05   after - bit 0 went from clear to set
    21 81      the release
    62 22 04   confirmed clear again

`status_bit_order: "lenz_23151"`, `hold_applied: true`, `held: false`, `must_leave_held: false`.
Bit 0 is emergency stop and bit 1 is emergency off, which is what 2026-08-05 established by hand
against the LED - now established by the tool, on its own, in 22 seconds including both gates.

The whole point of the exercise: this is the same answer arrived at through an instrument rather
than through a constant in the source. A station that answered `lenz_spec` here would be a finding
about that station, not a bug in the default.

##### The LED was checked separately, because D13 is too fast to watch

D13's held window is the gap between `80 80` and `21 81` - tens of milliseconds; the whole stage-2
run measured 73 ms end to end. Nobody can see a front-panel LED change and change back inside that,
so asking an operator to watch it DURING the check asks for an observation that cannot be made.

It was taken from a persistent hold instead, the same way 2026-08-05 did it, using the same
telegram the check sends (`railctl stop` with no address and `station.emergency_stop(address=None)`
are one path):

    62 22 04   live, released      Track Out GREEN STEADY
    80 80      hold, and leave it
    62 22 05   held                Track Out GREEN FLASHING - observed 2026-08-20
    21 81      release
    62 22 04   released again      Track Out GREEN STEADY

Green flashing is the load-bearing half. It says the track still has voltage while the layout is
held, which is what Lenz XpressNet 2.2.4 claims and what makes the bit that moved the EMERGENCY
STOP bit. Red there would have meant the voltage dropped, the moved bit was emergency OFF, and the
conclusion - and `DEFAULT_STATUS_BIT_ORDER` - were backwards. The status byte alone cannot tell
those two apart; only the LED can, which is why this observation is recorded and not assumed.

### Second finding from the same run

`21 80` and `21 81` are both answered with the generic ack `01 04 05`, never `61 00` / `61 01`.
Those arrive as unsolicited broadcasts instead. The fast path in `Station._settle_power` therefore
never fires here, and both calls always pay `power_settle` plus a status round trip.

## Session of 2026-08-06 — what the bench added

Run through `Station` and `doctor`, not through the M1 probe script, so this is the first time
most of these paths reached real hardware.

### RailCom is enabled in the decoder — the missing piece is the detector

D8 read `CV29 = 14`, so bit 3 is set, and `CV28 = 3`, a valid channel selection. The decoder is
configured for RailCom and always was. This removes the last competing explanation for the silent
POM read: it is not decoder configuration, and it is not the decoder being asleep. It is that
nothing receives what the decoder transmits, exactly as the standards reading predicted.

Consequence for the code: the doctor's silence note ends with "Fix RailCom on the decoder and
re-run the doctor", which now sends the user to the one place that is already correct.

### POM read: silence is the rule, with one unexplained exception

28 controlled POM reads in this session, all silent, each costing **6.7 s** — three internal
attempts. That figure is the concrete cost behind the plan's "AUTO would retry POM for several
seconds forever"; it was assumed until now.

One doctor run returned `61 13` (no acknowledgement) instead. Four hypotheses were tested and all
four failed to reproduce it:

| hypothesis | attempts | result |
| --- | --- | --- |
| intermittent / random | 15 | silence |
| first read after the track is energised (1 s gap) | 6 | silence |
| cold decoder start (30 s with the track dark) | 4 | silence |
| freshly re-seated wheels after lifting the locomotive | 3 | silence |

It is recorded as a single observation with no explanation. Do not repair this gap with a story:
three explanations were proposed during the session and the measurement refuted each one.

What it does settle is the design question. `pom_read = false` from silence is well supported for
this hardware — but one contrary observation exists, so it is not certain, which is precisely what
`pom_read_provenance = "silence"` is for.

### The telemetry stream is not an instrument for track power

Interface 5 carries a `TV` field that looks like track voltage. Sampled with the track live
(`62 22 04`) and dead (`62 22 06`), it read **15.1 V in both**, alongside `TC 0mA` for a decoder
that is demonstrably drawing current and answering. Whatever `TV` measures, it is not the state of
the track output.

Recorded because the negative result is the useful part: anyone who sees `TV` in the output will
try this, and issue #13 needs an instrument independent of the status byte. This is not one.

Re-measured later the same day, with the toggle done under observation rather than between two
runs: `TV` held **15.1 V** across `power_off` → `power_on` → `power_off`, and `TC` held `0 mA`.
Same verdict, now with the transition itself watched. A second disqualifier surfaced: the `[CS0]`
line arrives about **once every 5 s**, so even a `TV` that did track the output would step over a
service-mode window of ~2 s more often than it landed in one.

**A multimeter on the main track supersedes the LED** as the independent instrument — see
"Service mode neither needs track power nor disturbs it" below for the validation and the
settings that matter.

### The programming-track output latches off after an overload, and nothing reports it

Driving a locomotive on the programming track knocks that output offline until the load is
physically removed. No status bit, no telemetry field and no front-panel LED shows it. Established
by a controlled sequence with one variable, reproduced three times.

```
baseline           service read CV8 = 145, repeatedly
drive step 30      sent to the locomotive ON the programming track
                   (first occurrence: it moved for ~1 s and stopped by itself)
after              service read -> 61 13, three times in a row
```

What the station said while the fault was present: status byte `62 22 04` — **identical** to before,
telemetry `TC 0mA TV 15.1V` — identical, green Track Out LED steady, red LED off. Every indicator
we have describes the **main** output; there is none for the programming output.

### How it was pinned down

The decisive step was realising the decoder had no power at all, rather than a broken
acknowledgement:

1. Cutting main track power for 3 s and then 15 s did **not** clear the fault.
2. With the fault present, `function_set(3, 0, True)` produced **no light**, though the same
   locomotive had been driven from this output minutes earlier — so operating commands do reach it
   normally, and now nothing did.
3. The locomotive was lifted and put back, with **no command sent**. The light came on by itself,
   because the station still held `F0 = true` and the decoder finally had power to act on it.
4. Service reads worked again immediately: `CV8 = 145`.

Removing the load is what clears it. That is the behaviour a current-limited programming output is
designed to have — it refuses to keep driving into what looks like a fault — and it is invisible to
every channel this tool can read.

Stated precisely: removing the load **is** a way out, and cutting main track power is **not**. Both
were tested. What was not tested is whether anything else clears it — a full power cycle of the
command station itself, or some vendor command outside XpressNet. So read this as "the one recovery
we found", not "the only one that exists". The internal mechanism holding the latch is likewise not
established; what is established is the behaviour and which of the two interventions works.

### What this rules out

**Not a decoder state.** ZIMO's own figures settle it: stay-alive discharge is 1.2 s to 3.1 s at
75 mA (MS manual, technical data), so the decoder was fully unpowered long before the 15 s test
ended and would have restarted. And a decoder holding a latched motor cut-out would still light its
functions; this one lit nothing.

**Not contact resistance.** The locomotive was not touched between the working read and the failing
one. An earlier reading of this session blamed contact, on the grounds that lifting the locomotive
fixed it — but lifting removes the load as well, and the load is what matters.

### Why it matters here

This is what `doctor --power-on` walked into. With the station in automatic start mode and a stored
speed for the address, D3 energised the track, the locomotive drove on the programming track, the
programming output latched off, and every service-mode check then failed and would have been
recorded as "this station cannot do service mode". See #14 — the movement is the trigger, but the
latched output is the mechanism, and it explains why the run could not be rescued by retrying.

### Faults found in this tool, not in the station

- The doctor can start a locomotive moving, including on the programming track, where it then
  fails its own service-mode measurements (#14).
- Nothing the doctor measures is persisted, so a later process finds every encoding "unknown" and
  is told to run the doctor (#15).
- ~~`CvOutOfRangeError` is raised when no encoding has been probed, naming the wrong cause (#16).~~
  Fixed: that case now raises `ServiceEncodingUnknownError` (code `service_encoding_unknown`; exit
  18 when this was measured, exit 9 since 0.3.0), which names a state the
  operator clears by probing rather than a CV number they would have to retype.

### Confirmed by watching the locomotive

`80 80` sent to a locomotive running at step 30 stopped the wheels **instantly**, with the green
Track Out LED flashing throughout — the manual's "emergency stop has been triggered (track voltage
ON)". The status byte read `62 22 05` for ten seconds. This was predicted before the panel was
read, not explained afterwards, and it is the fifth independent confirmation of the bit order.

In the same moment `loco_info` reported `speed=30, emergency_stopped=False` for a locomotive that
was standing still under a global emergency stop. The per-locomotive view does not reflect the
station-wide state.

## Service mode needs no track power — SETTLED 2026-08-06

`doctor.py` refuses to run D5–D8 unless the main track is powered, and the comment on that gate
gives two reasons: that entering service mode cuts main power, and that leaving it re-energises
the main track even when the operator never authorised power. Neither had ever been measured;
both were reasoning written into a comment and then read back out as fact.

The two halves now stand on different footing, and the difference matters:

- **Settled.** A service-mode read works with the main track unpowered. Positive, reproduced,
  and independent of any instrument — the CV value came back.
- **Strongly supported, not settled.** Service mode does not disturb the main track. This is a
  negative established by a person watching a meter, so it can only rule out disturbances longer
  than that meter resolves. See the limits below.

### The instrument, validated first

A multimeter across the main track rails, on **AC volts**. Validated against a transition whose
state the station reports, before being used to judge anything:

| Station reports | Meter |
| --- | --- |
| `track_power=False` | **0.6 V** |
| `track_power=True` | **16 V** |

Three settings decide whether it answers or misleads:

- **AC, never DC.** DCC is a symmetric bipolar square wave, so its mean is about zero. On DC the
  meter reads ~0 V whether the track is live or dead — a confident wrong answer.
- **Never the current range.** An ammeter across the rails is a short.
- **Presence/absence only.** DCC runs at 5–8 kHz and a typical meter is calibrated for a 50 Hz
  sine, so the number is not the track voltage. The 16 V against 0.6 V is what carries meaning.

**What the validation does and does not buy.** It establishes that this meter separates the two
states the station was commanded into, which is all a presence detector has to do. It assumes
nothing about the status byte being right — the byte is the thing under suspicion elsewhere in
this file — because both readings were taken while the station was told what to do, not asked.
Its temporal resolution was **not characterised**: a handheld meter typically refreshes a few
times a second, so a disturbance shorter than that is invisible to it and stays `unknown` here.

### What was measured

| Question | Result | Evidence |
| --- | --- | --- |
| Does a service read work with the main track unpowered? | **Yes** | `CV8=145`, 4 reads out of 4 |
| Does service mode cut a powered main track, for the duration of a read? | **No** | 13 operations watching the meter, then 3 more listening for relays; 16 V throughout both |
| Does leaving service mode energise an unpowered main track? | **No** | 16 V never appeared in any of the 4 reads |
| Does a relay switch during service mode? | **Yes, twice per read** | 6 audible clicks for 3 reads, in both power states |

**Method, because it decides what the negatives are worth.** The exit window was widened for the
last two questions: `service_exit_settle` was raised from its default 0.10 s to 1.5 s, so the gap
between resume-operations and the power-off that follows it was 15 times longer than in normal
operation. No telegram was added or removed. This makes the test **more** sensitive, not less —
a station that was going to energise the track had far longer to show it — but the default
0.10 s case was never watched directly, and a pulse confined to that shorter window remains
untested.

The two power-on runs asked the operator for different things: the first for the meter, the
second mainly for relay clicks with the meter reported alongside. Both reported 16 V unbroken.
Request and reply bytes were not captured for any of these reads; the evidence is the returned
value and the operator's reading.

The relay clicks in **both** power states, so it tracks service-mode entry and exit, not the power
commands. An earlier run appeared to contradict this; it did not — that run asked the operator to
*watch* the meter, and nobody was listening for clicks.

With the track unpowered, the meter alternates between 0.6 V and 0.0 V in step with the relay.
Both readings are "no track voltage". The likeliest reading is leakage following the relay
position — the track is empty and the meter's input is high impedance — but that is an
interpretation, not a measurement, and a real switching of the output cannot be ruled out from
these numbers. Separating the two would need a load or a scope. Either way the pair does not
survive the next `power_on`, which restores 16 V from both, and no conclusion here rests on the
difference.

### What another implementation does

In the `java/src/jmri/jmrix/lenz/` path — the one an XpressNet station goes through — JMRI does
not model any of it:

- `XNetTrafficController.enterProgMode()` returns **null**, with the comment "This method has to
  be available, even though it doesn't do anything on Lenz". Nothing is sent to enter service
  mode; the station enters it on the first programming command.
- `enterNormalMode()` returns `XNetMessage.getExitProgModeMsg()`, which is a bare
  `CS_REQUEST` + `RESUME_OPS` (`21 81`). No power state is saved and none is restored.
- `XNetProgrammer.java` contains **no reference to a PowerManager**. Across `jmrix/lenz/`,
  `PowerManager` appears in four files — `XNetInitializationManager`, `XNetSystemConnectionMemo`,
  `XNetPowerManager` itself and `hornbyelite/EliteAdapter` — and in no programmer.

Scope of that check: the XpressNet connection code only. JMRI's generic programming layer
(`jmrit/symbolicprog`) was not examined, so this says nothing about whether some higher level
warns a user about track power before programming.

### What this costs us today

Reading `CV65` needed the main track energised for no reason other than our own gate — with a
locomotive standing on the main track, that is a real hazard accepted in exchange for nothing.
The gate also makes every fresh process pay for a full probe before it may read one CV, because
capabilities are not persisted (issue #15).

The gate itself is issue #20.

Left open: why the station's relay switches at all, and what the 0.6 V / 0.0 V pair physically
represents. Neither affects any decision about this code.

## R1 — POM CV read: NOT established

> **Added 2026-08-05, from the specification rather than the bench, and it outranks every
> hypothesis below.** The XpressNet specification marks POM CV **read** as a *(future feature)*
> and specifies only byte-mode and bit-mode POM **writes**. So a station that acknowledges the
> request and then says nothing is not necessarily broken or incomplete — it is answering a
> request the protocol never finished defining. This explains the measured asymmetry (write works,
> read is silent) more simply than the RailCom-detector inference further down, and it was missed
> for two days because the investigation started at the hardware instead of at the document.
>
> A capability the protocol does not define is not a capability the station refused. That reasoning
> still stands, and it is why the value written here is not an ordinary `false`.
>
> **Superseded in part, 2026-08-06.** This paragraph originally read "`pom_read` stays **unknown**,
> never `false`", and that is no longer what the code does. Doctor D4 records `pom_read = false`
> after total silence, as the one deliberate exception in the codebase, because leaving it `None`
> makes every `AUTO` operation retry POM — measured at **6.7 s per call** — on every call, forever.
> The exception carries its own provenance: `pom_read_provenance` is `"unsupported"` for a real
> `61 82` and `"silence"` for this case, so the distinction the sentence was protecting survives in
> the type rather than in prose. Anything that must not act on a guess reads the provenance, not
> `pom_read`.

The station **acknowledges** the request and returns **no result at all**.

```
sent      FF FE E6 30 00 03 E4 07 00 36     POM read CV8 @ addr 3
received  FF FE 01 04 05                    interface ACK, nothing else
```

Repeated for CV1, CV8 and CV29, each with an 8 s window plus a `21 10` poll, and once
with a 30 s raw capture. Only the ACK, every time. No `63 14`, no `64 14`, no `61 13`
(no-ack), no `61 82` (not supported), no broadcast.

The decoder was **proven live** during these attempts: `E4 F8 00 03 40` switched the
headlight on, confirmed visually, and `E4 F8 00 03 00` switched it back off.

This is recorded as `unknown`, not `false`. XpressNet section 2.2.23 specifies that a
station which does not support Operations Mode Programming answers `61 82`, and Lenz
23151 section 1.4 specifies that this reply is always coupled to the command that
caused it. The station is not saying "not supported" — it is saying nothing.

### The decoder is ruled out

Read back in service mode on 2026-08-04:

- **CV29 = 14** — bit 3 set, RailCom enabled.
- **CV28 = 3** — bit 0 channel 1, **bit 1 channel 2**. Channel 2 is the one a POM read
  needs. The ZIMO MS manual states "CV #29, Bit 3 = 1 AND CV #28 = 3 (or = 67, if large
  scale decoder)", so 3 is the correct value for this PluX22 decoder.

The decoder is therefore configured exactly as POM reading requires, and it was proven
live on the main track. The cause is on the command station side.

Remaining candidate causes:

1. **RailCom cut-out generation disabled** in the YD7010 (Track Out → DCC Properties →
   Track → "Generate the RailCom cut-out"). Without the cut-out no decoder can reply.
2. **No global RailCom detector in the YD7010.** The manual states the YD7010 generates
   the cut-out and describes reception through external modules (YD6016LN-RC, YD7432,
   YD7652, DR5088RC, DR5052, DR5013). It nowhere promises an onboard global detector.
   Generating a cut-out and receiving channel 2 are separate capabilities.
3. **Result delivered on a channel not covered here.** Lenz 23151 lists a
   `Broadcast "Railcom-Info"` among the unsolicited broadcasts and never defines its
   format — one mention in 64 pages. The raw captures show no unparsed frames, so this
   is currently unsupported by evidence, but it cannot be ruled out over other transports.
4. ~~Decoder RailCom off~~ — **excluded by measurement**, see above.

**Most likely explanation:** the YD7010 generates the RailCom cut-out but has no global
RailCom detector, so nothing in the command station can receive the decoder's channel 2
reply. The manual describes RailCom reception through external modules (YD6016LN-RC,
YD7432, YD7652, DR5088RC, DR5052, DR5013) and states that RailCom information is shown
only when such a module is fitted. Its predecessor, the Digikeijs DR5000, is explicitly
documented to require a DR5088RC for POM reading. If that holds, POM CV read cannot work
on this setup without adding a RailCom feedback module, and no software change will
alter that.

This remains an inference: YaMoRC does not publish a hardware block diagram, and nothing
found so far states outright that the YD7010 lacks a global detector.

**Independent corroboration of the DR5088RC link — 2026-11-11, documentary, not measured.**
JMRI names this detector in three files under `java/src/jmri/jmrix/loconet/`, spelled three ways
by three contributors — which is why it reads as corroboration rather than one note copied
around:

| file | line | what it says |
| --- | --- | --- |
| `messageinterp/LocoNetMessageInterpret.java` | 555-558 | the undocumented `OPC_MULTI_SENSE_LONG` opcode "was observed when using a Digikeijs 5088RC", and with a capable decoder carries "additional Railcom information (direction, speed, QoS)" |
| `uhlenbrock/LncvMessageContents.java` | 269 | `LNCV_READ_REPLY2`, "for Digikeijs DK5088RC not following specs" |
| `LncvDevicesManager.java` | 101 | the same undocumented reply format, dated 2022, spelled DR5088 |

**The first row is the one that bears on this inference, and the other two do not.** It ties the
device to RailCom reporting in code, reverse-engineered independently of the adjacent opcode's
author. The two LNCV rows are a configuration-reply quirk and mention RailCom nowhere, so they
corroborate only that the device exists and that JMRI knows it by name. Nor does JMRI "support"
it in the sense of a class of its own: what exists is an interpretation of an opcode observed
coming from it, plus a reply-format workaround named after it.

So this is a second source for the DR5088RC being a RailCom detector in this ecosystem, reached
from code rather than from the YaMoRC manual this inference otherwise rests on alone. It does not
establish that the YD7010 lacks a global detector — it raises the DR5000 half of the chain from
one source to two.

### POM WRITE works, even though POM read does not

Measured 2026-08-04. CV3 was written over POM with the locomotive on the main track, then
the locomotive was moved to the programming track and the CV read back in service mode:

```
main track   E6 30 00 03 EC 02 24   POM write CV3 = 36, only an interface ACK
prog track   read CV3 = 36          the write landed
             restored CV3 = 26      original value back
```

This asymmetry is not surprising: a POM write needs no return path from the decoder,
while a POM read needs RailCom channel 2 to come back to the command station. It is the
read half that has no receiver.

**Consequence:** tuning by ear on the main track is possible. Volume and sound CVs can be
changed while the locomotive runs. What cannot be done on the main track is reading a
value back — verification requires the programming track.

### Next step for R1

**2026-11-13:** the owner reports that no external RailCom detector module is fitted to this
layout — see "No RailCom detector is fitted". The step below was written before that was known.

Read any CV through the YaMoRC tool's own **"Loco POM"** mode (Prog.Track CV Programming
→ Mode → Loco POM). That tool has a dedicated "No Reed — No read result" status, so the
vendor anticipates this failure.

- If the vendor tool **can** read via POM, the capability exists and the gap is in the
  XpressNet path used here — possibly it is only exposed over Z21 LAN.
- If the vendor tool **cannot**, POM read is unavailable on this hardware and the design
  must fall back to service mode on the programming track as the primary CV path.

## R2, R4 — service mode on the programming track: SETTLED

**Service-mode CV reading works. Every opcode family tried works** — but they differ in
how the result is delivered.

| Opcode | Result delivery |
| --- | --- |
| `23 11` — Z21 service read, 16-bit CV | **unsolicited**, arrives on its own |
| `22 15` — Lenz legacy direct read | **only after `21 10`** is sent |
| `22 18` — Lenz extended, band CV1–255 | **only after `21 10`** |
| `22 19` — Lenz extended, band CV256–511 | **only after `21 10`** |

Verified with the poll, three rounds each, all correct against known constants:
`22 15 01` → CV1 = 3, `22 15 08` → CV8 = 145, `22 18 01` → CV1 = 3, `22 18 08` → CV8 = 145,
`22 19 09` → CV265 = 0, `22 19 0A` → CV266 = 64.

> **Correction.** An earlier version of this document stated that the Lenz opcodes were
> silent and that the station implemented only the Z21 family. That was wrong. The probe's
> `_read_value` never sent the `21 10` service-result request, so it never collected results
> the station was holding for it. The capability was declared absent because of a defect in
> the instrument measuring it — the precise failure this probe exists to prevent. Fixed;
> `_read_value` now polls.
>
> The poll is not a workaround for this station's quirk. It is the documented protocol.
> XpressNet section 2.2.8, verbatim: *"The read instruction does not require an answer by
> the command station! A result must be specifically requested with the 'Request for
> Service Mode results' request. Only after receiving the response to programming results
> request can it be determined whether the read instruction was successful or not."*
> The answer was in a document already on disk. The Z21 opcode pushing its result without
> being asked is the exception here, not the rule.

### CVs read from the ZIMO MS450P22

| CV | Request | Reply | Value | Cross-check |
| --- | --- | --- | --- | --- |
| 8 | `23 11 00 07` | `63 14 08 91` | **145** | ZIMO manufacturer id — the known constant |
| 29 | `23 11 00 1C` | `63 14 1D 0E` | **14** | bit 3 set, RailCom enabled at the decoder |
| 250 | `23 11 00 F9` | `63 14 FA 06` | **6** | decoder type 6 = MS450, matches the hardware |
| 251 | `23 11 00 FA` | `63 14 FB FB` | **251** | serial byte, low |
| 252 | `23 11 00 FB` | `63 14 FC 69` | **105** | serial byte, middle |
| 253 | `23 11 00 FC` | `63 14 FD 4B` | **75** | serial byte, high |
| 265 | `23 11 01 08` | `63 15 09 00` | **0** | sound project |
| 266 | `23 11 01 09` | `63 15 0A 40` | **64** | master volume |

`CV7 = 5` and `CV65 = 15` were read the same way on 2026-08-06: ZIMO puts the main software
version in CV7 and the sub-version in CV65, so this decoder runs firmware **5.15**. A sub-version
below 100 is a normal release (JMRI, `Zimo_MS_large_v5.xml` and the CV65 tooltip in
`Zimo_MX69MX690.xml`: 0–99 normal, 100–199 beta, 200+ special). The request and reply bytes were
not captured in that run.

**CVs above 255 are reachable** — by both routes. `22 19` reaches them through the Lenz
band scheme, and `23 11` through its 16-bit address; both are answered on the `63 15`
reply band. CV265 and CV266 read correctly either way.

With `_read_value` fixed, the probe's own checks now report:

```
service_ext_cv        True   high_band True   (CV265 read back on band 0x19)
z21_cv_opcodes        True                     (Z21 and direct reads of CV29 both 14)
```

The request is **zero-based** (`23 11 00 07` reads CV8) and the reply echo is
**one-based** (`63 14 08`). Band replies carry the offset from the band base: `63 15 09`
is CV256 + 9 = CV265.

For M2, the `63 14` band maps as Lenz 23151 section 3.1.2.6 states: **C = 0 means CV1024**,
C = 1..255 means CV1..255. Not 0xFF for CV1024 — a plausible-sounding claim that the
document contradicts.

### CV251–253 — the decoder serial, and what it does not yet prove

Measured 2026-08-04. The restore path planned for M9 is meant to refuse to write a backup
taken from one decoder into a different one, and that gate needs something that identifies
the unit. These three CVs are the candidate.

`CV251` reads back **251**, the same number as the CV itself. That is the shape of a parser
returning the CV number instead of the value, so it was not accepted until three separate
checks ruled the artefact out:

- **The anchor.** CV8 read back 145 through the same code path in the same session. 145 is
  not 8, so the path returns values, not numbers.
- **The pairing.** The direct-opcode reply carries no CV echo, so nothing in the frame says
  which CV it answers; the attribution rests on the link keeping one command in flight. The
  four CVs were re-read in reverse order, interleaved with CV8. Every value stayed with its
  own request and every CV8 returned 145. A reply arriving one request late would have moved
  the 145 onto a subject CV.
- **Two opcode families.** `22 15` is one-based and `23 11` is zero-based. Both return the
  same four values, so an off-by-one in either would have shown up as a disagreement.

Stable across two passes in one session.

What this does **not** establish: that the three bytes differ between two MS450P22 decoders.
Only a second decoder answers that, and until one is read, a value identical on both would
mean these CVs identify the model rather than the unit — which would leave the M9 gate with
nothing to compare. The byte order of the composite is also unknown: nothing here says
whether ZIMO means 251·2^0 + 105·2^8 + 75·2^16 or the reverse, and no reason to guess has
come up yet, because the gate only needs equality, not the number.

### Service-mode WRITE works

Tested on CV3 (acceleration rate), read first, changed, verified, restored:

```
read  CV3            = 26          original
write 24 12 00 02 24 → 63 14 03 24 station echoes CV3 = 36
read  CV3            = 36          change confirmed
write 24 12 00 02 1A → restored
read  CV3            = 26          back to the original value
```

The write is followed by a `63 14` result carrying the written value. Two cautions before
treating that as proof:

- `63 14` is the **direct-CV read-result** format (Lenz 23151 section 3.1.2.6), not a
  documented "write echo". It shows the command station produced that value; it does not
  by itself prove the decoder accepted and retained it. What proves that here is the
  independent read afterwards, which is why the test above reads CV3 back rather than
  trusting the reply.
- **Stale-result hazard.** `21 10` asks for the *stored* result. If an operation fails
  quietly, a poll can return the result of a previous one. In the test above the value
  changed from 26 to 36, so the result was demonstrably fresh — but `railctl` must not
  rely on the poll alone to confirm a write. Read back with the value expected to differ,
  or the confirmation is circular.

Even so, service mode is strictly better placed than POM here: it has *a* verification
channel, where a POM write has none at all by design.

`restore` therefore has a proven path. It is no longer gated.

### Timing: the 4–5 s spacing claim was wrong

Also an artefact of the missing poll. With the poll in place, nine consecutive reads at
gaps of 0.2 s, 1.0 s and 2.5 s were all correct (CV8 = 145 every time). Spacing does not
matter.

Real hardware latency for one service read is **about 1.7 s**. A 77 CV backup is therefore
roughly **2.2 minutes**, not the 6–7 minutes estimated earlier.

**Open performance issue for M2:** `SerialLink.collect` always waits the full window even
after the reply has arrived, so an 8 s `SERVICE_WINDOW` turns a 1.7 s read into an 8 s one
and a backup into ten minutes of waiting. `collect` should return as soon as a satisfying
reply is parsed.

### Consequence for the design

The design chose **POM on the main track as the primary CV path**, with service mode
secondary. The measurements invert that: POM returns nothing, service mode through
`23 11` returns everything asked of it, including the high CVs the ZIMO backup needs.
**The primary CV path should be service mode on the programming track using `23 11`.**

The R2 check did not need rewriting onto a different opcode family after all — it needed
its instrument fixed. It asks the right question and now answers it.

### Operational note

Each service-mode read makes the YD7010 switch its output between the main and the
programming track with an audible relay. A long backup therefore cycles that relay once
per CV. There is no protocol reason to space the reads out — see the timing section above,
which measured nine consecutive reads at 0.2 s gaps all correct. Do not overlap
operations: complete read → poll → result before starting the next one.

Because the relay re-energises the main track on every cycle and the station's start mode
is **automatic**, a long run repeatedly restores power to locomotives that will resume
their last speed. Send an emergency stop before a backup, not only after.

## Measurement note

`TC` in the YD.Control telemetry read **0 mA** throughout, with track voltage at 15.1–15.2 V,
while the decoder was demonstrably powered and responding. **Do not use `TC` to decide
whether a locomotive is on the track** — it does not resolve a standing sound decoder's
current draw. That reading caused a wrong diagnosis during this session.

## `power on`'s stop-all was in the wrong order — SETTLED 2026-08-09

`power on` sends `80 80` (emergency stop, all locomotives) **before** it energises the track,
on the reasoning that a locomotive resuming its stored speed unattended is the thing to
prevent. The design spec called that step inferred, never measured. It is now measured, and
the inference was wrong.

Setup: locomotive 3 (ZIMO MS450P22) on the rolling road, nothing else connected to the
station — checked, because a second throttle refreshing its own speed would invalidate every
row below.

### What was measured

The question needs a control. Had only the test run happened and the locomotive stayed put,
that would not distinguish "the prefix worked" from "this station never resumes".

| # | run | prefix `80 80` | locomotive after power returned |
| --- | --- | --- | --- |
| 1 | control — `station.power_on()` alone, CLI bypassed | no | **runs** |
| 2 | test — `railctl power on` | yes | **runs** |

So the prefix changes nothing. The station resumes a stored speed either way, which also
confirms what status bit 2 (automatic start mode) claims.

The prefix is not useless, though — it is misordered. `railctl stop` on a **live** track
works: status goes to `62 22 05`, emergency stop set, voltage kept. So the station either
ignores `80 80` while the track is dead, or the subsequent power-on clears it.

| # | run | locomotive |
| --- | --- | --- |
| 3 | energise, then `80 80` 0.51 s later, stored step **15** | **never moved** |
| 4 | same, stored step **80** | **never moved** |

### The 0.5 s window, and why it did not matter

That gap is railctl's own, not the station's: `power_on()` pays `power_settle` plus a status
round trip because the YD7010 never answers `21 81` with `61 01` (measured 2026-08-05).
Sending the stop straight after the power-on telegram, before the verify, would cut it to
milliseconds.

It did not matter here because **the decoder's acceleration curve is several seconds long** —
watched directly: released from a stored step 80, the locomotive spent several seconds
winding up. Half a second produces no visible motion at either speed tested. That is a fact
about this decoder's CV3, not about the window being inherently safe, and a decoder with a
short ramp would behave differently.

### The part that constrains the fix

Reordering alone is not enough, because of run 5:

| # | run | locomotive |
| --- | --- | --- |
| 5 | from emergency stop with step 80 stored, send `21 81` to release | **accelerates away** |

`loco_info` still reported `speed=80` after the emergency stop and after the release. **The
emergency stop holds the refresh buffer; it never clears it.** So `power on` cannot send a
stop-all and then quietly release it — releasing is exactly what run 5 did. Either the
command leaves the layout held and says how to release it, or it zeroes the stored speed of
every locomotive it knows about, and it only ever knows `--address`.

### Two more runs, which fix the order of steps inside the new `power on`

The chosen design energises, holds with `80 80`, then zeroes the addressed locomotive so a
later release cannot start it. That last telegram goes out while the layout is held, which
raises two questions neither of the runs above answers.

| # | run | result |
| --- | --- | --- |
| 6 | while held at `0x05`, send `drive(3, 0)`, then read `loco_info` | reports **speed 0** |
| 7 | same run, then read the STATUS again | still `0x05`, **hold intact** |

Run 6 says the zero may be sent after the hold rather than before it. Run 7 is the one that
matters for what the command is allowed to claim: a per-locomotive speed telegram does **not**
clear the station-wide emergency stop, so `power on` telling the operator the layout is held
is true at the moment it says so.

Run 7 was added after a review pointed out that run 6 alone proves the telegram arrives and
says nothing about whether the hold survives it. Nothing could move during either run — every
telegram involved is a stop, a zero, or a read.

### Also observed

- `drive 0` brakes along the decoder's deceleration curve; `80 80` cuts immediately. Watched:
  the same locomotive coasted to a stop under the first and stopped hard under the second.
- The pre-flight refusal works on hardware. With emergency stop active, `railctl drive 15
  --address 3` is refused with `code: track_power`, `condition: emergency_stop`, and the
  runnable suggestion `["railctl","power","on"]`. It left the process with **20** when this
  was measured and leaves it with **9** since 0.3.0; what was measured is the refusal and
  its `code`, never the process status. Its message distinguishes emergency
  stop (voltage present) from emergency off (no voltage), which is the distinction the swapped
  bit order exists to preserve.
- Status `0x06` was read while the operator measured **0.6 V** on the main track. Under the
  Lenz bit order `0x06` would mean emergency stop, which leaves the track energised, so
  railctl would have reported a dead track as powered. This is independent confirmation of the
  swapped order recorded on 2026-08-05, from a state that discriminates.

## `in_use_by_other` marks any past driver, including us — SETTLED 2026-08-09

The flag fired for locomotive 3 with **nothing but railctl connected to the station**, which
first looked like a confounded measurement. It is not: the flag tracks "some device has driven
this locomotive", and every railctl run connects as a new device.

| locomotive | ever driven | `raw_ident` | `in_use_by_other` |
| --- | --- | --- | --- |
| 3 | yes, by an earlier railctl run | `0x0C` | **True** |
| 5 | never | `0x04` | False |

Both report 128 speed steps (`0x04`); the difference is bit 3. It survives across connections
and does not clear on a re-read within one session.

Consequence for the CLI: a warning worded "another throttle holds loco 3" sends the operator
looking for a throttle that is not there, on the second and every later run against the same
locomotive. The fact belongs in the envelope; the wording has to say what the bit means.

## M6 acceptance run — PASSED 2026-08-10

Four stages, all passed, 19 minutes. First end-to-end exercise of the CLI against the real
station; everything before this ran against fakes.

**Bench:** locomotive 3 (ZIMO MS450P22) on the PROGRAMMING track. The rolling road is wired to
TRACK OUT and was empty. Nothing else connected.

**Locomotive 3 did not turn a wheel at any point, in any stage.** Watched by the owner.

**Final status byte: `0x07`** — track dead, hold still set under it, which is how stage 1 found
the bench.

### What each stage established

| stage | command | what it showed |
| --- | --- | --- |
| 1 | `doctor --address 3` | `pom_read: null` with the track dead — never asked, never answered |
| 2 | `doctor --address 3 --power-on` | the layout held, loco 3 idled, and `pom_read: false` carrying `pom_read_provenance: "silence"` |
| 3 | `monitor --limit 1 --format ndjson` | `61 00 61` decoded as `power.off`; two NDJSON lines ending in `summary` |
| 4 | `power off` on a dead track | `changed: false`, `completed: ["read_status_before"]`, no telegram sent |

Stage 1's `pom_read: null` is the founding rule running end to end on hardware for the first
time — station, dataclass, JSON envelope, file on disk. Stage 2's `"silence"` beside the `false`
is the other half: the one place this codebase allows a `false` without a `61 82`, with the
reason attached. Both had only ever been exercised against fakes.

Stage 2 also closes issue #14. D3 reported "track power turned on, then the whole layout was
held and loco 3 was sent speed 0; the hold is re-asserted and read back at the end of the run",
and `layout` came back `held: true, idled_address: 3, direction_preserved: true`. The hold is
read back from the status bit, not asserted from the fact that a telegram was sent.

### What this run does NOT establish

**D4's silence was trivial here.** The main track was empty, so the POM read had nothing to
answer it. That is consistent with R1 but does not confirm it: this run cannot separate "a
decoder is present and there is no RailCom detector" from "nothing was there". `capabilities.py`
already records that ambiguity — pointing the doctor at an address with no decoder produces the
same result. Settling it needs a second decoder on the rolling road while the first stays on the
programming track.

**See also 2026-08-12 and 2026-11-13/14.** The post-firmware re-probe of 2026-08-12 ran
`--power-on` with locomotive 3 on the rollers and recorded the same total silence — "Station
firmware updated (KLUG) — re-probed 2026-08-12". The M6 file was run the same way on Linux on
2026-11-13 and 2026-11-14 — "M6 on Linux with the decoder on the rollers". No measurement of the
decoder's contact with the rollers is recorded for any of these runs.

**Window 1 of stage 2 was not stressed.** Locomotive 3 entered the run with a stored speed of 0,
so the gap between energising and holding had nothing to resume. That window was measured
separately on 2026-08-09 at stored steps 15 and 80, with no movement either time.

### New: what the station's two buttons do

Undocumented until now, and worth knowing before designing any experiment around the front panel.
The buttons do not SET a state, they MOVE it:

- **green** — always jumps to green steady (voltage on, no hold), whatever the current state
- **red (STOP)** — degrades one step: green steady -> green flashing -> red

So the red button cuts power only from the flashing state. From green steady the same press
produces an emergency stop with the voltage still on. The acceptance document's stage-3 line
"That also cuts track power" happened to be true because stage 2 had left the layout in the
flashing state; it is not true in general.

This also gave an independent witness for stage 2's claim. Before stage 3 the panel showed green
FLASHING — emergency stop with voltage present — which is what the doctor's `layout` block had
claimed by reading the status bit. Panel and byte agreed.

### Two defects in the acceptance document itself, found by running it

- Stage 1's gate asks for "locomotive 3 on the rolling road" AND "readable on the programming
  track" in the same breath. Those are two places. The file was written for a bench with a
  decoder on each.
- Stage 1's gate says "safe, nothing is energised". It is not: `exit_service_mode` ends every
  service-mode session with `21 81`, which energises, before restoring the state it found. The
  track flickers several times during stage 1. It is safe here only because loco 3 has no stored
  speed.

Both are corrected in the file.

## The session gap crosses invocations — SETTLED 2026-08-12

The M8 acceptance's stage 3 failed both its CV3 writes with `61 13`, while every read in the
same run succeeded — and the identical write, run by hand minutes later, succeeded with the
same `24 12` direct telegram the 2026-08-06 session had proven. Reproduced deterministically:

| sequence | result |
| --- | --- |
| `cv read 3` then `cv write 3 26` back-to-back (~1 s apart) | write fails `61 13` |
| the same `cv write 3 26` after minutes of idle | succeeds, `63 14` echo, verified |

This is the inter-session gap measured 2026-08-07 (sessions opened within ~1.5-1.75 s of the
previous close fail wholesale with `61 13`), crossing an invocation boundary. The guard,
`_await_session_gap`, keeps its memory on the programmer instance - and every CLI invocation
builds a fresh one, so "a session closed 800 ms ago" is forgotten exactly when it matters.
`_last_session_end = None` means UNKNOWN, and the code read it as "no session ever".

Also settled by the same failure: the `decoder_no_ack` hint blamed a 750 mA programming track
and said `retryable: false`. Both wrong here - the cause was the tool's own timing, and the
failure heals with a 3 s wait. CV3 was confirmed unchanged (26) after both failed writes:
nothing reached the decoder.

## The retry that reported itself and never ran — SETTLED 2026-08-12

The first fix for the cross-invocation gap (writes pay `_await_session_gap`, plus a retry-once
when the instance's session history is unknown) failed its own acceptance rerun: stage 3 died
`61 13` again, with the new hint claiming "the session-gap retry already ran". It had not run.

Bracketing on the bench, same decoder, same `cv write 3 20`, each preceded by a `cv read 3`:

| gap after the read's session close | result |
| --- | --- |
| ~3.2 s | write succeeds, verified |
| ~5 s | write succeeds, verified |
| ~10 s | write succeeds, verified |
| minutes idle | write succeeds, verified |

So the 3.0 s retry gap is sufficient — the retry itself never fired. The defect:
`_retry_once_for_unknown_gap` read `_session_history_unknown` at **catch time**, but the failed
attempt's own `finally` (`exit_service_mode`) had already stamped the session end and set the
flag to `False`. By the time the exception arrived, history always looked "known" and the retry
was skipped. The unit test passed because its `exit_service_mode` stub was a no-op that skipped
exactly the state transition under test — the mock hid the bug.

Fix: snapshot the flag **before** the attempt; test stubs now stamp `_last_session_end` and
flip the flag like the real exit does. Mutation-proved: reverting the snapshot turns 4 tests red.

Left open by the bracketing (all measured gaps followed a *read's* close): whether 3.0 s after a
FAILED write's close also suffices — the retry path exercises exactly that. Answered by the
acceptance run below: yes. Four commands in that run hit `61 13` on their first session, retried
3.0 s after the failed attempt's own close, and every one succeeded on the second attempt.

## M8 acceptance run — PASSED 2026-08-12

Four stages, run as one invocation of `tests/hardware/test_m8_acceptance.py` against the
MS450P22 (loco 3) on the programming track, isolated config dir, 2 min 18 s total:

| stage | observable | result |
| --- | --- | --- |
| 1 | doctor, no `--power-on` | D5/D6/D7 ok, D3/D4/D10 honest `unknown` (track power off), capabilities saved |
| 2 | batch read CV1,3,8,29 | all ok: CV1=3, CV3=26, CV8=145, CV29=14 |
| 3 | verified write, restored | CV3: 26 → 20 → 26, every step `verified: true` by independent read-back |
| 4 | CV1025 refusal | `cv_out_of_range` (exit 15 when measured, exit 9 since 0.3.0), `1..1024` named, `railctl doctor` suggested, no telegram |

The retry-once fix was visible working, not idle: stage 3's four back-to-back commands (write,
read-back, restore, final read) each opened their first session moments after the previous
invocation's close, each got `61 13`, and each healed on the one retry — reported honestly as a
`service.session_retried` warning in the envelope, never silently. Stage 2's batch and stage 3's
pre-read carried no warning: their previous session had closed while the operator sat at a gate,
so the first attempt simply succeeded. Cost of the unknown-history retry: ~3 s per back-to-back
invocation, paid only when the gap is actually hit.

## Station firmware updated (KLUG) — re-probed 2026-08-12

The YD7010's firmware was updated after the M8 acceptance run, **with the station disconnected
from mains for the update and reconnected afterwards** — so the post-update probes start from a
cold boot, with every piece of station-side state cleared (refresh-buffer entries, and the
emergency-stop flag the morning run's D2 had shown as `True`; the post-update `False` is the
power cycle, not a button press). The pre-update `capabilities.json` was set aside as
`capabilities.pre-klug.json` before re-probing, so nothing measured on the old firmware could
masquerade as a measurement of the new one.

Two doctor runs on the new firmware, same day:

| run | bench | result |
| --- | --- | --- |
| no `--power-on`, loco on the prog track | service-mode checks | D5/D6/D7/D9 all ok; identity CVs byte-identical to the morning run (CV7=5, CV8=145, CV250=6, CV1=3, CV29=14) — the station flash left the decoder alone |
| `--power-on`, loco on the rollers (main) | D3/D4 | D3 fully green (energised, held, loco 3 idled, hold re-asserted, direction preserved); D4 total silence after 3 attempts — neither `61 13` nor `61 82` |

So the firmware update changes nothing this tool measures: XpressNet 4.0, station id 0x12,
every service-mode and Z21 encoding as before, and **R1 stands — POM read is still silence on
the new firmware**. `pom_read=false` with provenance `silence`, `pom_result_channel: none`.
The missing piece remains a RailCom detector on the layout, not the station's firmware.

The second run also exercised the capability merge as designed: its service checks came back
`unknown` (`61 13` — nothing was standing on the prog track), and the merge preserved the first
run's measured `true` values instead of letting `unknown` overwrite them.

## The ZIMO index bank rests at 0:1 and will not leave it — SETTLED 2026-08-13

The first `railctl backup` run against the MS450P22 refused with `index_page_required`: the decoder's index
selectors read **CV31=0, CV32=1**, and the command treated anything but 0:0 as "parked on a CV
page". The refusal itself was correct behaviour - a backup never writes the selectors - but the
premise was wrong, and this section is what replaced it.

**The bank cannot be moved.** `cv write 32 0` was accepted by the station and the independent
read-back returned 1, so the write did not stick (`cv_verify`, which is the verification
doing its job). A `select_page` to 0:1 in the same session verified fine, so this is not
session volatility: the decoder accepts CV32=1 and refuses CV32=0.

| operation | result |
| --- | --- |
| `cv read 31 32 --mode service` | CV31=0, CV32=1 |
| `cv write 32 0` (service, verified) | station accepted, read-back 1 → `cv_verify` |
| `select_page((0,1))` inside `cv read 265 --page 0:1` | wrote and verified, decoder unchanged |

**On that bank the CVs above 256 read as the NORMAL ones.** Read with no page selection at all
(`cv read 287 395 396 397 --mode service`), against the ZIMO MS/MN manual's own CV table:

| CV | slug | read | manual |
| --- | --- | --- | --- |
| 287 | brake_squeal_threshold | 55 | default 50, range 0-255 |
| 395 | volume_limit | 80 | default 64, range 0-255 |
| 396 | volume_down_key | 15 | range **0-29** |
| 397 | volume_up_key | 14 | range **0-29** |

CV396 and CV397 carry a documented range of 0-29 and landed on 15 and 14 - F15 and F14, a
coherent volume-down/volume-up pair. A byte read from the wrong bank lands inside 0-29 with
probability 30/256; both doing so, adjacent and in the sensible order, is not what a wrong bank
produces. The doctor's D7 has also been reading CV257 successfully on this bank since the first
probe, with no page selection anywhere in its path.

The manual contradicts itself here and the measurement settles it: p. 70 says the normal CVs
"#257 … #512 can only be addressed if CVs #31 and #32 = 0", while p. 69 calls **0:1** the
result of "Resetting the CV bank". The decoder behaves as though 0:1 is neutral, and refuses
the state the first sentence demands.

Consequence in the tool: `backup` now treats `NEUTRAL_PAGES = {(0,0), (0,1)}` as "no page
selected" and only refuses on a real page such as 145/2 (the audio filters), where the same CV
numbers mean something the catalog does not name. The measured pair is always recorded in the
file, so a later reader knows which bank the values came from.

**Still unmeasured:** whether a decoder parked on 145/x can be read at all here, and whether
other ZIMO decoders rest at 0:1 or at 0:0. One decoder is one decoder.

## `cv read --page` does not select a page in service mode — FOUND 2026-08-13

Discovered while measuring the bank above. `cv read 265 --page 0:1 --mode service` prints a
`page.not_selected` warning: `service_read` cannot honour a page itself, so the value comes
from whatever bank is live. The CLI's confirmation text, meanwhile, promises that "--page
selects the ZIMO index page by WRITING CV31/CV32 ... The pair is read first and re-selected as
found afterwards" - and the batch path (`cv_read_many`) does exactly that, including the
restore. So the write does happen for a batch, and the extra warning comes from the per-CV read
that cannot repeat the selection.

What is wrong is the pairing: the operator is asked to approve a write, and then a warning says
the page was not selected. Both are true of different layers, and together they read as a
contradiction. Worth an issue against the M8 surface, not a blocker for M9.

## M9 acceptance run — PASSED 2026-08-13

Four stages against the MS450P22 on the programming track, one invocation of
`tests/hardware/test_m9_acceptance.py`, 1 h 25 min including the gate waits.

| stage | observable | result |
| --- | --- | --- |
| 1 | doctor probe | service encodings proven, `service_ext_cv` true |
| 2 | a real backup file | **77 of 77 ok**, no holes, `complete: true`, validates against `read_backup` |
| 3 | the same backup again | **byte-identical apart from `created_utc`** (11:27:42Z → 11:52:42Z) |
| 4 | the NDJSON stream | 79 lines, sequence 0..78 contiguous, `start` first, `summary` last, exit 0 |

Stage 3 is the milestone's acceptance sentence and the only part the unit tests could not make:
they prove the writer is deterministic given identical reads; only the decoder can prove it
answers identically twice. It does. The run also opened its first session moments after stage 2
closed its last, which is the case that used to fail `61 13`, and it passed without a retry.

Recorded in the file: `page: [0, 1]` (the resting bank), `cv_encoding: Z21_16BIT` - the reads
resolved to the Z21 opcodes, not the direct or extended ones - and the decoder block
`manufacturer_id 145, decoder_version 5, decoder_type 6, serial_bytes [251, 105, 75]`.

### CV251-253 answer after all

The design says of the serial bytes that they "have never been read on the reference hardware",
and both the restore identity gate and this acceptance file were built around that. **They
answered on all three runs, with the same values: CV251=251, CV252=105, CV253=75.** Whether
they were silent before this firmware or simply never attempted is not established by our own
record - what is established is that they answer now, repeatably.

Consequence for M10: the serial part of the restore identity gate can be a real gate rather
than the printed warning the design settled for. That decision should be re-made against this
measurement, not inherited.

### A backup costs 6 s per CV, and half of it is the session gap

Each backup took 466 s for 77 CVs - **6.05 s per CV**, not the 1.7 s a service read was measured
at. The NDJSON stream shows why: each `cv` line carries `elapsed_ms` of about 3.0 s (the read
plus its own service session), and the wall clock is twice that, because every read closes its
session and the next one waits out `Timing.service_session_gap` (3.0 s) before opening again.

So the cost is structural, not decoder speed: `cv_read_many` gives each CV its own session.
`CvProgrammer.service_read_many` already exists and reads several CVs inside ONE session -
written for exactly this - but the batch path does not use it. Using it would remove both the
per-CV session setup and the gap.

This matters for M11: a `--all` sweep of 1024 CVs at 6 s each is **1 h 42 min**. The >60 s
confirmation would state it honestly, but the number itself is a tooling choice, not a hardware
limit.

## M10 acceptance run — PASSED 2026-08-18

Five gated stages against the MS450P22 on the programming track. The tool passed every
stage; the test FILE's own assertions were wrong twice and had to be corrected, which is
recorded here because it cost 57 minutes of bench time and produced two real fixes.

| stage | observable | result |
| --- | --- | --- |
| 1 | doctor probe | service encodings proven |
| 2 | a full backup | 77 of 77 ok, `complete: true`, 466 s (identical to 2026-08-13) |
| 3 | `diff` of an unchanged decoder | `differences: 0`, five rows all `unchanged` |
| 4 | a hand-changed CV3, found and restored | see below |
| 5 | offline file-to-file `diff` | `differences: 0` in 4 ms, no link opened |

Stage 4 is the milestone's sentence, and every part of it held:

- CV3 written to 20 by hand, verified.
- `diff` reported `differences: 1` and named CV3 with `file_value 26, live_value 20`. The
  other four rows stayed `unchanged`. No CV was miscounted.
- `restore --dry-run` planned `counts.write: 1` for CV3 and reported `written: 0,
  verified: 0, stages_completed: []` - **the dry run wrote nothing**.
- `restore` reported `written: 1, verified: 1, stages_completed: ["A"]`, and an independent
  `cv read 3` immediately afterwards returned **26**. The value came from the file, through
  the plan, onto the decoder, and back out through a separate session.
- The decoder ended the run exactly as it entered it.

### Two defects the bench found that no test had

**A plain CV read-back was decorated with `page.not_selected`.** The M10 fix that pins every
verification read to the file's page - so a read-back cannot land on a different bank from
its write - passed the page for EVERY CV, including CV3. `service_read` emitted
`page.not_selected` for it, and an operator reading that envelope cannot tell it from a page
that genuinely did not take. Below CV257 the page argument is ignored by every layer that
handles it, so the warning reported a non-event. The emit is now conditional on the CV being
inside `INDEXED_CV_RANGE`, and the station tests that pinned the old behaviour were moved
onto an indexed CV, which is what their own docstrings had always described.

**The success envelope could not say WHICH CVs were written.** `written` and `verified` were
counts in the result envelope but lists of CV numbers in the failure details - the same names
carrying different types depending on the ending. After a command that changes a device,
"which" is the question, and `counts` already answers "how many". Both are lists now.

### The acceptance file's own bug, twice

`differences`, `written` and `verified` were all read as lists when the first two runs were
written; `differences` was a count and the other two became lists only in this session's fix.
Both failures aborted the stage AFTER the tool had already done the right thing, so nothing
was ever at risk - but the second run spent eight minutes re-reading a decoder for want of an
environment variable, and the milestone's central claim went unasserted through two runs.

The lesson is cheap to state and was expensive to learn: an acceptance assertion is code
against a contract, and the contract is readable offline - in the command's unit tests, in
`railctl schema`, or in the envelope builder itself. Guessing its shape from the prose of a
brief is not the same as reading it.

### The confirmation run — 2026-08-18, 6 min 37 s

Both fixes above were made AFTER the acceptance run that found them, so the envelope they
produce had never been seen by the hardware. A short re-run with `RAILCTL_M10_FILES` pointing
at the saved files (stage 2 skipped, 4 passed 1 skipped) settled that:

- `restore` reported `written: [3]`, `verified: [3]`, `stages_completed: ["A"]` - the CV
  numbers, not a tally. `--dry-run` reported `written: []`, `verified: []`,
  `stages_completed: []` on the same file and the same decoder.
- **No `page.not_selected` warning anywhere in the run.** Before the fix it decorated the
  CV3 read-back of every restore; CV3 needs no page, and now says nothing about one. The
  warning still fires for an indexed CV, which is what the station tests pin.
- The acceptance file passed in full for the first time. Its assertions had been wrong twice
  while the tool was right both times.

CV3 went 26 -> 20 -> 26 again, and the closing `diff` reported zero differences.

## Grouped service reads — issue #38 acceptance PASSED 2026-08-19

Three gated stages against the MS450P22 on the programming track, ten minutes end to end.
Reading eight CVs inside one service-mode session instead of one session per CV.

| stage | observable | result |
| --- | --- | --- |
| 1 | doctor probe | service encodings proven, decoder family `ms` |
| 2 | a full curated backup, timed | 77 of 77 ok, `complete: true`, **185 s** |
| 3 | the same backup as NDJSON | 79 lines, contiguous, 0 events, no silent CV |

**2.40 s per CV, down from 6.05 s.** The same 77 CVs, 466 s before and 185 s after, on the
same bench and the same decoder — 2.5 times faster.

**The file did not change.** Stage 2 compares its output against
`~/railctl-backups/loco-0003-curated.json`, the keeper backup taken on 2026-08-13 before this
change, ignoring only `created_utc` and `note`. Every other field matched, including all 77
values, all 77 statuses, the capabilities block and the encoding. This is the assertion worth
the bench time: a faster backup that reads something else is not a faster backup, and no unit
test can tell those apart.

### The rhythm is visible in the stream, and it is exactly eight

`elapsed_ms` in the NDJSON run separates into two populations with nothing in between:

| position in the group | `elapsed_ms` |
| --- | --- |
| first CV of a session | 2947 – 3063 |
| every other CV | 1481 – 1788 |

The expensive reads land at sequence 10, 18, 26, 34, 42, 50, 58, 66 and 74 — every eighth
line, without exception, which is `SERVICE_BATCH_SIZE`. Sequences 1 to 3 (CV31, CV32, CV29) are
also ~3.0 s because `backup` reads them as singletons before it can plan, and sequence 4 opens
the identity group.

So **a service read costs about 1.7 s and the session costs about 1.3 s on top of it**. The
2026-08-13 note above modelled the 6.05 s as "3.0 s read plus 3.0 s gap"; the `elapsed_ms` of
3.0 s it read that from was the read WITH its session, not the read alone. The corrected split
is what the two populations show directly.

### A session of eight answered to its last CV

Two full backups, 77 CVs each, and not one hole: `no_response: 0`, `error: 0`, and no
`service.session_close_failed` event. Before this run, four CVs in one session was the largest
number this hardware had ever been asked for (issue #22). Eight is now measured. Sixteen is
still a guess, and raising the group would save about 10 s on a 77 CV backup — not worth
another unproven session length without a reason.

### What this means for M11

A 1024 CV sweep at 1.86 s per CV (the in-group rate) is about **32 minutes**, against the
1 h 42 min the per-CV path would have cost. The >60 s confirmation still fires, and now it
quotes a number an operator can wait out.

## The first full CV sweep — M11 acceptance PASSED 2026-08-19

Three gated stages against the MS450P22 on the programming track, 41 min 41 s end to end.

| stage | observable | result |
| --- | --- | --- |
| 1 | doctor probe | all three service encodings proven, decoder family `ms` |
| 2 | the refusal | exit 2 `confirmation_required`, no file written, retry argv published |
| 3 | CV1..CV1024 swept | **1023 ok, 1 no_response**, 39 min, 2.29 s per CV |

### Everything above CV511 answered

This is the run's real finding, and it reverses an assumption the tool shipped with.
`0x63 0x16` and `0x63 0x17` — the extended reply bands for CV512..1024 — have still never
been seen, because the sweep never used the extended opcodes: with `z21_cv_opcodes` proven,
`service_read_telegram` picks the **Z21 16-bit opcode**, which carries the CV in one field
and has no band byte at all. Through that opcode every CV from 512 to 1024 produced an
answer.

Most of those answers are 0. Some are not, and they fall in blocks:

| CVs | values |
| --- | --- |
| 508–512 | 248, 248, 248, 248, 248 |
| 516, 519, 522, 525 | 202, 201, 185, 203 |
| 543–549 | 195, 128, 8, 194, 181, 8, 181 |
| 570–583 | 193, 32, 72, 197, 46, …, 196, 64, …, 214, 181, 198 |
| 744–761 | 191, 128, 8, 190, 128, 8, 194, 128, 8, 189, 181, 72, 192, 128, 8, 215, 0, 72 |
| 769–780 | 1, 127, 127, 127, 127, 1, 42, 26, 60, 30, 60, 30 |

The repeating `x, 128, 8` and `x, 181, 8` triples look like ZIMO sound-sample assignments,
which is where the MS decoder's manual puts CV744 and up. That is a resemblance, not a
verification.

**What this run did NOT establish: that any of those values is the CV it is labelled with.**
A read of a CV the decoder does not implement can return 0 just as easily, and 500-odd of
these are 0. When this run ended, nothing above CV511 had been checked against a known
quantity — the way CV396/CV397 were checked against a documented 0-29 range when the index
bank was settled.

That changed hours later. The section "A CV above 511 checked against a known value —
SETTLED 2026-08-19" below did what this run could not: a known value was written to CV523
through POM (POM covers CV1..1024 for writes) and read back over the Z21 opcode, and exactly
that row changed. So one CV up there is corroborated and the rest are not.

`HIGHEST_EXERCISED_CV` stays at 511 anyway — one checked CV out of five hundred does not
exercise the range — and the sweep still warns, but the warning no longer says nothing up
there has been checked. It says the range answered on this bench through the Z21 opcode,
names CV523 as the one corroborated value, and calls the range thinly measured rather than
unmeasured. It also keeps naming the opcode, because a sweep with only `service_ext_cv`
proven uses the extended opcodes, whose reply bands are still unseen.

### CV100 did not answer, and only CV100

One `61 13` in 1024 reads, at CV100, with 1023 neighbours answering — including CV99 and
CV101. Not yet reproduced; it may be a genuine non-acknowledgement for that CV or a single
transient. Worth one targeted re-read before it is called either.

### Timing

39 minutes for 1024 CVs is **2.29 s per CV**, against the 2.4 s the up-front estimate quoted
and the 2.40 s measured over the 77-CV curated backup. The constant is well calibrated for a
long run.

The estimate revised after the first ten CVs said **3.56 s per CV, 1 h 1 min** — 56 % over
the truth. Those first ten rows are the three singleton reads (CV31, CV32, CV29, one session
each) plus the identity group, so they carry all of the run's fixed cost and none of the
amortisation. The periodic progress lines, which re-estimate from the running rate every 32
CVs, converged instead: 43 min at CV32, 35 min at CV128, and 39 min actual. The early
revision is honest about what it measured; it is just measuring the least representative
part of the run.

### The curated values did not move

All 77 CVs from `~/railctl-backups/loco-0003-curated.json` appear in the sweep with the same
name and the same value. The wider net changed nothing about what the known CVs say, which
is what tells a working sweep from one reading off by an index.

### What JMRI says about the sweep — 2026-08-19, documentary, not measured

Everything in this subsection comes from reading JMRI's source and decoder definitions
(`~/Developer/Personal/reference/JMRI`), not from this bench. It is recorded here because
it bears directly on the two open questions the sweep raised, but it is a second opinion
from a document, and this file's authority is measurement.

**CV100 is a live measurement, which is why it does not answer.** `xml/decoders/zimo/
CV7-CV102_MS-MN-FS.xml`, included by the MS450's definition, has CV100 as `Current
asymmetry voltage`, `readOnly="yes"`, "the asymmetry the decoder measures right now, in
tenths of a volt. Read on the main to set the ABC threshold in CV #134." A service-mode
read verifies a value with acknowledgement pulses and can only succeed if the value holds
still; a CV holding whatever the decoder is measuring at that instant has no reason to,
and on the programming track there is no asymmetry to measure at all. The `61 13` is the
honest answer, not a fault. Prediction, unverified: it fails identically on every attempt.

**The high CVs decompose correctly under JMRI's definitions.** Three checks, in
increasing order of what they rule out:

1. `Z21XNetMessage.getZ21ReadDirectCVMsg` builds the identical telegram to
   `cmd_z21_cv_read`, offset and 16-bit split included.
2. `Z21XNetProgrammer.message` rebuilds the echoed CV from both bytes and discards a
   reply that does not match, exactly as `CvMatcher` does. Its `getCanRead` returns true
   for any CV in direct mode - "z21 allows us to specify the CV in 16 bits."
3. The values themselves land where the definitions say. CV508-512 (Swiss Dimming 1-5,
   low three bits mode and high five bits brightness) all read 248 = mode `normal`,
   brightness 31 of 31. CV516/519/522/525 are the F2-F5 sound samples and hold sample
   numbers. **CV746, 749, 752, 755, 758 and 761 are flag bytes whose only documented bits
   are 3 (`Stand`) and 6 (`Drive`), and every one of them read 8 or 72** - those two bits
   and nothing else, six times over. CV527 does the same one block earlier.

The third check is the one that tests addressing rather than encoding: a read landing on
the wrong CV would have to preserve a three-CV repeating structure and still put only
documented bits in only the flag positions.

What this does NOT establish: that a CV which answered `0` is implemented at all. About
500 of them read `0`, and an unimplemented CV returning `0` is indistinguishable from one
holding `0`. `HIGHEST_EXERCISED_CV` stays at 511 and `backup --all` keeps warning. The
definitive test is still a known value written over POM and read back over the Z21 opcode
(issue #43).

**Control, below the boundary:** JMRI gives CV134 `Asymmetrical DCC Threshold` a default
of 106, and the sweep read 106.

## CV100 does not acknowledge, reproducibly — SETTLED 2026-08-19

Four runs against the MS450P22 on the programming track, immediately after the sweep
first found it.

| run | command | CV99 | CV100 | CV101 |
| --- | --- | --- | --- | --- |
| 1-3 | `cv read 99-101 --mode service` | ok, 0 | **61 13** | ok, 0 |
| 4 | `cv read 100 --mode service` | - | **61 13** | - |

Runs 1 to 3 read all three CVs **inside one service-mode session**, which is what makes
them worth more than three separate reads: the neighbours answering in the same session
rules out the session, the gap, the wheel contact and the track. The silence belongs to
CV100 and to nothing else around it. Run 4 removes the last variable - CV100 was second
in the group each time - by reading it alone: same `61 13`, after the session-gap retry
had already run.

So the answer is stable and CV-specific. It is not a transient, and the sweep's single
hole was not a flake.

**Why**, from JMRI's ZIMO definition rather than from this bench (see the documentary
subsection above): CV100 is `Current asymmetry voltage`, read-only, "the asymmetry the
decoder measures right now, in tenths of a volt". A service-mode read is a sequence of
verifications the decoder answers with current pulses, and it can only succeed if the
value holds still throughout; a live measurement has no reason to, and on the programming
track there is no asymmetry to measure at all. That mechanism is consistent with
everything measured here and is not itself proven here - what is proven is that CV100
never answers and its neighbours always do.

**What the tool does with it is already right.** `no_response` in a backup, `decoder_no_ack`
as a single read. The decoder genuinely did not acknowledge; recording anything else would
invent a value.

*Amended after `decoder_no_ack` became retryable.* The paragraph above was written when
that code exited 9 with `retryable: false`. It now exits **7** with `retryable: true`,
because for most missing acknowledgements a rerun is the measured remedy (the session gap
above; a PIKO decoder that acknowledges about half its reads). For CV100 that answer is
wrong in the one way this section proves: `cv read 100` will exit 7 every time, and a
caller that retries on 7 without a limit never stops. The tool cannot fix that from inside
one run - a single `61 13` from CV100 and a single `61 13` from a flaky read are the same
bytes - so it states the bound instead of pretending to know: the hint, exit code 7's
sentence in `--help` and the `decoder_no_ack` row of `railctl schema` all say to retry a
few times and then treat the CV as unknown, and the read's hint lists "a CV that holds a
live measurement and never acknowledges a read" among its candidates. `details.attempts: 2`
says railctl's own gap-waited retry already failed; it does not turn `retryable` off, since
on the PIKO two misses in a row is one run in four. The same CV inside `cv read 99-101` is
a `failed` row under exit 8, as before: there the neighbours answered and the run has a
result to deliver. Not re-measured on the bench for this amendment; it describes what the
code publishes for the bytes recorded above.

One wart, worth its own issue: the `61 13` hint says to check the wheel contact and warns
about the 750 mA programming output. In run 1 to 3 two other CVs answered in that same
session, so contact and current cannot be the cause, and the advice sends an operator to
look at the track for a decoder that is talking to them.

## A CV above 511 checked against a known value — SETTLED 2026-08-19

The sweep established that every CV from 512 to 1024 answers. It did not establish that
the answers belong to the CVs they are labelled with, and roughly 500 of them are zeroes
that an out-of-range read would also produce. This settles that, for one CV, by putting a
known value there through a **different opcode family** than the one that reads it.

The locomotive has no speaker fitted, so the planned listening test (CV523 is "Volume on
Key F4" in JMRI's ZIMO definition) could not run. The cross-encoding half does not need
one.

| step | track | what | result |
| --- | --- | --- | --- |
| 1 | prog | `cv read 513-530 --mode service` | baseline, 18 of 18 ok, CV523 = 128 |
| 2 | main | `cv write 523 20 --track main --address 3 --no-verify` | sent blind; POM has no feedback |
| 3 | prog | `cv read 513-530 --mode service` | **exactly one row changed: CV523, 128 -> 20** |
| 4 | prog | `cv write 523 128 --track prog --verify` | `verified: true` |
| 5 | prog | `cv read 513-530 --mode service` | identical to the baseline, no differences |

The write went out as POM (`E6 30`, ten-bit, zero-based) and the read came back as the Z21
opcode (`23 11`, sixteen-bit, zero-based). Two encodings with different field layouts agree
on which register is CV523, and CV523 is above the boundary the sweep's warning is about.

**Reading a RANGE rather than the single CV is what makes step 3 evidence.** A blind write
that landed somewhere else would show up as a change at the wrong number; a check of CV523
alone would have missed it. Nothing outside the target moved.

### The same two encoders agree with JMRI

The bench cannot rule out both of our encoders sharing a compensating error. A third
implementation can. JMRI's `XNetMessage.getWriteOpsModeCVMsg` and
`Z21XNetMessage.getZ21ReadDirectCVMsg` produce the same bytes as ours - for CV523 the POM
address bytes are `EE 0A` from both, and the Z21 read is byte for byte identical
including the zero-based offset. JMRI reaches the POM bytes by a different route
(`((cv - 1) & 0x0300) / 0x00FF` for the high bits, `(cv & 0xFF) - 1` for the low byte),
and the frames still match at every value tested, boundaries included. For a shared error
to explain the bench result, the same compensating error would have to exist in JMRI's two
encoders as well.

One difference is real but harmless: at CV256, 512, 768 and 1024 JMRI's low-byte
expression yields `-1`, which its own `setElement` stores unmasked. It reaches the wire
correctly anyway - the traffic controller casts to `byte`, and the parity XOR is masked -
but the monitor displays those writes as "CV 0". Reported upstream as JMRI issue #15399
and FIXED there on 2026-08-22. Our `pom_cv_fields` computes `(cv - 1) & 0xFF` and never had
the intermediate.

Worth keeping the distinction the report rested on: the bytes JMRI put on the wire were
right all along, and only the monitor's rendering of them was wrong. That is why this
paragraph never weakened the cross-check above - a display bug in the third implementation
cannot make its encoders agree with ours by accident.

### What is still open

That a CV which answered `0` is implemented at all. That is the ordinary silence-versus-zero
ambiguity and it applies at every CV number, not only above 511 - it is not a property of
the high range and no read can settle it.

## Linux enumerates the same three CDC functions under different numbers — SETTLED 2026-10-14

Bench: WSL2 (Ubuntu 24.04) with the station forwarded from the Windows host by `usbipd` over
`vhci_hcd`. One composite USB device, `03eb:245a`, "YaMoRC YD700x MultiBus Command Station",
USB serial `7010A0001194`, three CDC-ACM functions.

| `/dev/serial/by-id/usb-YaMoRC_YD700x_MultiBus_Command_Station_7010A0001194-…` | node | dmesg | bus |
| --- | --- | --- | --- |
| `-if00` | `ttyACM0` | `cdc_acm 1-1:1.0` | LocoNet — **inferred from interface order, not measured** |
| `-if02` | `ttyACM1` | `cdc_acm 1-1:1.2` | **XpressNet — handshaked, see step 3** |
| `-if04` | `ttyACM2` | `cdc_acm 1-1:1.4` | YD.Control telemetry — **measured, see step 4** |

Only two of those three bus identities were measured. `-if02` answered the version request;
`-if04` produced the ASCII stream (step 4). `-if00` is positional inference: LocoNet is recorded
as silent on the macOS bench, so listening to it cannot confirm anything, and nothing was sent
to it.

**The numbering is the trap, and it is worth stating twice.** macOS names a node after each
function's CDC *data* interface — 1, 3, 5 — which is where `/dev/cu.usbmodem*3` came from.
Linux's `by-id` names it after the function's *control* interface — `if00`, `if02`, `if04`. The
XpressNet function is the middle one on both, so macOS `…43` and Linux `-if02` are the same
wire, and a glob written `-if03` matches nothing at all. dmesg's `1-1:1.0` / `1-1:1.2` /
`1-1:1.4` is a third view of the same three numbers.

| step | command | result |
| --- | --- | --- |
| 1 | `ls -l /dev/serial/by-id/` | the three symlinks above |
| 2 | `glob.glob("/dev/serial/by-id/usb-YaMoRC_YD700x*-if02")` | exactly one path |
| 3 | `railctl --target serial:<that path> version` | XpressNet **4.0**, command station id **0x12** (18), four runs of four |
| 4 | `Link.open()` against the `-if04` node (M4 acceptance, up to five attempts, stops once bytes are dropped) | `PortNotXpressNet`, `frames_ok=0`, first bytes `59 44 2E 51 3A 56 0D`. Two runs: 5 attempts / `bytes_dropped=7`, and 1 attempt / `bytes_dropped=35`, which 2026-11-10 measured directly as one query plus one banner, 7 + 28 bytes, rather than five queries |

Step 3's bytes are the ordinary handshake: `21 21 00` out, `63 21 40 12 10` back — byte for byte
what this file records for the macOS bench on 2026-08-04, through a different kernel and a
different driver.

Step 4 is what identifies `-if04` rather than assuming it. `59 44 2E 51 3A 56 0D` is `YD.Q:V\r` —
ASCII, not XpressNet — the longer run decodes further as `[CS0] V:8.2.8 7010A00011…`, the
station's own firmware banner — and `frames_ok=0` is the measurement that no amount of that
stream ever assembles into a frame. Same verdict as the macOS `…45` node, through a different
kernel.

The 35-byte run is **one query plus one banner line**, not five queries: `YD.Q:V\r` is 7 bytes
and the banner elided above is 27, which is what a single 2.0 s window can hold. Reading 35 as
five 7-byte arrivals makes it look like 76 s of stream compressed into 2 s, and from there like
evidence that usbip distorts timing. It is not. Nothing in this file casts doubt on the Linux
timing, and the banner itself has not been seen since — see "The telemetry stream is a repeated
query at a measured 15.3 s period" below.

`bytes_dropped` is not a constant and must not be read as one: the test stops as soon as the
counter moves, so it reports however much of the stream happened to arrive in the window it
needed. `frames_ok` is the load-bearing half, which is why the acceptance test asserts that and
not the byte count.

`os.open` follows the symlink, so the serial transport needed no change: a `by-id` path opens the
`ttyACM` node behind it and the line settings are applied to that node. One macOS invariant does
**not** survive the crossing, and it is recorded here rather than left implicit: "`/dev/cu.*`,
never `/dev/tty.*`" has no Linux equivalent, because a `ttyACM` node has no call-out twin. On
Linux the open does not block on carrier for a different reason — `O_NONBLOCK` on the open plus
`CLOCAL` in `cflag` — and four opens of four returned immediately.

With no serial device attached, udev removes `/dev/serial/by-id/` entirely rather than leaving it
empty, so on a machine that has never seen a YD7010 the Linux pattern matches nothing and the
answer is `PortNotFound`. That is the same answer the macOS pattern gives there, reached without
a special case.

### The three-outcome discipline survives the Linux path, with nothing on the track — 2026-10-15

The first `doctor` run on Linux, and the first anywhere with the locomotive lifted off both the
main and the programming track — so every decoder-dependent probe had nothing to answer it.
`railctl doctor --address 3 --no-save --format json`, exit 0:

| | |
| --- | --- |
| capabilities | 2 `true`, **0 `false`**, 9 `null` |
| checks (14) | 5 `ok`, 2 `skip`, 7 `unknown`, **0 `fail`** |
| verdict | "Primary CV path: unknown (re-run the doctor to establish this)" |
| layout | `energised: false`, `hold_applied: false`; status `0x06` before and after |

The `null` capabilities are exactly the decoder-dependent ones — `pom_read`,
`pom_read_provenance`, `pom_result_channel`, `pom_echo_zero_based`, `service_direct_cv`,
`service_ext_cv`, `z21_cv_opcodes`, `loco_address_threshold`, `status_bit_order` — and the
`unknown` checks are D3–D7, D9 and D10. The two `true` values, `single_function_cmd` and
`function_groups_4_5`, are station capabilities that need no decoder. So an absent decoder was
recorded as "not established", never as "cannot", which is the distinction this file exists to
protect, measured here against an instrument that had nothing to measure.

`--no-save` was honoured (`saved_to: null`, nothing written to the config directory), and the
run energised nothing: no `--power-on` was passed, and the status byte was `0x06` on both sides.

### Two railctl processes can hold the same port, and the second one looks like a slow station — FOUND 2026-10-15

Measured while trying to watch broadcasts: `railctl monitor` was left running and a second
`railctl status` was issued against the same `auto` target.

| | |
| --- | --- |
| expected | `port_busy` — "another process holds it", exit 7 |
| measured | `link_timeout`, exit 7, `retryable: true` |

Both opens succeeded. Nothing on this platform makes the second one fail: `os.open` on a
`ttyACM` node is not exclusive unless the opener asks for it with `ioctl(TIOCEXCL)`, and
railctl does not. So the second process wrote its telegram, the first consumed the reply, and
the second waited out its budget and reported silence.

Two consequences, and the second is the interesting one:

- The LI-USB one-command-in-flight rule is enforced **within** a process, by the lock in
  `link.py`, and not **across** processes. Nothing warns an operator who runs two at once.
- `PortBusy`'s published summary opens with "another process holds it", and on this bench no
  process ever does. A second railctl is reported as a timeout instead, which is retryable and
  true in the sense that the other process will eventually finish — but the diagnosis points at
  the station rather than at the other invocation.

`TIOCEXCL` after open is the POSIX mechanism that would make the second open fail with `EBUSY`,
which is what `PortBusy` already claims to mean. It is deliberately **not** changed here: it
alters the serial layer on both platforms, it cannot be verified on the macOS bench from this
one, and it would newly break anyone deliberately running a reader alongside another tool.

### What this does NOT establish

- That railctl works on bare-metal Linux. Every Linux byte above went through usbip. The
  kernel's CDC-ACM driver is the same either way, which is an argument and not a measurement.
- Anything about the decoder-dependent checks themselves. They were `unknown` because nothing
  was on the track; this run says the verdict is honest, not that the probes work.
- That `monitor` decodes a broadcast on Linux. It opens the port and waits, and on this bench
  nothing ever broadcast while it watched: the state changes that would provoke one come from
  `railctl` itself, and a second `railctl` on the one XpressNet port corrupts the session, as
  above. The M6 acceptance test gets around this by asking a human to press the station's own
  STOP button. `monitor`'s decode path is therefore still unexercised on Linux.
- That `port_busy` is reachable at all on this platform. Two concurrent opens succeed, and the
  errnos that remain in its branch are the ones nothing was observed to produce.
- That `-if00` is LocoNet. Nothing was sent to it; the identity is interface order plus the
  macOS port map.
- That one unit generalises to the `usb-YaMoRC_YD700x*` pattern the code now ships. One
  station, serial `7010A0001194`, one firmware. The `YD700x` wildcard is a guess about a
  product family, narrowed by the handshake as every pattern here is.
- That udev's by-id naming is stable across distributions and udev versions. It was read on one
  Ubuntu 24.04 under WSL2.
- That `O_NONBLOCK` plus `CLOCAL` substitutes for the macOS `cu` invariant anywhere but this
  bench. "Four opens of four returned immediately" is four opens on one machine, and spec line
  202 now states it as an invariant on the strength of that.

## The first exchange after a fresh usbipd attach answers 61 80 — FOUND 2026-10-14, cause NOT established

Reproduced twice, both times on the first command after a fresh `usbipd attach`:

| attempt | command | reply | outcome |
| --- | --- | --- | --- |
| first | `railctl --target serial:…-if02 version` | `61 80 E1` | **failed**, `PortNotXpressNet` |
| every one after | the same command | `63 21 40 12 10` | XpressNet 4.0, id `0x12` |

`61 80` is Transfer Error, and the direction matters: it is the station reporting that **our**
telegram did not reach it intact. The reply itself is well formed, with a correct `E1` XOR — but
that constrains the reply only. A clean `E1` is not evidence that nothing was corrupted; the
content of the reply is evidence that something was.

**Why the tool failed on it instead of resending.** `Link.request()` already treats `61 80` as
resend-and-continue, and the comment on `_RETRY_PREFIXES` gives the reason: every command this
tool sends is idempotent. `Link.open()`'s handshake did not go through `request()` — it checked
the reply header against `0x63` directly and raised `PortNotXpressNet`. So the one exchange in
the whole tool that could not tolerate a Transfer Error was the first one it ever sends, and the
error it raised asserted that the port is not an XpressNet port, which is a `false` verdict built
from a reply this project classifies as no answer either way. Corrected in the same series as
this measurement: the handshake now retries under the existing `MAX_RETRIES` bound and reserves
`PortNotXpressNet` for a reply that is not transient.

### A 50 ms gap before the resend is answered where no gap is not — FOUND 2026-10-14, mechanism NOT established

Adding the retry was not enough, and the way it failed is worth keeping: it fired, counted
itself, and still failed. The wire log of a first `railctl version` after an attach, with the
retry in but no wait:

```
TX FF FE 21 21 00          attempt 1
RX FF FE 61 80 E1          Transfer Error
TX FF FE 21 21 00          the resend
                           nothing, for the whole 2.0 s handshake budget
```

`requests=2 retries=1 timeouts=1` — the retry worked exactly as written and the station simply
did not answer. Three fresh attaches, one variable changed in each:

| before the resend | reply to the resend |
| --- | --- |
| nothing, sent immediately | **none**, 2003 ms, the full budget |
| `flush_input()` then immediately | **none**, 2011 ms |
| a 50 ms wait (`SETTLE_TIME`) | `FF FE 63 21 40 12 10` in **2 ms** |

What that supports, and no more: waiting 50 ms changed the outcome; flushing without waiting did
not; flush-plus-wait was never tried, so "the buffer does not matter" is known only at wait = 0.
One trial per condition, in a system whose own documented behaviour is attach-to-attach
non-determinism — the least forgiving place for single-shot cells.

**An earlier version of this section claimed the gap explains why a *second invocation* always
worked, and that was wrong.** A second invocation sent one telegram and succeeded; it never
received a `61 80`, so no resend and no gap were involved. And if the rule were "50 ms of quiet
since our last telegram", the very first exchange after an attach — preceded by no telegram at
all — would be the one exchange that could never fail, where in fact it is the only one that
does. The two observations do not reduce to one mechanism, and the inference is withdrawn. What
the data supports is narrower: the failure is scoped to the first exchange after an attach,
which is why a later invocation never saw it, and separately a resend with no gap goes
unanswered.

`SETTLE_TIME` already existed for `send_no_reply` and is now also the handshake's resend gap.
With it in place, the first `railctl version` after a fresh attach answers XpressNet 4.0 and
command station id `0x12` with no `--target` and no config file.

### What the gap does NOT establish

- Why the station needs it. 50 ms is the first value tried and it worked; the threshold was not
  bisected, and nothing says whether the station is busy, the usbip round trip is settling, or
  `cdc_acm` is. A value that works is not a mechanism.
- That the live variable is the gap since *our last write* rather than the time since the attach
  or the enumeration. Each row above is a different fresh attach, and the row that succeeded is
  also the row whose resend happened latest in absolute time after its attach. Those two
  explanations are not separated by these trials — which is the same separation the section
  above says two observations on one transport cannot make.
- That the input buffer is irrelevant when a gap IS taken. Flush-plus-wait is the untried cell.

**The transport caveat, stated plainly.** The only Linux bench is WSL2 with the device forwarded
by `usbipd` over `vhci_hcd`. A usbip round trip is not a plain CDC-ACM open: the first URB after
an attach crosses a network transport that has itself just come up. So "Linux answers `61 80`
first" is **not** what was measured. What was measured is "this WSL2-plus-usbipd bench answered
`61 80` on the first exchange after each attach, twice". Whether the trigger is the attach, the
enumeration, or simply the first open of a session cannot be separated by two observations on one
transport. Bare-metal Linux has not been tried by anyone, and no macOS open has ever shown this
reply.

**A neighbour worth comparing it against, and it is a different anomaly.** The M1 probe carries
`DISCOVERY_ATTEMPTS = 2` for something measured on **macOS** on 2026-08-04, with no usbip
anywhere: the first exchange after the device enumerates can take over 1.5 s where every later
one answers in under 300 ms. That is a *latency* anomaly, not a `61 80`. Same position in the
sequence, different symptom. They are placed side by side here for whoever investigates the
cause, not as evidence that they are one phenomenon.

### What this does NOT establish

Whether the cause is Linux, usbip, the station, or the first open of any session. Separating them
needs a second Linux host with the station plugged in directly.

## `monitor` decodes a station-generated broadcast on Linux — SETTLED 2026-10-19

The gap recorded under the Linux enumeration — that `monitor` had been seen to open the port and
wait, but never to decode anything there — is closed. Measured on the merged `main` (87ea190),
station attached over usbipd/WSL2, nothing on either track.

`railctl monitor --limit 4 -vv --format ndjson` was left listening and the operator pressed the
station's own **STOP** button three times. That is the point of the exercise: the event comes
from the station, not from `railctl`, so no second process contends for the one XpressNet port.

```
TX  FF FE 21 21 00
RX  FF FE 63 21 40 12 10
RX! FF FD 61 00 61
RX! FF FD 61 00 61
RX! FF FD 61 00 61
{"type":"event","sequence":0,"name":"power.off","detail":"track power turned off","payload":{"telegram":"61 00 61"}}
{"type":"event","sequence":1,"name":"power.off", ...}
{"type":"event","sequence":2,"name":"power.off", ...}
```

Each run was terminated externally: `timeout 75` sent SIGTERM because the `--limit` was never
reached. Two things follow, and the first was initially written down wrongly here. **No exit
code was captured.** The harness read `$?` after a pipe into `sed`, so the "exit 0" it
printed is `sed`'s and says nothing about `railctl`. **And no `summary` line was emitted**,
which is consistent with a killed process rather than a completed stream — so the ndjson
stream contract that `test_m6_acceptance.py` stage 3 accepts was NOT exercised by these runs.
What they measured is the decoding of the frames, and that alone.

Two separate facts, and they are worth keeping apart:

- **The decode path works on this platform.** Three unsolicited frames arrived with the `FF FD`
  broadcast prefix rather than the `FF FE` reply prefix, were framed correctly, and were named
  `power.off` with the telegram carried in the payload. This is the half that was unmeasured:
  what differs between macOS and Linux here is the *read* path in `serial_posix.py` —
  `O_NONBLOCK` behaviour, short reads, whether a CDC-ACM node can deliver one frame in more than
  one chunk. What is distinctive about `monitor` is narrower than "the only command that meets
  an unsolicited frame": `src/railctl/station/facade.py`'s `_settle_power` records from
  2026-08-05 that this station answers `21 80`/`21 81` with a generic ack and sends `61 00`/
  `61 01` as unsolicited broadcasts of their own, so a `power on` meets `FF FD` frames too.
  `monitor` is the only command that reads when it has sent nothing at all, so no request in
  flight anchors the read.
- **All three broadcasts this station raises on its own decode here, and which one a button
  produces is decided by the panel state it is pressed from.** Five runs:

  | button | panel and power before the press | status | after | broadcast |
  | --- | --- | --- | --- | --- |
  | red | red (inferred from `0x06`, not observed), power off, no hold | `0x06` | `0x06`, unchanged | `61 00` x3, `power.off` |
  | red | flashing green, power on, held | `0x05` | `0x07`, power cut, hold still set | `61 00` x3, `power.off` |
  | red | **steady green, power on, released** | `0x04` | **`0x05`, voltage KEPT, hold set** | **`81 00` x3, `loco.emergency_stop`** |
  | green GO | red, power off, no hold | `0x06` | `0x04`, powered and released in one step | `61 01`, `power.on` |
  | **GO, red, GO** | red → steady → flashing → **steady** | `0x06` | **`0x04`** | **`61 01` x3, `81 00` x3, `61 01` x3** |

  The operator read the panel independently on runs 2 and 3, and it agreed with the status byte
  both times. On run 2 `railctl power on` left the station blinking green, which is `0x05` —
  voltage present and every locomotive held — and the red button was pressed from there. On
  run 3 the panel was steady green before the press and began flashing after it, `0x04` to
  `0x05`, with voltage present throughout.

  **The panel rule is confirmed in both directions, and it was already recorded.**
  `tests/hardware/test_m6_acceptance.py` records from macOS on 2026-08-10 that the buttons
  *move* the panel one step rather than setting it, red degrading green-steady →
  green-flashing → red: a press from flashing cuts power and broadcasts `61 00`, a press from
  green-steady raises an emergency stop with the voltage still on and broadcasts `81 00`. Runs
  1 and 2 started below green-steady and produced `61 00`; run 3 started at green-steady and
  produced `81 00`. The first draft of this section mistook runs 1 and 2 for a fact about the
  button and is corrected here rather than quietly. The same file records both broadcasts
  arriving three times each (measured 2026-08-06), which is what all three runs saw, so the
  repeat count is not a new finding either.

  **Run 4 used the green GO button and confirms the other half of the panel rule**: green
  jumps straight to green-steady rather than stepping, taking `0x06` to `0x04` in one press —
  powered and released together — and broadcasting `61 01`, decoded as `power.on`. Only one
  frame was read, because `--limit 1` ended the run on it. **Run 5 then settled what that could
  not**: `61 01` arrives three times like the other two, seen twice in one run, so the single
  frame was an artefact of the limit rather than of the station.

  **Run 4 also exercised the ndjson stream contract, which runs 1 to 3 could not.** It ended
  on its own `--limit` instead of being killed, so `railctl`'s exit code was a real 0 — read
  without a pipe this time — and the stream closed itself:

  ```
  {"type":"event","sequence":0,"name":"power.on","detail":"track power turned on","payload":{"telegram":"61 01 60"}}
  {"type":"summary","sequence":1,"count":1,"complete":true,"exit_code":0}
  ```

  One object per line, sequence numbers from 0 with no gaps, `summary` last with
  `complete: true` — the contract `test_m6_acceptance.py` stage 3 accepts, now seen on Linux.

  **Run 5 closed the half of the panel rule nothing had measured.** Runs 1 to 4 never pressed
  green from the flashing state, so "green always jumps to green-steady" rested on M6's
  wording rather than on an observation of that transition. The operator ran GO → red once
  → GO by hand, with `railctl` sending no power telegram at all, and the stream was
  `61 01` x3, `81 00` x3, `61 01` x3, ending at `0x04`. So green does jump to steady from
  flashing, and the claim is measured in both directions on this platform.

  **Two things the panel does not tell you, both worth knowing before trusting the LED.**
  Red *saturates* rather than stepping: from red it stays red, as run 1 shows, and still
  broadcasts `61 00` rather than doing nothing. And the LED has three states where the status
  byte has at least four: `0x04`, `0x05`, `0x06` and `0x07` were all observed, and "red" is
  `0x06` or `0x07` depending on whether the hold bit was left set underneath. Run 1 ended at
  `0x06` and run 2 at `0x07`, and the panel rule puts both at red — but **the LED was not
  read at the end of either run**, so that the two bytes sat behind one indistinguishable
  panel follows from the rule rather than from an observation. Stated that way deliberately:
  the conclusion that the LED is a lossy view of the status byte is an inference from three
  panel states against four measured bytes, not a sighting of one LED over two bytes. Lines
  67-68 of this file make the same point about `0x04` and `0x07` not distinguishing the bit
  orders.

  The first run was gated on not knowing the panel rule: had the button toggled power *on* from
  `0x06`, the automatic start mode would have resumed a locomotive's stored speed instantly
  (issue #14), which is why both tracks were cleared before anything was pressed.

- **`power off` does not clear the hold, so returning the bench to a released-off state needs
  the full cycle.** Measured while restoring after run 3: `power off` from `0x05` gives `0x07`
  — track dead with the hold still set under it, the state already recorded for the M6
  acceptance run — and only `power on` → `power resume` → `power off` returns `0x06`
  (`0x07` → `0x05` → `0x04` → `0x06`). The hold can only be cleared while the track has
  voltage. This bench's resting state is `0x06`, where the macOS bench's is `0x07`, so a
  restore script written for one leaves the other wrong; the short `power off` was used twice
  here before this was understood. The complement was then measured on run 4: from `0x04`,
  where no hold is set, `power off` alone does return `0x06`. So the full cycle is needed only
  when restoring from a held state, and the rule is about the hold bit rather than about
  `power off`.

### What this does NOT establish

- **That the locomotive speed broadcasts decode on Linux.** All three broadcasts this station
  raises on its own — `power.off`, `power.on` and `loco.emergency_stop` — were decoded
  here, so the gap #70 recorded is closed. The speed broadcasts were not seen and could not
  be: they need a locomotive on a powered track, and both tracks were deliberately cleared
  for every run above.
- **Anything about bare metal.** Every byte here still went through usbip.

## The macOS acceptance port shape is confirmed by live measurement — SETTLED 2026-11-10

The `darwin` row of `tests/hardware/ports.py` was asserted from this file rather than from a
live handshake. PR #67 shipped that knowingly and recorded it in the PR body — which is the one
place this project has argued nobody greps, and a grep of `docs/`, `tests/`, `README.md` and
`CLAUDE.md` for the gap duly returned nothing. Closed now, on the Mac with the station
physically attached to it:

| step | result |
| --- | --- |
| `ls -l /dev/cu.usbmodem*` | `…7010A00011941`, `…7010A00011943`, `…7010A00011945` |
| `railctl version` | `XpressNet 4.0 (Z21)`, command station id 18 |
| `auto` picked | `/dev/cu.usbmodem7010A00011943` |
| version telegram | `63 21 40 12 10` |
| M4 acceptance, that file alone | **3 passed** |

The telegram is byte for byte what this file records for the macOS bench on 2026-08-04 and for
Linux on 2026-10-14: three benches, two kernels, one answer. The **shape** assertion is what
mattered, because a glob that matches exactly one node cannot certify itself — prefix
`/dev/cu.usbmodem` and suffix `3` were both checked against the table, so `auto` picking *a*
node is no longer the same claim as `auto` picking the *right* node.

### What this does NOT establish

- **That the third M4 test was reliable here.** It passed, and on the same bench on the same day
  it also failed with byte-identical code. It passed on a phase, not on a margin; see the next
  section.
- **Bare metal on either platform.** Unchanged.

## The telemetry stream is a repeated query at a measured 15.3 s period — SETTLED 2026-11-10, the change from August NOT established

Measured on the macOS bench, station on its own supply, **track dead (`0x06`) with no locomotive
on either track**, by a raw `os.open()` plus `termios` raw-mode listen driven by `select()` — no
`railctl`, no `Link.open()`, no handshake, so nothing of ours perturbed the stream, and the
chunk boundaries are arrivals rather than line-discipline buffering. 300 s continuous, not
windowed.

| | |
| --- | --- |
| arrivals | 20 |
| bytes | 140 — every arrival exactly 7 |
| content | `59 44 2E 51 3A 56 0D`, i.e. `YD.Q:V\r`, all 20 times |
| first arrival | 4.95 s into the listen |
| period | **15.3084 s** (19 gaps; last minus first = 290.86 s) |
| firmware banner | **not once** |

The period is a crystal rather than a software timer: the 19 gaps hold to within 0.05 s across
290 s, about 170 ppm, where a `sleep` loop would jitter and drift. One caveat on how that was
reported, now rested on measurement instead of a guess about the reporting script. The gaps are
**not** identical: the seven later measured on Linux span 6.1 ms, 15.3034 to 15.3095, which is
the scatter real USB arrivals carry. An earlier version of this paragraph explained an apparent
gap-to-gap equality by inferring that the differences had been printed from timestamps rounded
to 0.01 s. The session that produced them reports that its script computed from full-precision
timestamps, so **that inference is withdrawn** — it was a claim about another session's tooling,
not a measurement. What stands either way: per-gap equality is not the basis of the stability
claim, the 290.86 s span is.

**The interval does not depend on track power.** Two 30 s windows taken before the long listen,
one per state, each giving 14 bytes in 2 arrivals of `YD.Q:V\r`:

| track | status byte | arrivals at |
| --- | --- | --- |
| dead | `0x06` | 9.36 s, 24.67 s |
| live | `0x04` | 8.81 s, 24.12 s |

The within-window gap is 15.31 s in both, which is the long listen's period reproduced in each
state, so the power independence is not merely a byte count coming out equal twice. The
acceptance test therefore needs neither track power nor a locomotive — which it was already
written to assume, and which is now measured rather than assumed.

### What changed between August and now

`YD.Q:V` reads as a YaMoRC **query** for a version — `YD` the vendor prefix, `Q` query, `V`
version, `\r` terminating — and interface 5 is the port the vendor's own YD.Control application
speaks to, so it is an application port rather than a stream meant for passive listening.

What the three benches recorded:

| | 2026-10-14, Linux | 2026-11-10, macOS | 2026-11-10, Linux | 2026-11-11, macOS |
| --- | --- | --- | --- | --- |
| `YD.Q:V\r` | yes | yes, 20 times in 300 s | yes, 15.30777 s mean | yes, 15.30839 s over 46 gaps |
| `[CS0] V:8.2.8 …` banner | **emitted** | **not once in 300 s** | **emitted, in 3 of 7 attach cycles** | **not once in 7 attach cycles** |

The fourth column arrived a day later and is the subject of its own section below. The third
column's figure was also wrong here until then — it read 15.3079 s, the mis-rounded mean that is
corrected further down this section.

The third column was added later the same day, and it **withdraws a claim this section used to
make**. The banner's absence from the macOS listen was read here as the station's behaviour
having changed inside four weeks. It had not: the banner is still emitted, measured on the Linux
bench that same day. What varies is whether a given port open finds one waiting — and absence is
the common case even on a bench where it demonstrably appears minutes later, so one 300 s listen
seeing none was never evidence that the station had stopped.

Against the figures the M4 docstring carried for 2026-08-05: 18.47 bytes per second then against
0.467 now, 23.1 bytes per arrival then against 7.0 now, mean gap 1.27 s then against 15.31 s now.
Both the cadence and the content changed, so this is not one phenomenon called "less often".

Two readings were open. **The firmware one is now closed by measurement**, read from the
vendor's own configuration tool on 2026-11-10 (`USB 2.0` → `USB Properties`, the screen the
manual documents on page 26):

| field | value |
| --- | --- |
| serial of the connected YD7010 | `7010A0001194` |
| YD7010 version | **8.2.8** |
| latest version bundled with the tool | 8.2.8 |

The 2026-10-14 banner read `[CS0] V:8.2.8 7010A0001194` — the same serial and the same version,
so this is one quantity read twice, four weeks apart. **The firmware did not change.** The tool
also bundles the identical version, so no update was pending and none was offered or declined.
This reading was opened in order to explain a change which, as the third column above now
records, did not happen. The measurement is kept because it stands on its own and because the
banner's version string is thereby confirmed current rather than a stale artefact.

That leaves the protocol-state reading: the station is querying a partner that is not there and
repeating on a fixed interval because nothing answers, which would make August's richer stream
the *answered* state. The vendor's manual supports what the port is **for** — page 26 lists the
three virtual COM ports and calls YD.Control the "interface for the internal protocol for
communication with the YD7010 software" — and 14 October's station had just come off the Windows
host where that software could have been answering it.

**Cause still NOT established**, and "the only surviving hypothesis" is not a measurement. A
configuration change has not been excluded, and nobody has yet observed the station answering
the application with a banner; the purpose of the port is documented, the mechanism is not.

### Nine read-only runs, and five candidate triggers for the banner eliminated — 2026-11-10

Taken on the Linux bench minutes after the vendor's configuration tool had been run on the
Windows host, by the same raw `os.open()` plus `termios` listen as above — no `railctl`, no
handshake, and not one byte written to the station. The cable was never unplugged, deliberately:
a physical unplug cuts VBUS and is the single event most likely to clear whatever state is being
tested for, whereas a `usbipd attach` is the path by which 14 October's banner was itself
observed. The station was returned to `Shared` afterwards, the state it was found in.

| run | condition | banner |
| --- | --- | --- |
| A | first open of a cycle, ~2-5 s after attach, 120 s listen | **yes**, pending |
| B | opens 2, 3 and 4 of that same cycle, 25 s each | no (3 runs) |
| C | fresh attach, first open ~5 s later | **yes**, pending |
| D | fresh attach, first open ~5 s later, procedure identical to C | no |
| E | fresh attach, 120 s with no reader, then open | **yes**, pending |
| F | same cycle as E, opens after waits of 5, 20, 45 and 90 s | no (4 waits) |
| G | fresh attach, open 12.6 ms after the node appeared, 60 s listen | no |
| H | fresh attach, open held until 2.0 s after the node appeared, 45 s | no |
| I | repeat of H in a further cycle | no |

**The banner is still emitted in November**, on three independent occasions. That is what
withdraws the "behaviour changed" claim corrected above.

Counted properly, the nine conditions are **14 port opens across 7 attach cycles**, and by cycle
they fall into a far sharper pattern than the row count shows: a banner appeared **at most once
per attach cycle, always at that cycle's first open, in 3 of the 7 cycles**. No second or later
open in any cycle ever carried one — B and F are eleven such opens between them, all empty. So
within a cycle the behaviour is perfectly consistent, and the whole of the unexplained residue is
why 3 cycles and not 7: C and D were both first opens about 5 s after their attach, by an
identical procedure, and only C carried a banner.

**`bytes_dropped=35` is one query plus one banner, now measured rather than inferred.** The
pending arrival is `59 44 2E 51 3A 56 0D` followed by `[CS0] V:8.2.8 7010A0001194\r\n`, which is
7 bytes plus 28 and so 35 on the nose. The competing reading of step 4 above — five 7-byte
queries, since 5 x 7 is also 35 — is dead by observation, and with it the inference that usbip
compresses 76 s of stream into a 2 s window.

**The 15.3 s period reproduces on a second kernel through usbip.** Seven consecutive gaps of
15.3034, 15.3086, 15.3093, 15.3092, 15.3074, 15.3095 and 15.3070 s, mean **15.307771 s** against
the 15.3084 s measured on macOS.

A ppm headline is the wrong way to report that, and this file carried a wrong one twice over: it
said mean 15.3079 s and "33 ppm apart". The mean was mis-rounded by 0.13 ms and the ppm followed
it — the figure for the true mean is 41 ppm. But the comparison does not support a figure at all.
The seven gaps have a standard deviation of 2.16 ms, so their mean carries a standard error of
0.82 ms, which is **53 ppm on its own**. The 41 ppm between the benches is **0.77 of one standard
error**, before the macOS reading's own uncertainty is added. **The two benches are
indistinguishable.**

That is the stronger claim and the one the data actually supports: the crystal is confirmed on a
second kernel and a different host, and no distortion of this timing by usbip is detectable at
the roughly 50 ppm level these data can resolve. Quoting an agreement to 33 ppm implied a
precision the measurement never had.

**Exactly one query is ever pending, never a stack.** After 120 s with no reader attached the
first arrival carried one query, not the eight the period would have produced. Unread queries
are discarded rather than buffered, which is precisely what makes a banner surviving the same
interval the strange part.

What these runs eliminate is worth more than what they support. The banner does **not** arrive on
every port open (B), nor on every attach (D, G, H, I), nor on a timer out to 90 s (F), nor as the
station's answer to the first open of a connection cycle (H and I were exactly that), nor a few
seconds after enumeration where a reader present from 12.6 ms would have caught it (G). And in
all nine runs the banner was **never observed arriving**: where present it was already pending
within 2 ms of the open and off-cadence, the following query landing 1.3 s to 14.5 s later rather
than 15.3 s. Something emits it before any reader of ours is looking, and five obvious candidates
for what are now gone.

One prediction, written down before run A so that it could fail, did fail: that the banner would
appear **in the stream**, as arrivals of about 35 bytes, for some period after the vendor
application disconnected. It appears in the stream not at all. What survives of the
protocol-state reading is weaker and more specific. Saying it "survives" also overstated the
case, and that is corrected here: the vendor application ran on the **Windows** host, the Linux
bench is fed from that same host over usbipd, and the macOS bench never ran the application at
all. "Recent contact with the vendor application" and "this host, or this transport" are
therefore the **same measurement** so far — perfectly confounded — and neither is eliminated.

### The M4 telemetry runs write to the port, so they are not listens — 2026-11-11

`Link.open()` writes before it reads: `link.py` sends `_HANDSHAKE_TELEGRAM`, `21 21 00`, wrapped
in its LI-USB envelope, and the retry path can send it twice. So **every M4 acceptance run, and
step 4 of the 2026-10-14 Linux table above, is a write-then-read on the YD.Control node**, not a
passive listen. The 300 s macOS listen and the fourteen opens of 2026-11-10 wrote nothing at all.
This file had been mixing the two, which is how a write came to be filed among measurements of
what the station does unprompted.

The distinction bears on the banner directly. The 2026-10-14 reading that first showed one came
through `Link.open()`, so after a write; the three November sightings came with no write at all.
A write is therefore **not necessary** for the banner, and that much is measured. Whether a write
can **draw** one is untested, and the `YD.Q:V` write that would test it stays declined for the
separate reason that nobody here knows what it does to the station.

### What this does NOT establish

- **The cause of the change.** Firmware is ruled out, above. What remains unobserved is the
  station actually emitting the banner in response to the vendor application, and whether any
  configuration setting governs this stream. Settling the first needs the application connected
  while something listens, which is awkward because the application holds the port; settling it
  by writing `YD.Q:V` back to interface 5 was deliberately declined, since nobody here knows what
  that write does.
- **The August figures themselves.** 24 arrivals, 554 bytes over 30 s, mean gap 1.27 s and max
  gap 4.83 s were carried only in `tests/hardware/test_m4_acceptance.py`'s docstring, attributed
  to 2026-08-05, and this file has no entry for them. They are repeated above as a citation of
  that docstring, not as a measurement of this file's own — nobody can audit them now, and the
  ratios computed against them inherit exactly that weakness.
- **An observer effect, in either direction.** Not detected: the alternating pass/fail pattern
  below is itself evidence against one, since a clock reset by each port open would put every run
  at the same offset and make the verdict constant, and the first arrival landed 4.95 s in rather
  than at zero. Recorded as an observation, not as a resolution.

### The old acceptance window was shorter than the period, and the test was phase-locked

Ten consecutive runs of the telemetry test alone, same bench, same day, byte-identical code:

| run | attempts | `bytes_dropped` | verdict | duration |
| --- | --- | --- | --- | --- |
| 1 | 1 | 7 | passed | 2.02 s |
| 2 | 5 | 0 | **failed** | 10.07 s |
| 3 | 3 | 7 | passed | 6.03 s |
| 4 | 5 | 0 | **failed** | 10.07 s |
| 5 | 2 | 7 | passed | 4.03 s |
| 6 | 5 | 0 | **failed** | 10.07 s |
| 7 | 3 | 7 | passed | 6.03 s |
| 8 | 5 | 0 | **failed** | 10.07 s |
| 9 | 2 | 7 | passed | 4.02 s |
| 10 | 5 | 0 | **failed** | 10.07 s |

Five of ten, alternating without a single exception. That is not a probability, it is a
two-stroke cycle: a 10.07 s failure and a 2-6 s pass beat against the 15.3084 s period, and each
run sets the phase of the next. The consequence is worse than flakiness — the verdict is a
function of how long the *previous* test took, so on a faster machine or in a different
collection order it flips wholesale rather than statistically, and it can stay green many times
running until something unrelated shifts the phase.

The window was five attempts of `HANDSHAKE_TIMEOUT` = 10 s against a 15.3084 s period, so it
could not be reliable by arithmetic rather than by a thin margin. Eight attempts is the minimum
that exceeds one period. The count had already been raised once, from three to five, to clear a
margin that had been grazed; raising it again would buy the same thing a third time, so the loop
is now bounded by a deadline of 2.6 periods, about 40 s, derived from the measured period
rather than written beside it, which stops at the first byte and therefore
costs nothing except when the station is genuinely silent.

### The deadline was then run against the station, and the worst case is derivable — 2026-11-10

Three consecutive runs of the whole M4 file on the fixed branch, same bench, track dead at
`0x06` with nothing on it:

| run | attempts | `bytes_dropped` | waited | verdict |
| --- | --- | --- | --- | --- |
| 1 | 3 | 7 | 6.0 s | passed |
| 2 | 7 | 7 | 14.1 s | passed |
| 3 | 8 | 7 | 16.1 s | passed |

`frames_ok=0` in all three, and `bytes_dropped=7` in all three — exactly one arrival, so the
loop does stop at the first byte rather than paying the window out while the station is talking.
**Two of these three would have been red under the old 10 s window**, which is the same defect
measured from the other side.

The ceiling is arithmetic rather than a sample. A loop starting `t` seconds after an arrival
waits `PERIOD - t` for the next one, so it needs `ceil((PERIOD - t) / HANDSHAKE_TIMEOUT)`
attempts, which is maximal as `t` approaches 0 at `ceil(15.3084 / 2.0)` = **8 attempts, 16.0 s**.
Run 3 landed on exactly that, so the worst case is demonstrated and not merely bounded. The
deadline is 2.49x it, and sweeping every start phase at 1 ms resolution finds **no phase that
exceeds the deadline**.

That last point is what retires the resonance question rather than merely observing its absence.
Three runs are too few to prove no beat, and the end of each run is still pinned to an arrival,
so a machine with stable startup overhead would pin the start phase too — but no phase can fail,
so a pinned phase is no longer a pinned verdict. The necessary condition for the old beat is
also gone on its own terms: a failing run used to take a constant 10.07 s, and a run that ends
on the signal takes a step function of the phase instead.

### A COM number carries no interface index — the numbering trap, third instance

The vendor tool's `USB Properties` lists the three functions with the Windows COM numbers
assigned on that host: `YD.Control COM3`, `XPressNet COM5`, `LocoNet COM4`. The manual's own
example on page 26 lists the same three as `COM5`, `COM7`, `COM6`, and flags that the assigned
ports differ from the example. So the COM number is a host-side artefact and says nothing about
which CDC function it names: inferring `-if00` from `COM3` would contradict the dmesg and
handshake measurement recorded above.

That is the third dress this trap has worn in this file, after macOS's data-interface numbering
(1, 3, 5) against Linux's control-interface numbering (if00, if02, if04). Three numbering schemes
for one composite device, none of them derivable from another, all of them measured separately.

One bound worth stating exactly, because the deadline is a floor on waiting and not a cap on
elapsed time: an attempt already in flight is not interrupted, so the longest a genuinely silent
station can hold this test is `deadline + HANDSHAKE_TIMEOUT` = 41.8 s, not 39.8 s.

## The banner did not appear in seven macOS cycles, and DTR is eliminated — 2026-11-11, platform difference NOT established

A third bench, chosen for one property the other two cannot have: **the vendor application has
never run on it.** MacBook Pro Mac16,1 (M4), macOS 27.0.1, station attached directly by USB with
no usbip anywhere in the path, track dead with nothing on it. Read-only throughout —
`os.open(O_RDONLY|O_NONBLOCK|O_NOCTTY)`, `TIOCMGET`, `read`, `close` — not one byte written to
any node, no `railctl`, no hardware tests.

Eight opens across seven physical replug cycles, every open the first of its cycle. **56
arrivals, 392 bytes, every single arrival exactly the seven bytes `59 44 2E 51 3A 56 0D`. Not one
`[CS0]`.**

| cycle | open delay, measured | `TIOCMGET` | arrivals | banner |
| --- | --- | --- | --- | --- |
| 1 | 3003.5 ms | DTR, RTS | 8 | no |
| 2 | 3002.5 ms | DTR, RTS | 8 | no |
| 3 | 120003.6 ms | DTR, RTS | 9 | no |
| 4 | 502.6 ms | DTR, RTS | 8 | no |
| 5 | 503.1 ms, held 5 s, reopened at 10003.1 ms | DTR, RTS twice | 0, then 7 | no, on either open |
| 6 | 3003.5 ms | DTR, RTS | 8 | no |
| 7 | 3004.2 ms | DTR, RTS | 8 | no |

### `cu.` raises DTR, which removes DTR as the explanation

`TIOCMGET` on both node families returned `6` = `0x0006` = DTR plus RTS, immediately after the
open and again 200 ms later. **The BSD `cu.`/`tty.` split governs blocking on carrier detect, not
the control lines**, so the belief that `cu.` leaves DTR low — load-bearing for a whole arm of
this experiment — was false. It was caught by measuring it in a cycle that cost no replug, rather
than by assuming it through seven.

That matters beyond the protocol design. Linux `cdc_acm` asserts DTR and RTS in
`acm_port_activate`, so all fourteen Linux opens of 2026-11-10 raised DTR too. **Both benches
raise DTR on every open and only one of them produced banners, so DTR does not distinguish
them.** Any account of the difference has to be something else.

### The comparison is five cycles against seven, not seven against seven

Two of the macOS cycles opened at 0.5 s, a delay chosen **because** the model under test predicts
no banner there. Counting them among the zeros tests a model with cycles selected to fail it. The
comparable set is cycles 1, 2, 3, 6 and 7 — the delays at which Linux produced its three hits —
so the contrast is **Linux 3/7 against macOS 0/5**.

A one-sided Fisher exact test on that table gives `C(7,3)/C(12,3)` = 35/220 = **p = 0.159**. The
difference between the benches is **not significant**; it is suggestive. A Wilson interval for
Linux's own 3/7 runs from **0.16 to 0.75**, so the underlying rate is barely constrained at all,
and any power calculation treating 3/7 as the true rate quotes a precision nobody has. Reaching
p < 0.05 would need **0/11** on macOS: `C(7,3)/C(18,3)` = 35/816 = 0.043.

### A model, and the evidence against it

The Linux cycles suggested one: **enumeration arms a one-shot banner, a DTR assertion fires it,
and arming takes longer than 2 s.** It accounted for six of those seven cycles — the hits at
2-5 s and at 120 s, the eleven later opens that found nothing already spent, the 12.6 ms open
that raised DTR before arming and then held the port open so no second edge ever came, and the
two opens at 2.0 s as below threshold. Its one residue was a cycle at about 5 s that should have
fired and did not, and whose actual delay was never measured.

The macOS cycles do not support it. DTR was raised on all eight opens, five of them above the
proposed threshold including one a full 120 s after enumeration, and nothing fired. Cycle 5 was
built specifically to test the one-shot: open early at 0.5 s, below threshold, so the shot should
still be loaded; close; reopen at 10 s for a second DTR edge, this time after arming. **No banner
on either open.** A separate 54-minute cycle with DTR raised produced none either, which extends
the timer elimination from 90 s to **54 minutes** on that bench.

So the model is **not established**, and on the macOS bench it is contradicted. What survives is
narrower: a DTR edge is not sufficient, and nothing proposed so far predicts both benches.

### Two Linux findings replicated on a transport that cannot be blamed

**The period, now the best measurement in this project.** 46 gaps, after discarding three
first-arrival-after-open artefacts: mean **15.30839 s**, SD 0.61 ms, standard error **0.090 ms,
which is 5.9 ppm**, spread 3.0 ms. That sits 0.57 ppm from the same bench's 300 s listen the day
before, and 40.4 ppm from the Linux mean of 15.307771 s against a combined standard error of
53.3 ppm. **0.76 of one error bar: the benches remain indistinguishable**, now from the precise
side rather than the imprecise one. `TELEMETRY_PERIOD_SECONDS = 15.3084` falls inside one standard
error of 15.30839 ± 0.00009 and is, for the first time, justified rather than inherited.

**Exactly one query is ever pending.** Cycle 3 opened 120 s after enumeration and saw arrivals at
t = 0.204 s and t = 6.024 s, then the ordinary cadence. Only the first is a held query: 5.82 s is
a plausible position for the station's own next scheduled tick, and eight buffered queries would
have arrived together. At most one was held — matching Linux, and measured here with **no usbip
in the path at all**. That retires the suspicion that a usbipd buffer explained `bytes_dropped=35`
more firmly than the 7-plus-28 decomposition did, because it is a different transport rather than
a better reading of the same one.

### What this does NOT establish

- **Not that the banner is a Linux or usbip artefact.** p = 0.159, five cycles against seven.
- **Not that the station was in the same state on both benches** — and an earlier revision of
  this file claimed it was. That revision said the operator had reported mains power "never
  interrupted" between the vendor-application session and the macOS attachment, and concluded
  that a post-application state had therefore reached that bench and produced nothing. **The
  conclusion is withdrawn, and so is the premise.** It conflated the plug staying in its socket
  with the grid staying up, which does not follow: a house-wide outage interrupts power with the
  plug untouched. Separated properly, three different statements had been run together:

  | statement | status |
  | --- | --- |
  | the operator did not deliberately switch the station off for months | operator recall, credible |
  | the power supply stayed in its socket throughout the 10→11 November move | operator recall, credible |
  | power was not interrupted between 2026-10-14 and 2026-11-11 | **not supportable — household outages did occur, dates unknown** |

  The third is the statement the inference needed, and it is the one nobody has. The outages
  themselves were first relayed through the macOS session and then **confirmed directly by the
  operator**, which is why the row states them rather than calling them unverified. For the narrow
  move window the operator reports no outage, but did not check it, and an outage overnight passes
  unnoticed. **So a reset is not excluded; it is undocumented.** The station exposes no uptime
  counter anybody here knows how to read, so this cannot be recovered after the fact.

  The cheaper test of the decay account that this file hoped for **does not exist**, and that is
  settled rather than pending. Whether the configuration tool had been run on or before
  2026-10-14 is `unknown`: the operator does not remember nearly a month later, and the only
  machine in the house carrying a power log is the macOS laptop, whose `pmset` history reaches
  back only to 2026-11-04 and could not settle it even if it reached further, since a grid outage
  and an unplugged laptop charger are the same entry in it. Recorded as `unknown` and **not** as
  "the application had not run" — the same distinction this project enforces for `pom_read`,
  where silence is not an authoritative no.
- **Not that DTR reached the wire.** `TIOCMGET` reports what the host believes it is driving, not
  that `SET_CONTROL_LINE_STATE` was accepted. `TIOCMBIC` would settle it, and is cheap for the
  separate reason that every port close lowers DTR anyway, so deasserting it mid-open is not a
  state the station has never been in.
- **Not a controlled replug interval.** The macOS gaps were operator-timed, 13.6 to 20.3 s. All
  above any threshold under discussion, but not constant.
- **Not that `tty.` and `cu.` differ only in DTR.** They do not: the open semantics differ in
  other ways too, so this is a comparison of two node families, not an isolated DTR manipulation.

### The next measurement, and a prediction recorded before it runs — 2026-11-11

The macOS bench cannot settle this by replugging harder. Six further cycles there would reach
0/11 and p = 0.043, but they would still be observation of one arm, and they cannot manipulate
the one variable left worth manipulating. The station therefore goes back to the Windows host,
where three things become possible that macOS cannot offer: a **within-bench** re-test against
this file's own 3/7 baseline by an identical procedure, seven cycles at the cost of `usbipd`
detach and attach rather than seven physical replugs, and — uniquely — the ability to **run the
vendor application again** and re-test, which is an intervention rather than another observation.

Continuous power was offered here as what would make that comparison clean. It does not, for the
reason withdrawn above: the station's power history across the window is unknown. What the
re-test rests on instead is that it is **within one bench**, against this file's own 3/7 baseline
by an identical procedure — which needs no assumption about the station's power history at all,
and is why it was the right next step even on a premise that turned out to be wrong.

Planned: seven attach cycles, five opening at 3 s and two at 120 s, mirroring the delays that
produced all three Linux hits, with the vendor application **not** run beforehand.

**Predicted, before the run: the banners resume, at roughly 3 of 7.** The account this file has
left standing is the host or the transport, and that account predicts recovery. The 2026-10-14
sighting supports it, having occurred on this same host and transport. The prediction is written
here so that it can fail: if the Linux bench now produces **0 of 7**, then the mechanism is
time-dependent rather than host-dependent, the macOS zeros were never evidence about platform at
all, and both benches' zeros share a cause this file has not named.

**Outcome: the prediction held.** Seven cycles ran that evening and the banner appeared in **3 of
7**, the predicted rate, which is recorded in its own section below. The host-or-transport account
survived its first falsifiable test — and the same run then undercut the comparison that test was
supposed to settle, for a reason neither bench had considered.

### A fourth variable nobody measured: time since the station last booted

Raised by the macOS session and adopted here, because it sits in none of the three accounts above.
With the outage history unknown, the station may have reset at some point between 2026-10-14 and
now and not seen the vendor application since. That is neither the host, nor the transport, nor
the time since the application — it is **time since boot**, and it is a free variable in every
reading this file has offered.

It is also the one variable that is cheap to remove permanently: a **deliberate reset at a noted
moment** makes it known once and for all, which no amount of replugging can. Hence an order, and
the order matters because each step destroys what the earlier ones measure:

1. **Seven cycles exactly as they are**, nothing changed — the prediction above, within one bench
   against its own baseline. Only valid if run first.
2. **A deliberate reset at a noted time**, then cycles — fixes time since boot.
3. **The vendor application, then cycles** — fixes time since the application, with boot known.

One correction to that design, which belongs here rather than in the reply that proposed it: only
the **first** attach cycle after a reset carries a fresh boot. Cycles two onward are warm
re-enumerations again, so step 2 is one fresh-boot cycle plus six post-boot ones, not seven
fresh-boot cycles, and reaching n = 7 on the boot variable would need a reset per cycle. Step 2 is
therefore worth running as n = 1 on the boot itself and n = 7 on the post-boot era. Its first
cycle is also the best chance so far to watch a banner **arrive**, which nobody has yet managed:
a cold boot is a stronger candidate for emitting one than the warm re-enumerations, where a reader
armed from 12.6 ms caught nothing at all.

## The banner returned, 3 of 7 as predicted — and the gap between opens orders every cycle — 2026-11-11

Step 1 of the protocol: the station back on the Windows host, seven `usbipd` detach-and-attach
cycles with no physical replugging, the vendor application deliberately not run, five cycles
opening 3 s after the node appears and two at 120 s. Read-only throughout and procedurally
identical to 2026-11-10, because the point is a within-bench comparison against that run's 3/7.

| cycle | open delay | `TIOCMGET` | arrivals | bytes | banner |
| --- | --- | --- | --- | --- | --- |
| 1 | 3000.5 ms | 38 = DTR, RTS, DSR | 4 | 49 | **yes** |
| 2 | 3000.7 ms | 38 | 2 | 14 | no |
| 3 | 3000.8 ms | 38 | 2 | 14 | no |
| 4 | 3000.2 ms | 38 | 1 | 7 | no |
| 5 | 3000.0 ms | 38 | 1 | 7 | no |
| 6 | 120000.5 ms | 38 | 5 | 56 | **yes** |
| 7 | 120000.5 ms | 38 | 4 | 49 | **yes** |

**3 of 7, which is the rate predicted before the run.** The banner is byte-identical to October's:
`5b4353305d20563a382e322e38203730313041303030313139340d0a`, 28 bytes,
`[CS0] V:8.2.8 7010A0001194\r\n`.

### The banner arrives about 4 ms AFTER the open, and a stray byte proves it

Every banner cycle delivered its first chunk ending `0a` and all later chunks ending `0d`, while
the station's query ends `0d`. That is this procedure's own `ICRNL`: the first chunk was already
in the tty buffer and was processed by the default line discipline before `tcsetattr` set raw
mode; everything after it arrived with the translation off. **The terminator byte is therefore a
marker of which side of the `tcsetattr` a byte landed on**, and it was sitting in the data
unnoticed.

Read through that marker, the order in a banner cycle is unambiguous: a translated query at
t = 0.000 s (buffered before the open), then an **untranslated** query at t = 0.003 s, then the
**untranslated** banner at t = 0.004 s. The banner is on the post-raw side, so it entered the
buffer after the open rather than waiting in it.

This file has said the banner was "already pending within 2 ms of the open" and that it was
"never once observed arriving". **Both are withdrawn.** The first was never established by any
marker — the earlier runs had this same marker available in their bytes and nobody read it — and
the second is now simply false: the banner arrives, roughly 4 ms after the port is opened, and
that is measured three times here.

### Two candidate variables, confounded — and an earlier revision of this section picked the wrong one

An earlier revision of this section was headed "Open delay is not the variable. Time since the
previous close is", and asserted that the gap ordered all seven cycles with no residue. **That is
withdrawn.** The two quantities were confounded in this run and the claim could not have been
made from it. What follows is the data, then the confound, then what actually separates it.

The open delays were 3 s and 120 s, and the hits do not sort by them cleanly — 1 of 5 at 3 s,
2 of 2 at 120 s. They do sort by something the protocol never set out to vary:

| cycle | time from the previous port close to this open | banner |
| --- | --- | --- |
| 1 | hours — the station had just arrived from the other bench | **yes** |
| 2, 3, 4, 5 | ≈ 21 s each | no, four times |
| 6, 7 | ≈ 138 s each | **yes**, twice |

That ordering is perfect, and it would also account for the one residue of 2026-11-10, where
conditions C and D were first opens about 5 s after their attach by an identical procedure and
only C carried a banner, D having followed C closely.

**But the gap and the open delay move together here**, 3 s with 21 s and 120 s with 138 s, so this
run cannot tell them apart. The gap arithmetic is forced by the orchestration rather than chosen:
each cycle closed its port 8 s before the detach, stayed detached 10 s, then opened 3 s or 120 s
after the node reappeared — which is exactly why the two track each other.

### A gap sweep, which reproduced the threshold and then refuted the gap reading — 2026-11-11

Seven further cycles at a fixed 3 s nominal open delay, with the gap from the previous close
enforced exactly by the listener:

| target gap | measured gap | open delay | arrivals | banner |
| --- | --- | --- | --- | --- |
| priming | — (minutes, idle since the previous run) | 3000.4 ms | 1 | **no** |
| 20 s | 24.86 s | 3001.0 ms | 1 | no |
| 40 s | 40.00 s | 9818.6 ms | 4 | **yes** |
| 60 s | 60.00 s | 16197.5 ms | 4 | **yes** |
| 90 s | 90.00 s | 34257.1 ms | 4 | **yes** |
| 130 s | 130.00 s | 62560.2 ms | 4 | **yes** |
| 180 s | 180.00 s | 100664.0 ms | 4 | **yes** |

Five for five above 40 s and zero for two below 25 s, which looks like a sharp threshold. It is
not usable as one, for two reasons found in this run's own data.

**The open delay was not held fixed, despite the design saying 3 s.** The listener enforced the
gap by waiting, and the node appeared immediately after each attach, so the wait landed *after*
the node was already present and inflated the open delay with it: 3.0, 3.0, 9.8, 16.2, 34.3,
62.6, 100.7 s. The sweep therefore reproduces the confound rather than resolving it. This was an
error in the orchestration, not a property of the station.

**And the priming cycle separates the two, in favour of the open delay.** It followed the previous
run by several idle minutes — a gap far above any threshold under discussion — opened at 3.0 s,
and produced **no banner**. That is the only observation so far in which a long gap meets a short
open delay, and the banner did not appear.

Across all thirteen `usbipd` cycles measured on this bench, one rule separates them without
exception: **a banner appears when the port is opened more than about 9.8 s after the node
appears, and not at 3 s.** Six opens at 3 s produced nothing; seven opens between 9.8 s and 120 s
all produced one. The gap reading has no such rule available to it, because of the priming cycle.

The thirteenth observation is the exception that is not one. Step 1's cycle 1 opened at 3 s and
*did* carry a banner — and it is the only cycle in either run preceded by a **physical replug**,
a real re-enumeration on the Windows host rather than a `usbipd` detach. Whether that is a second
trigger or the same one reached differently is untested.

So the open delay is the better-supported reading, the gap is not eliminated, and neither is
established. The run that separates them orthogonally is recorded next, and it settles it.

### The open delay is the variable, and the threshold is between 3 and 5 s — SETTLED 2026-11-11

Six cycles with the gap from the previous close held at **61.8 ± 0.1 s** — above every gap that
has ever produced a banner — while the open delay alone was swept. The gap no longer varies, so
anything that changes is the delay's doing:

| open delay, measured | measured gap | arrivals | banner |
| --- | --- | --- | --- |
| 1000.3 ms | 61.96 s | 1 | no |
| 3001.1 ms | 61.83 s | 2 | no |
| **5000.2 ms** | 61.75 s | 4 | **yes** |
| 8000.5 ms | 61.95 s | 4 | **yes** |
| 12000.4 ms | 61.84 s | 5 | **yes** |
| 20000.4 ms | 61.76 s | 4 | **yes** |

**The gap was constant and the banner flipped.** Four for four at and above 5.000 s, zero for two
at and below 3.001 s, with the gap fixed throughout. **The open delay is the controlling variable
and the gap is not**, which is the opposite of what this section claimed two revisions ago, and
the threshold sits between **3.001 s and 5.000 s**.

Every `usbipd` observation on this bench now falls into three rows:

| condition | banner |
| --- | --- |
| open delay ≥ 5 s | **11 of 11**, across gaps of 40, 60, 61.8, 90, 130, 138 and 180 s |
| open delay ≤ 3 s, gap ≤ 62 s | 0 of 7 |
| open delay ≤ 3 s, gap of minutes to hours | 2 of 3 — **unexplained** |

The first row is the result: eleven for eleven, with the gap deliberately varied under it four
times over and never mattering. The third row is the whole remaining residue, and it is not a
small-print caveat — one of its three is step 1's cycle 1, the only cycle in any run preceded by a
**physical replug** rather than a `usbipd` detach, and of the two reached by detach one fired and
one did not. At short delays after a long idle the behaviour is genuinely unresolved at n = 3.

### The open elicits a query alongside the banner

With the terminator marker read in every banner cycle, the arrival pattern is identical in all
eleven: one query already buffered before `tcsetattr` (ending `0a`), then an **untranslated** query
at about 4 ms, then the **untranslated** banner at about 5 ms. So the banner never arrives alone —
a query accompanies it, and both land after the open rather than waiting in the buffer.

That is 7 + 7 + 28 = 42 bytes at the open, where the original M4 run's `bytes_dropped=35`
decomposed as 7 + 28. The two do not match, and nothing here explains the missing query; it is
recorded as a discrepancy rather than smoothed over.

### This accounts for the macOS zeros without any appeal to the platform

The macOS protocol opened at **0.5 s, 3 s and 120 s**. Against the threshold just measured:

| macOS cycles | open delay | expected under the delay rule | observed |
| --- | --- | --- | --- |
| 1, 2, 6, 7 | ≈ 3 s | **below threshold — no banner** | no banner |
| 4, 5 | ≈ 0.5 s | **below threshold — no banner** | no banner |
| 5, the reopen | 10.0 s | excluded: a second open in its cycle, and eleven such opens on this bench have never carried one | no banner |
| 3 | 120.0 s | **above threshold — banner** | **no banner** |

Six of the seven macOS cycles were **predicted to be silent** by a rule measured entirely on this
bench, and the seventh is excluded by a different rule also measured here. Their zeros were never
mysterious; the protocol simply spent almost all of its cycles below the threshold, because the
threshold was unknown when it was designed — by me, in the prompt that proposed those delays.

That leaves **exactly one informative macOS cycle**: cycle 3, at an open delay of 120 s, where this
bench fired twice out of two. The cross-bench contrast is therefore **Linux 11/11 against macOS
0/1**, one-sided Fisher `C(11,11)/C(12,11)` = **p = 0.083**.

So the platform difference is still not significant, but it is now a sharp single anomaly against
a deterministic rule rather than a vague deficit — and the test that would settle it has become
cheap. **Five macOS cycles at an open delay of 10 s** would give `C(11,11)/C(16,11)` = 1/4368 =
**p = 0.0002** if they all came up empty, and a single banner would close the question the other
way immediately. No long listens and no 120 s waits are needed, which is what made the earlier
protocol expensive.

### This collapses the cross-bench comparison, and the error was in both benches' framing

The macOS protocol listened for **120 s per cycle**. Its gap from one close to the next open is
therefore the operator's unplug interval plus the open delay — **16.6 to 23.3 s** for every cycle
that opened at 3 s. That is the band in which this bench produces **0 of 4**.

**This conclusion does not depend on which of the two candidate variables is the real one**, which
is why it is left standing while the mechanism above is withdrawn. Those macOS cycles are short on
**both**: a gap of 16.6 to 23.3 s against this bench's silent 21 s and 24.9 s, and an open delay of
3 s against this bench's six silent opens at 3 s. Either way they are matched to cycles where
Linux is also silent. Its cycle 3 is long on both, at a gap of about 137 s and an open delay of
120 s, so it remains the counterexample under either reading.

So four of the five macOS cycles previously treated as comparable sit in a band where Linux is
also silent, and they carry no information about the platform at all. The only macOS cycle in the
band where a banner is expected is its cycle 3, which opened 120 s after enumeration for a gap of
roughly 134 to 140 s.

The informative contrast is therefore **Linux 2/2 against macOS 0/1**, whose one-sided Fisher
exact is `C(2,2)/C(3,2)` = **p = 0.333**.

| comparison | Linux | macOS | one-sided p |
| --- | --- | --- | --- |
| as framed on 2026-11-11, matched on open delay | 3/7 | 0/5 | 0.159 |
| matched on the inter-open gap, long band | 2/2 | 0/1 | **0.333** |
| matched on the inter-open gap, short band | 0/4 | 0/4 | identical, uninformative |

**Both sessions made the same mistake**, this one included: cycles were matched on open delay,
which is the variable the protocol controlled, while the gap between opens — which the two
protocols set very differently, through their listen durations — went unrecorded and unmatched.
The apparent platform difference is largely a difference in cycle timing.

### What this does NOT establish

- **Not the behaviour below the threshold.** Above 5 s the rule is 11 of 11. Below 3 s it is 0 of
  7 at gaps up to 62 s but 2 of 3 after a long idle, and that residue is unexplained at n = 3. A
  second trigger reached by physical re-enumeration is one reading of it and is untested.
- **Not the threshold's exact value or its sharpness.** It is bracketed between 3.001 s and
  5.000 s by two observations and four, and nothing locates it inside that bracket or shows the
  transition is abrupt rather than graded.
- **Not that the platform is identical.** The macOS cycle 3 remains a single counterexample to a
  rule this bench satisfies 11 times out of 11, at p = 0.083. The platform account is reduced to
  n = 1 rather than eliminated, and a deterministic rule makes that one observation more
  informative than a probabilistic one would, not less.
- **Not why the banner exists.** Nothing here says what the station is doing between 3 s and 5 s
  after enumeration that makes a banner available afterwards, nor why an open elicits one at all.
- **Not that `DSR` means anything yet.** `TIOCMGET` read 38 here against the macOS bench's 6: both
  assert DTR and RTS, and Linux additionally reports DSR. On `cdc_acm` that bit comes from the
  device's own `SERIAL_STATE` notification, so this is most likely a difference in what the two
  hosts surface rather than a difference on the wire, and it is recorded as unexplained.
- **Not that the vendor application is irrelevant.** It was not run before this measurement, so
  what is tested here is a bench roughly a day past its last application contact. That is the same
  position the macOS bench was in, which is what makes the comparison fair, and it says nothing
  about what a fresh application session would do.

## JMRI holds `flock` on the same CDC node, so railctl must too — SETTLED 2026-11-11

The port-exclusivity defect of 2026-10-15 (#68) left a design question its own write-up refused
to answer from the bench: whether railctl should take a lock that only excludes other railctl
processes, or one that excludes every program on the machine. The second would break a
deliberate passive reader alongside `monitor`, which is a legitimate thing to want.

**JMRI answers it, and it is prior art on exactly this hardware class.** Read from the upstream
repository rather than from memory:

| | |
| --- | --- |
| serial library | jSerialComm 2.11.4 (`pom.xml`, `lib/README.md`) |
| mechanism | `flock(fd, LOCK_EX \| LOCK_NB)` on open, `LOCK_UN` on close, in `src/main/c/Posix/SerialPort_Posix.c` |
| guarded by | `if (!disableExclusiveLock && flock(...))` |
| `TIOCEXCL` | **not present**, in jSerialComm or in JMRI |
| `disableExclusiveLock()` | exists in jSerialComm's Java API; **JMRI never calls it** |
| UUCP `LCK..` lock files | absent — the RXTX-era convention is gone |

So JMRI holds a BSD `flock` on the device for as long as its connection is open, by default. That
turns an advisory lock from a railctl-only courtesy into **mutual exclusion with the one other
program that realistically sits on this cable**, for free, and it decides the design question in
favour of the advisory lock — not because that is the cautious option but because it is what the
dominant tool in this domain already does.

### `flock`, not `lockf` — and the difference is measurable, not stylistic

BSD `flock` locks and POSIX `fcntl` record locks are **separate, non-interoperating lock spaces**
on Linux. Python exposes both and the names invite the wrong one: `fcntl.flock()` is `flock(2)`,
`fcntl.lockf()` is `fcntl(F_SETLK)`. Choosing `lockf()` would fix railctl against railctl and
**silently lose** exclusion against JMRI.

Four facts measured on a pty in WSL2, which is also why this is testable in CI with no hardware:

| | |
| --- | --- |
| `flock` on a pty slave | **acquired** — so the test needs no station |
| second `flock`, same device, different fd | **refused, `EAGAIN` (11)** — exclusion works, and that is the errno to match |
| `lockf` while a `flock` is held | **acquired** — the two genuinely do not see each other |
| after closing the holding fd | **acquired** — `close()` releases it, so no `LOCK_UN` is needed and a crash cannot leave the port locked |

The third row is the load-bearing one: it turns the `flock`-versus-`lockf` choice from a reading
of someone else's header into a measurement on this bench.

### Both of railctl's platforms use the real `flock(2)`

jSerialComm ships a fallback `flock` implemented over `fcntl` record locks, which would have
inverted the conclusion above if it applied here. `src/main/c/Posix/PosixHelperFunctions.h` shows
it does not: the declaration and the `LOCK_*` defines sit in the `#elif defined(__sun__)` branch
alone. The `#if defined(__linux__)` and `#elif defined(__APPLE__)` branches declare neither, so
both take `flock(2)` from libc.

That also settles the macOS half, which this bench cannot test: Darwin is a real-`flock(2)`
platform for jSerialComm, JMRI ships Darwin natives for x86, x86_64 and aarch64, and JMRI runs on
macOS in the field — so `flock` on a CDC node works there in practice. Evidence rather than an
assertion, which matters because this repo has already been bitten once by assuming that two
kernels treat a CDC-ACM node the same way.

### What this does NOT establish

- ~~Not that JMRI and railctl have been observed excluding each other.~~ **Done — measured the
  same day, and the section below records it.**
- **Not anything about Windows.** `railctl` cannot run there at all, `serial_posix.py` importing
  `termios`, and Windows COM ports are exclusive at the OS level anyway, so the question does not
  arise.
- **Not that `flock` is honoured by every tool.** It is advisory. `cat /dev/ttyACM1`, the vendor's
  YD.Control application and anything else that does not ask for a lock will still open the port,
  and railctl will not notice. That is the deliberate price of not using `TIOCEXCL`.

### Measured both ways against JMRI's own jSerialComm — SETTLED 2026-11-11

The claim above rested on two halves read from source. It is now measured end to end, against
**the Linux native actually shipped inside the jar JMRI bundles** rather than against the C it is
built from — `lib/jSerialComm-2.11.4.jar`, sha256
`b5f7ec40d622864b92dc679159cdbaa3030d37884f0af2deef45b56c16bda7a6`.

Run on a **pty**, never on the station's node: jSerialComm configures and would write to a real
command station, and what is under test is the lock, not the hardware. Four phases, and the first
is the control that makes the rest mean anything — a refusal in phase 3 would prove nothing if
jSerialComm simply could not open a pty.

| phase | who holds the port | who then opens it | result |
| --- | --- | --- | --- |
| 1, control | nobody | jSerialComm | **opened** — so this port is openable by it |
| 2 | jSerialComm | railctl | **refused**, `PortBusy`, "another process holds it" |
| 3 | railctl | jSerialComm | **refused**, `openPort()` false, `lastErrorCode=11` |
| 4 | nobody, railctl having closed | jSerialComm | **opened** — released cleanly |

**Phase 3's `lastErrorCode=11` is the decisive number: errno 11 is `EAGAIN`, which is exactly how
`flock` refuses.** jSerialComm did not fail for some unrelated reason; it failed on railctl's
lock. In phases 1 and 4 the same field reads 25 (`ENOTTY`, left over from an `ioctl` a pty
rejects) and is meaningless there, because `openPort()` returned true.

Reproduced with a ten-line Java program on the jar's classpath —
`SerialPort.getCommPort(path)`, `setBaudRate(57600)`, `openPort()`, reporting
`getLastErrorCode()` — driven from Python against `SerialTransport`, on a pty from
`pty.openpty()` whose master is held open throughout.

### What this still does NOT establish

- **Not that JMRI itself was run.** This exercises jSerialComm, which is the component that takes
  the lock; JMRI's only contribution to the outcome is that it never calls
  `disableExclusiveLock()`, and that is established by source search rather than by running the
  application. Doing better needs a full JMRI build and a non-headless JVM, for an increment over
  what is measured here that is close to nothing.
- **Still not that `flock` is honoured by every tool.** It remains advisory, and anything that asks
  for no lock — `cat`, the vendor's YD.Control application — still opens the port unnoticed.

## M6 on Linux with the decoder on the rollers — PASSED 2026-11-13, repeated 2026-11-14

The whole M6 acceptance file, run twice on the Linux bench (railctl 0.4.0, WSL2 + usbipd,
XpressNet on `-if02`). Four of four stages passed both days: 24450.46 s the first time, nearly all
of it gates waiting on the operator, and 332.68 s the second. Locomotive 3 was on the programming
track for stage 1; at stage 2's gate the owner moved it to the rollers — confirmed for both days
when asked on 2026-11-15.

**Recorded output.** Identical on both days in every field quoted below except D2, which reads the station's state at the
start of each doctor run: on 2026-11-13 "track power off, emergency_stop=False,
auto_start_mode=True, service_mode=False", on 2026-11-14 the same with `emergency_stop=True`, in
both stage 1 and stage 2.

| stage | recorded |
| --- | --- |
| 1 | D5 `CV8=145`, D6 `CV1=3`, D7 ok, D9 `CV28=3`, `CV29=14` |
| 2 | D3 ok: "track power turned on, then the whole layout was held and loco 3 was sent speed 0; the hold is re-asserted and read back at the end of the run" |
| 2 | D4: "POM read produced no result at all (neither 61 13 nor 61 82) after 3 attempts; …"; `pom_read: false`, `pom_read_provenance: "silence"`, `pom_result_channel: "none"` |
| 2 | D5: "decoder answered 61 13 on the programming track"; D6: "decoder answered 61 13"; D7: "CV8's band gave no conclusive result within the service-mode budget"; D9: "…; no identity CV was read (['ServiceEncodingUnknownError'])" |
| 3 | `61 00 61` decoded as `power.off` |
| 4 | `power off` with `changed: false`; final status byte `0x07` |

**Reported by the owner:** locomotive 3 did not move during stage 2, either day (asked about stage
2 only). Asked on 2026-11-14 about stage 2 on either day, the owner reported hearing nothing from
the decoder and not watching the headlights.

**Not measured:** the decoder's contact with the rollers.

This is the layout configuration of "Station firmware updated (KLUG) — re-probed 2026-08-12" —
locomotive 3 on the rollers and off the programming track, `--power-on` — on a different host, with
the same D4 result. Open questions from these runs are in issues #81 (D4 runs after D3's hold) and
#80 (D5's and D6's messages).

### No RailCom detector is fitted — operator-reported 2026-11-13

Asked whether any RailCom detector is fitted to this layout, with the DR5088RC given as an example
and a detector described as a separate module on the rails, the owner answered that there is none.
This covers external modules only, not a receiver inside the station. Operator-reported, not
measured.

## Locomotive 3 went dead on the rollers and nothing reported it — 2026-11-15, cause NOT established

Locomotive 3 on the rollers, rollers wired to the **Main Track** terminals (owner-reported when
asked), Linux bench (railctl 0.4.0, WSL2 + usbipd, XpressNet on `-if02`). The task was to drive it
forward for a minute. Partway through, the decoder stopped answering anything — no light, no
sound, no motor — while every channel railctl read described a powered track. After the
locomotive was lifted clear and set back, every later run the owner watched worked, up to step 126
and including the step-80 start from standstill that had preceded the dead state.

The observations below are the owner's — the only instrument for whether the wheels turn — in the
owner's words where they are quoted. Runs the owner was not watching, or was not asked about, are
listed as such and carry no observation.

### Sequence

Every `drive` was reported `ok` by railctl; the reply bytes were captured in one run (15:34) and
were `01 04`. Every `monitor` window decoded **zero** broadcasts. Every status read taken after a
run was `0x04` (track power on, no emergency state); the runs at 15:34, ~15:35 and 15:37 had no
status read after them, and the one at 15:38 had its output truncated.

| time | sent | observed by the owner |
| --- | --- | --- |
| 15:32:09–15:33:09 | `power on -a 3`, `power resume`, `drive 40 --forward`, 60 s, `drive 0` | "in my opinion it did not move" |
| 15:34:20–15:34:50 | F0 on, 10 s, `drive 80 --forward` 20 s | "I didn't look closely" |
| from 15:35:38 | F0 on 15 s, then `drive 80 --forward` 30 s, `drive 0`, F0 off | lights "certainly" came on and the speaker sounded; driving not observed |
| 15:37:33–15:38:03 | `drive 80 --forward` 30 s | "looks as if it accelerated and stopped three times" — not established whether within this run or across the step-80 runs so far |
| 15:38:44–15:39:14 | `drive 80 --forward`, status polled | not asked; status output truncated, no usable data |
| 15:39:44–15:40:14 | `drive 80 --forward`, `monitor` 30 s | "certainly no sound"; lights not watched. On the rollers only the wheels can be watched, "which is hard"; the motor is clearly audible when accelerating hard |
| 15:42:09–15:42:42 | F0 on, `drive 80 --forward`, `monitor` 30 s | **"the motor did not run, the lights did not shine, there was no sound"** |
| after 15:42:42 (time not recorded) | `function f0 on`, nothing else | not asked; the light state just before the first lift is unknown |
| — | locomotive lifted and set back, **no command sent** | first lift: no change — the owner thinks a wheel may still have touched a roller. Second lift: **front lights on and sound back by themselves**, wheels not turning (speed 0) |

The first status read of the session, before anything was sent, was `0x07` (track off, both
emergency bits set).

The wire-level telegrams captured at 15:34 were what they should be: `E4 13 00 03 D1` for step 80
forward (128-step mode, address 3, `0x80 | 0x51`, where `0x51` is step 80 because encoded step 1
is the emergency stop), and the loco-info reply `E4 0C 80 10 00` — in use by another device, 128
steps, forward, F0 on. railctl warned `loco_in_use_by_other` wherever the warning text was kept
(15:32, 15:39); every invocation connects as a new device, so this does not by itself point at a
second throttle.

### After the lift, nothing the owner watched failed

| time | run | observed by the owner |
| --- | --- | --- |
| 15:47:49–15:48:10 | step 20, 20 s | "I didn't look" |
| 15:51:10–15:51:31 | step 20, 20 s | wheels turned for 20 s; lights and sound unchanged |
| 15:53:38–15:54:40 | step 20, 60 s | wheels turned the whole minute; lights on |
| 15:55:03–15:55:53 | steps 30, 40, 50, 60, 70, ~10 s each | wheels turned throughout, gradually accelerating; lights on |
| 15:57:04–15:58:04 | steps 70, 80, 90, 100, 110, 126, 10 s each | wheels turned throughout, also at 126; lights on |
| 15:58:53–15:59:14 | standstill straight to step 80, 20 s | wheels turned the whole 20 s, **speed rising gradually**; lights on |

The last row is the same command as the step-80 runs before the dead state. It did not reproduce it.

### What the dead state looked like from the channels that were read

| channel | during the dead state (15:42 run) |
| --- | --- |
| status byte | `0x04`, identical to a working track |
| `monitor` (`-if02` broadcasts) | nothing decoded |
| command replies | reported `ok` |
| decoder | no light on F0, no sound, no motor |

The telemetry stream was not consulted as evidence; "The telemetry stream is not an instrument for
track power" above explains why. A 5 s raw read of `-if04` with `cat` returned nothing, which is
consistent with its ~15 s cadence and says nothing about the track.

This matches two of the indicators in "The programming-track output latches off after an
overload, and nothing reports it", **observed with the locomotive on the main output**: a decoder
dead to every command while the status byte read normal, recovered by a lift and by nothing that
was sent. The two tests that defined that case — the Track Out LED, and cutting track power to see
whether that clears it — were not run here.

### What this does NOT establish

- **Not the cause.** An output latch after overload, an intermittent short across the rollers, and a
  locomotive seated badly enough to lose pickup are all compatible with what was seen; the last
  leaves the output healthy. The programming-output section ruled contact out because the
  locomotive was untouched between the working read and the failing one ("Not contact
  resistance" above). No such control exists here: the locomotive was handled before the cure, and
  the owner suspects a wheel was still touching after the first lift.
- **Not that the main output latches, or went dead at all.** The Track Out LED was not checked
  during the dead state, and track power was not cycled to see whether that alone recovers it.
  Both are the next things to try if it recurs.
- **Not when the dead state began.** At the run from 15:35:38 the lights and sound were "certainly"
  on; at 15:39 there was no sound and the lights were not watched; at 15:42 everything was dead. The
  onset lies between those, and the "accelerated and stopped three times" at 15:37 may itself be
  intermittent dropout rather than three separate runs.
- **Not that the first run failed.** "Did not move" at 15:32 was offered as an opinion, and on the
  rollers the wheels are hard to watch (the owner's words at 15:39). Whether anything was wrong at
  15:32 is unknown.
- **Not that `monitor` would have reported a main-output fault.** The only broadcast this file
  records `monitor` decoding is `61 00` from the station's STOP button ("`monitor` decodes a
  station-generated broadcast on Linux"). Silence there is the absence of a signal never shown to
  exist for this case.
- **Not the light state before the first lift.** Not asked.
- **Not that the speed has a threshold.** Nothing the owner watched failed after the lift, at any
  step or with any ramp, so no step can be named as the trigger.
- **Nothing about the M6 runs of 2026-11-13/14.** Their stage 2 commanded speed 0, so a locomotive
  that did not move was the expected outcome. The owner also heard nothing from the decoder then;
  whether that was this dead state is unknown.

### The gradual acceleration is the decoder's

The owner noted that the speed rose gradually after a jump from standstill to step 80. CV3 (the
acceleration rate) read **26** in the M8 acceptance run of 2026-08-12 ("batch read CV1,3,8,29"
above) and has not been re-read since, so a decoder that ramps rather than jumping to the
commanded step is the expected behaviour. The conversion to seconds is in ZIMO's MS manual and was
not checked against a stopwatch here. CV4 (deceleration) has not been read.

### The locomotive has a speaker — operator-reported 2026-11-15

The owner heard sound from the locomotive's speaker with F0 on, at least three times this
session. This contradicts "The locomotive has no speaker fitted" in the CV523 cross-encoding
section; whether a speaker was fitted after that run, or it was missed then, is not known. The
CV523 listening test that section could not run is therefore runnable now.

## A second decoder reads half the time, in the vendor's own tool too — 2026-12-04, cause NOT established

A PIKO 52388 (SM41) was put on the programming track on 2026-12-03 and 2026-12-04. Its decoder
answers `CV8 = 162` (PIKO) and `CV7 = 21`. **Its CVs are as delivered by the dealer, not factory:**
the dealer loaded the sound project for this locomotive and may have changed other CVs (owner,
2026-12-04). Nothing was written to it on this bench.

Service-mode reads of this decoder fail about half the time. The measurement that matters was
taken **without railctl**, so that railctl's own sequencing could not be the instrument at fault.

*Amended 2026-12-05:* "about half" is the figure for the eight single reads of `CV7` and `CV8`
in the table below, and for nothing else. In three backups of the 80 curated CVs, 13, 14 and
12 rows ended the collection unacknowledged, about one in six, and five CVs were among them in
both backups taken without extra passes. See "A backup with extra passes read all 80" below.

### The vendor's Windows tool, same station, same settings, two decoders

YaMoRC's configuration program, *Programming Properties → CV Programming*, mode *Service*, the
read button of the CV row, one click per read, a few seconds apart (interval not timed). The
station's port was detached from WSL for this, so railctl was not connected. Values, status and
the *Programming Track Current* field are from the owner's screenshots, one per read. The
program's version was not recorded.

| # | decoder | CV | status | value shown | against the true value | idle current shown |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | PIKO | 8 | OK | 162 | — | 44 mA |
| 2 | PIKO | 7 | FAIL | 5 | bit 4 missing | 45 mA |
| 3 | PIKO | 8 | FAIL | 178 | bit 4 extra | 46 mA |
| 4 | PIKO | 7 | OK | 21 | — | 46 mA |
| 5 | PIKO | 8 | FAIL | 130 | bit 5 missing | 45 mA |
| 6 | PIKO | 7 | OK | 21 | — | 45 mA |
| 7 | PIKO | 8 | FAIL | 178 | bit 4 extra | 46 mA |
| 8 | PIKO | 7 | OK | 21 | — | 45 mA |
| 9 | ZIMO (locomotive 3) | 8 | OK | 145 | — | 1 mA |
| 10 | ZIMO | 7 | OK | 5 | — | 3 mA |
| 11 | ZIMO | 8 | OK | 145 | — | 1 mA |
| 12 | ZIMO | 7 | OK | 5 | — | 2 mA |

PIKO 4 of 8, ZIMO 4 of 4. The ZIMO values match every earlier read in this file (`CV7=5`,
`CV8=145`). The PIKO locomotive crept forward a fraction of a millimetre per read, always the same
way, in this tool as it had under railctl (owner-observed). The ZIMO did not move (owner, when asked afterwards).

Three things follow from the table and nothing more:

- **The failures are not railctl's.** Half of the reads fail with railctl out of the loop.
- **Acknowledgements are both lost and invented.** Rows 2 and 5 show a set bit that was not
  acknowledged; rows 3 and 7 show an acknowledgement for a bit that is clear. The tool reported
  FAIL for all four.
- **The value shown beside FAIL is not a reading.** It differs from the value the same CV gives
  beside OK.

### The same tool, not connected, shows a value and the word OK

Before the port was detached from WSL the owner clicked read "a few dozen times". The dialog
opened normally, *Value* stayed `0`, *Programming Track Current* stayed `0 mA`, and the status
field kept showing the word `OK` in plain text — not the green `OK` of a completed read. Nothing
on the dialog said that no station was reachable. A `0` from this tool is therefore a reading only
when the status field is green.

### The programming-track settings in force

From the owner's screenshots of the same program, 2026-12-04. Believed to be as delivered; the
manual gives no defaults to check that against (YD7010 manual, p. 25, which also says to contact
support before changing them).

| setting | value |
| --- | --- |
| ACK Delta current | 55 mA |
| Max. Programming current | 750 mA |
| Short circuit delay | 30 ms |
| Pre-ambles | 16 |
| Reset packets start | 27 |
| Programming packets | 8 |
| Reset packets continued | 9 |
| Switchover delay | 1000 ms |
| Power Stable delay | 1000 ms |
| DCC packet type until power stable | IDLE |
| POM packet repeat count | 12 |

### Under railctl, earlier the same day

`tests/hardware/test_service_read_confirmation.py` on the `feat/confirm-reads` branch (PR #87),
PIKO on the programming track, 717 s, log without timestamps. Fifty-three reads returned a value
and all agreed with each other (`CV1=3 CV7=21 CV8=162 CV29=14 CV251=0`). Success rates moved
during the run with nothing changed: `CV8` alone answered 5 of 10, and a few minutes later fifteen
single reads in a row answered 0 of 15. The test's invocations run back to back in one process,
and every first attempt of an invocation failed (46 of 46). "The session gap crosses invocations"
above describes a failure of that shape on the ZIMO, so first-attempt counts from this run are not
evidence about the decoder.

A backup taken the same day read 67 of 80 CVs. Every CV above 256 that could be compared equals
the CV 256 below it (`CV273/274 = 195/232 = CV17/18`). Whether the decoder mirrors them or the
address wraps was not tested.

### What this does NOT establish

- **Not the cause.** A 45 mA idle draw against a 55 mA acknowledgement threshold, an
  acknowledgement pulse longer or later than the station's window, the 16 pre-ambles, and the
  dealer's configuration of this decoder are all compatible with the table. None was varied.
- **Not that the idle current matters.** It is the one visible difference between the two
  decoders in the same tool (44–46 mA against 1–3 mA). It was not changed, so it is a
  correlation across two decoders.
- **Not that bit 4 is special.** Three of the four failures involve bit 4, and both invented
  acknowledgements sit one bit below a set bit of `CV8`. Four failures cannot carry a pattern.
- **Not how the tool decides FAIL.** A closing verify that disagrees with the bit-wise pass would
  produce these rows; the tool's procedure was not observed on the wire.
- **Not that the decoder violates RCN-216's alternating-polarity rule.** One-way creep is what a
  decoder that does not alternate would do; gear backlash taken up in one direction would look
  the same.
- **Not that a wrong value can pass as OK.** None did in 8 vendor-tool reads and 53 railctl
  reads. Invented acknowledgements exist, so it is possible in principle, and 0 in 61 bounds the
  rate only loosely.
- **Not that `CV251 = 0` and `CV125 = 0` are real zeros.** A bit-wise read in which no bit is
  acknowledged also assembles `0`; whether the station tells the two apart for this decoder was
  not tested.
- **Not that the ZIMO is immune.** Four reads, on one day.
- **Not that any setting should change.** No setting was touched. The manufacturer has not been
  asked yet.

## A backup with extra passes read all 80 — 2026-12-05, cause NOT established

Three backups of the same PIKO 52388 on the programming track, service mode, the 80 curated CVs,
nothing written. The decoder and the bench are those of the section above; the programming-track
settings were not touched. The files and the two logs are in `~/railctl-backups/` on the bench
machine (`piko-sm41-h0.json`, `-h1.json`, `-h2.json`, `-h1-run.log`, `-h2-run.log`).

| run | when | railctl | extra passes | ok | `no_response` | wall time |
| --- | --- | --- | --- | --- | --- | --- |
| h0 | 2026-12-04 | `main` before #89 | none existed | 67 | 13 | not recorded |
| h1 | 2026-12-05 10:42 | `main` `a28e2c7` | none existed | 66 | 14 | 221 s |
| h2 | 2026-12-05 15:38 | `feat/backup-retry-holes` `81c1116`, `--retry-passes 5` | 4 made | 80 | 0 | 280 s |

h0 is the backup the section above calls "read 67 of 80".

### Without passes: about one row in six unacknowledged, five of them twice

h0 left `CV3 5 7 8 36 41 45 57 65 123 190 252 253` unacknowledged, h1 left
`CV3 5 7 8 10 17 57 58 128 149 251 273 274 287`. h2's collection, before any pass, left
`CV3 4 8 28 65 125 128 130 138 144 148 273` — 12. So 13, 14 and 12 of 80 rows ended the
collection unacknowledged: about one in six, not one in two. These count rows, not first reads:
a leading row that answered on a repeat (`CV32` in h1, `CV29` in h2, each on its third session)
is not among them, so slightly more first reads than that went unanswered.

`CV3`, `CV5`, `CV7`, `CV8` and `CV57` are in both h0 and h1. Two independent draws of 13 and 14
from 80 would share 2.3 on average; these share 5, and five or more would be shared by chance
about one time in twenty (hypergeometric tail, p = 0.045). h2's collection shares 3 with h0
(`CV3 8 65`; 1.95 expected) and 4 with h1 (`CV3 8 128 273`; 2.1 expected). `CV3` and `CV8` are in
all three. That is the observation, from one pair of runs and one more; it does not show that
the misses are tied to particular CVs (see the list at the end). In h2 all five answered —
`CV5 = 200`, `CV7 = 21` and `CV57 = 100` on their first read, `CV3 = 150` and `CV8 = 162` on
pass 1.

### The run with passes

After the collection, each pass re-read every CV still unacknowledged, once, eight to a service
session.

| pass | asked | filled | filled CVs | still unacknowledged |
| --- | --- | --- | --- | --- |
| 1 | 12 | 9 | `CV3 4 8 125 128 138 144 148 273` | `CV28 65 130` |
| 2 | 3 | 1 | `CV65` | `CV28 130` |
| 3 | 2 | 0 | — | `CV28 130` |
| 4 | 2 | 2 | `CV28 130` | none |
| 5 | not run | | | |

80 of 80, exit 0. **With two passes, the default at the time, `CV28` and `CV130` would have
remained `no_response`.** They were acknowledged on their fifth read.

From the wall-clock stamps of the h2 log: the last row of the collection is at 15:41:53.194, the
first re-read row at 15:41:59.227, the last at 15:42:47.279. A row is stamped when its read
ends, so the four passes — 19 re-reads in five sessions — took about 54 s of the 280 s, from the
last collection row to the last re-read row (48 s from the first re-read row, which leaves out
the opening of pass 1's first session). Inside a session a read took about 1.7 s whether it
was acknowledged or not (answered rows report `elapsed_ms` 1511–1778; an unacknowledged row
carried no `elapsed_ms` in that build, and the stamps of four such rows are 1.72 s, 1.68 s,
1.69 s and 1.69 s after the row before). The first row of a session came about 6.1 s after the
last row of the previous one.

### CV8 answered on its fourth read, after the plan was made

The four leading reads (`CV31`, `CV32`, `CV29`, `CV8`) are each asked in a session of their own:
once in h0 (the file's note names `main` `17c393b`, where a leading read had no repeat; no log of
h0 exists), up to three times in h1 and h2 (`backup.singleton_retried` in both logs).

- `CV8` was not acknowledged in its leading reads in any of the three backups: one session in
  h0, three each in h1 and h2 — seven unanswered leading sessions, and three were not enough both
  times three were tried. In h2 its three unanswered sessions took 18.2 s (15:38:40.963 to
  15:38:59.206), and it answered `162` on pass 1, its fourth read. **That fourth read was not a
  fourth session of its own:** it was the third read inside a session shared with other
  re-reads (sequence 86, `elapsed_ms` 1658).
- `CV29` answered on its third session in h2; `CV32` answered on its third session in h1.
- Leading one-CV sessions as a group, from the two logs: h1 asked `CV31` once, `CV32` three times
  (two unanswered), `CV29` once and `CV8` three times (all unanswered); h2 asked `CV31` and `CV32`
  once each, `CV29` three times (two unanswered) and `CV8` three times (all unanswered). That is
  10 of 16 unanswered, against 13 of 76 (h1) and 11 of 76 (h2) for the first reads made in
  shared sessions. h2's very first session was also retried by the station layer
  (`service.session_retried`), which those 16 do not count.

By then h2's set and names had been planned without a manufacturer. The file ended with
`catalog.family` `"unknown"`, `decoder.manufacturer_id` `162`, 45 vendor CVs read and left
unnamed, `summary.complete` `true` and exit 0, with the warnings `backup.late_answer_not_applied`
and `backup.vendor_catalog_withheld` (`late_manufacturer_id: 162`). That a file in that state
called itself complete is what the branch changed afterwards; this section records what the run
did. `piko-sm41-h2.json` itself predates that change: it says `complete: true` and carries no
planning caveat, and the current reader still reads it as complete. It is not a clean file and
must not be used as one.

### The values a pass filled agree with earlier reads

| CV | h2, filled on pass | value | h0 | h1 |
| --- | --- | --- | --- | --- |
| 3 | 1 | 150 | — | — |
| 4 | 1 | 150 | 150 | 150 |
| 8 | 1 | 162 | — | — |
| 28 | 4 | 131 | 131 | 131 |
| 65 | 2 | 5 | — | 5 |
| 125 | 1 | 0 | 0 | 0 |
| 128 | 1 | 0 | 0 | — |
| 130 | 4 | 30 | 30 | 30 |
| 138 | 1 | 0 | 0 | 0 |
| 144 | 1 | 10 | 10 | 10 |
| 148 | 1 | 48 | 48 | 48 |
| 273 | 1 | 195 | 195 | — |

A dash is a hole in that backup. Ten of the twelve have a value in an earlier backup and all ten
agree. `CV8 = 162` agrees with the vendor tool's one OK read of it (row 1 in the section above)
and with the railctl run of that section (`CV8=162` among its 53 reads). `CV3 = 150` has nothing
on file to be compared with: it was a hole in h0 and in h1, and no logged read of it exists.

### A fourth backup, with the default two passes — 2026-12-06

h3: same locomotive and track, `feat/backup-retry-holes` `a4b3848`, no `--retry-passes`, so the
default of two. 14:41:07 to 14:43:54, 167 s, exit 0, `summary.complete` `true`. The file and log
are `piko-sm41-h3.json` and `piko-sm41-h3-run.log`.

- **Leading reads.** `CV31` answered at once, `CV32` on its third session, `CV29` on its second,
  and `CV8` answered `162` on its first, in time for the plan. The larger bound for `CV29` and
  `CV8` was therefore not exercised.
- **The plan was 35 CVs, not 80.** With `CV8 = 162` known, the plan is the NMRA catalog
  (`catalog.family` `"nmra"`); the 45 PIKO-specific CVs h2 read unnamed were left out, listed in
  `backup.vendor_catalog_withheld`. h2 read 80 only because its plan was made without a
  manufacturer. All 35 of h3's CVs are among h2's 80.
- **Fifteen holes, all filled, and the second pass was the last that could run.** The collection
  left `CV1 3 4 6 7 9 17 22 28 34 37 38 39 46 106`. Pass 1 filled `CV7 9 22 28 34 37 46 106`,
  pass 2 filled `CV1 3 4 6 17 38 39`.
- **Every value equals h2's**, all 35.

Together with h2: in one run of two the default would have left holes (h2: 2 after pass 2), and
in the other it was exactly enough. Three passes would have changed neither outcome — h2's third
pass filled nothing. The default was raised to four after this run, the smallest number that
would have completed both.

### What this does NOT establish

- **Not a rate.** h2 and h3 are two runs with passes, of one decoder, on one bench, on two days.
  h2's third pass filled nothing and its fourth filled two, h3 needed exactly two: nothing here
  says how many passes the next run needs, or that four are enough.
- **Not whether it is the CV or its place in the run.** The read order is fixed, so a CV's number
  and its position in a session, and in the run, were never separated. Five CVs being holes twice
  and then answering does not say those CVs are harder to read.
- **Not the rate of wrong values.** Every value a pass filled is a single acknowledged read,
  nothing read it a second time, and eleven agreements do not bound how often a bit-wise read of
  this decoder assembles a wrong value that is then acknowledged. The section above shows that
  invented acknowledgements exist.
- **Not the cause.** Nothing was varied deliberately. The runs differ in software, day and hour
  (h2 also in `--retry-passes 5`), the port was detached from WSL for the vendor tool between h0
  and h1, and the locomotive's seating on the track between runs was not recorded.
  Everything the section above lists as compatible with the vendor-tool table is compatible with
  these runs too.
- **Not that waiting helped.** A pass comes later and in a fresh session; whether a CV answers on
  a pass because of the time, the session, or nothing at all was not tested.
- **Nothing about a sweep of this decoder.** No `--all` run of the PIKO exists. The only measured
  sweep is the reference ZIMO's ("CV1..CV1024 swept" above): 1023 answered, 1 did not.
- **Not what six leading reads do.** In h2 `CV8` answered on a fourth read, and that read was
  inside a shared session; in h3 it answered on its first. No fourth, fifth or sixth one-CV
  session of `CV8` has ever been run, and one-CV leading sessions went unanswered far more often
  than reads in shared sessions (10 of 16 against about 1 in 6; the section above also has
  fifteen single reads of `CV8` in a row answering 0 of 15, with its own caveat). The larger
  bound the branch gives `CV29` and `CV8` afterwards has not been exercised on the bench (h3 did
  not need it), so whether it gets `CV8` before the plan is made, or only costs about 18 s more
  and ends incomplete as before, is not known.
- **Not that a second backup does better.** The remedy the tool names for a late `CV8` is to back
  the decoder up again. `CV8` missed its leading reads in h0, h1 and h2, and answered its first
  in h3; four backups do not give that a rate.

## CV8 of the PIKO is rarely read as the first read of a session, and its rate drifts more than any session shape moves it — 2026-12-05/06, cause NOT established

Three runs on the PIKO 52388 of the sections above, all on `main` at `a28e2c7`, read-only, the
locomotive on the programming track, one `railctl cv read … --mode service --format json` per
trial, 6 s between invocations. The logs are on the bench (`~/railctl-backups/cv8-*.log`), not in
the repository.

### `cv read` does not read in the order it was given

`Station.cv_read_many` sorts its specs by page and CV number before anything goes on the wire
(`src/railctl/station/programming.py`, `ordered = sorted(...)`), and `cv read` puts the rows back
into request order for its output. The first CV in sorted order is read alone, in the
invocation's first service session; the rest share one session. So `cv read 1,8,5,29` and
`cv read 1,5,29,8` send the same thing: CV1 alone, then one session reading CV5, CV8, CV29 in
that order. Nothing in the output shows the wire order or the session boundaries. **An experiment
that varies a position by reordering the CV list varies nothing.** The second run below was
designed that way and is recorded here for what it actually was.

### The three runs

| run | when | arm | command | on the wire | CV8 answered |
| --- | --- | --- | --- | --- | --- |
| 1 | 12-05 17:58–18:06 | A | `cv read 8` | [8] | 2 / 12 |
| 1 | | B | `cv read 1,5,8,29` | [1] \| [5, 8, 29] | 6 / 12 |
| 2 | 12-05 23:03–23:11 | C | `cv read 1,8,5,29` | [1] \| [5, 8, 29] | 9 / 12 |
| 2 | | D | `cv read 1,5,29,8` | [1] \| [5, 8, 29] | 8 / 12 |
| 3 | 12-06 11:46–12:01 | S | `cv read 1,8` | [1] \| [8] | 1 / 16 |
| 3 | | F | `cv read 1,8,29` | [1] \| [8, 29] | 2 / 16 |
| 3 | | W | `cv read 1,7,8` | [1] \| [7, 8] | 5 / 16 |

Arms alternated within each run (run 1 A/B, run 2 C-D-D-C, run 3 a rotated S-F-W square). A
trial counts as answered when CV8's row had a value; a whole-command `decoder_no_ack` (exit 7,
every CV of the invocation unanswered) counts as not answered. Every CV8 value read was `162`.

The other CVs, same trials: run 1 B CV1 9/12, CV5 2/12, CV29 10/12; run 2 CV1 18/24, CV5 1/24,
CV29 14/24; run 3 CV1 33/48, CV7 11/16, CV29 11/16. Every value agreed with the earlier reads
(`CV1=3 CV5=200 CV7=21 CV29=14`).

Run 3 was first started by mistake with no locomotive on the track: 25 invocations, all 25 ended
`decoder_no_ack`, no value was produced. The station did not invent a reading for an empty track.

### What the runs show

- **Run 2 is 24 more replicates of run 1's B, not a position test.** C and D are identical on the
  wire. Their spread (CV1 11/12 against 7/12) is the noise of one condition at n = 12.
- **S and F agree (1/16, 2/16)**, as they must: up to the moment CV8's answer arrives, a one-CV
  session and the first read of a shared session send the same telegrams with the same timing.
  Reading CV8 and CV29 together through `cv_read_many` — which sorts CV8 first — cannot help CV8.
- **A read ahead of CV8 in the same session helped at most a little.** W against S and F together
  is 5/16 against 3/32 (Fisher p = 0.10).
- **The rate drifts more than any shape moved it.** CV8 as the second read of a session answered
  23/36 on the evening of 12-05 (runs 1 B and 2) and, as the second read again, 5/16 the next
  morning (run 3 W). Over all arms of run 3, 8/48 against 23/36 (p ≈ 1e-5).

### What this does NOT establish

- **Not the cause of the drift.** Room temperature, the contact between wheels and rail, and the
  decoder's own state were neither measured nor varied. The locomotive was taken off and put back
  between runs 2 and 3.
- **Not that the read ahead of CV8 matters.** p = 0.10 on 16 trials per arm.
- **Not that CV5 is hard to read.** In runs 1 and 2 it was always the first read of the shared
  session; position and identity were never separated. As the fifth read of a session in a
  backup it answered once in three.
- **Not that position within a session matters for any CV.** It has not been varied.
- **Not that a different session gap would change anything.** The 3.0 s gap was measured on the
  ZIMO and was the same in every trial here.
