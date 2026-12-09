# Validation and remaining work

## Verified on 2026-10-23

- Read-only service/characteristic inventory of the LAN KICKR via Direct Connect.
- FTMS resistance, target-power, simulation and wheel-circumference feature bits.
- Idle indoor-bike telemetry: power 0 W, cadence 0 rpm and speed 0 km/h.
- The same inventory and telemetry through the KICKR5 bridge profile.
- Direct and proxied inventories matched exactly, including readable values.
- Trace review confirmed zero upstream characteristic writes in those live checks.
- Both trainer profiles published and resolved through Avahi on the LAN, with
  distinct virtual MACs and correct service lists/ports; HTTP also advertised.
- HTTP JSON status and health via IPv4; health via IPv6 loopback.
- Desktop status page rendered and visually inspected in headless Chrome.
- Mobile status page rendered and visually inspected at 390 px width.
- Installed wheel launched from outside the checkout; bundled GUI and MIT
  license present and no third-party Python runtime dependencies declared.
- One Python thread observed while the live bridge, GUI and mDNS publication
  were active.
- A simulated Zwift client received handshake, device-information, gear-status
  and riding-data replies while using real trainer telemetry. No gear-changing
  commands were sent to the physical trainer.
- Three normal session releases/reconnects passed without request timeouts after
  adding the one-second trainer cleanup timer. The original immediate-reconnect
  timeout is documented in the protocol notes.
- Systemd unit syntax verification passed with the local installed Python path
  substituted for the deployment prefix. The service itself was not installed.

Private trainer inventory, raw traces and a status screenshot are retained in
the gitignored `.local/` directory. These contain local addresses and device
identifiers and are not intended as public protocol fixtures.

`python -m pytest -q` passed 84 tests. Automated checks use a separate simulated
trainer peer and real loopback sockets.
They cover fragmented/coalesced TCP frames, independent sequence numbers,
subscription sharing, exclusive profiles, both FTMS reply/indication orders,
Zwift handshake and ratio messages, SIM/ERG transitions, control refusal,
stale telemetry fallback, connection loss and silent-peer heartbeat timeout.
They also cover constructed device-info/gear-status replies, atomic combined
parameter updates, wind/rolling coefficients, and incomplete-request deadlines.
Socket checks include partial writes and upstream sequence-number wraparound.
Physics checks establish neutral-ratio invariance, gear-load ordering and limits;
they do not establish physical ride feel.

## Next session with the bicycle and Zwift

The first interactive check confirmed KICKR5 power delivery in Zwift. KICKR6
was discovered and selectable for power/cadence/resistance, but did not complete
initialization. Its trace contained repeated `RideOn 02 04` requests rejected by
the original strict handshake parser. The trace also showed nonzero power
notifications being forwarded to Zwift (up to 127 W), so loss was not on the
upstream telemetry path. The handshake variant is now covered by regression
checks. Zwift advanced to device-information queries after the fix. A second
correction distinguishes the wrapped legacy identity response from the direct
GET(0) device page. Current Zwift also probes optional object 16 (`00 08 10`);
the emulator returns a correlated empty status rather than rejecting its write.
The meaning of object 16 is still unknown. Actual KICKR6 power display and
shifting acceptance still need the next interactive retry. These changes pass
87 automated checks; the running interactive service was restarted with them.

### Successful interactive ride and grade display follow-up

The user confirmed that KICKR6 was immediately recognized on retry, Zwift offered
virtual shifting, Zwift Play gear buttons worked with confirmation feedback, and
the GUI virtual gear matched Zwift. The trace records successful FTMS load
commands during that ride. This establishes actual recognition/shifting, beyond
the earlier simulated-client checks; comparative ride feel and ERG remain to test.

The user also reported a mismatch between the grade display and Zwift's road
grade. The GUI previously called its received/translated pair “Road → trainer
grade”, which incorrectly suggested two measurements of the road. Those values
are now separately labeled Zwift simulation input and KICKR5 equivalent grade,
with two decimal places. The second is the last command acknowledged as
successful by the real trainer, rather than just the latest calculated target.

Recorded Zwift grade commands decode to -0.24..+0.23 percent in the documented
0.01 percent units. Trainer Difficulty was recalled as approximately 20 percent.
Zwift can scale simulation requests, including further downhill reduction;
neither a tenfold correction nor an exact reconstruction of the displayed road
grade is established by this trace. The next comparison needs an observed road
grade, exact difficulty setting and matching timestamp. Control scaling was not
changed on the basis of the display report. Private analysis is retained in
`.local/grade-review-2026-10-24.json`. The updated code passes 88 tests.

### Live difficulty control

A GUI slider now assumes a fixed 50% setting in Zwift and starts at 50% locally.
It scales only the simulation slope before virtual gearing. Additional checks
exercise live HTTP updates, fragmented request bodies, input validation,
nonmatching browser origins, scaling order, retained flat-road gearing at 0%,
unchanged measured power, pass-through and ERG behavior, downhill attenuation,
and setting retention across trainer reconnects. The suite passes 103 tests.
Interactive ride feel with the new slider remains to be checked on the bicycle.

1. Set the actual chainring/sprocket ratio and rider+bike mass assumption.
2. Pair Zwift to the bridge's KICKR5 profile as power, cadence and resistance.
   Verify a short normal SIM ride and a short ERG workout, capturing a trace.
3. Pair the KICKR6 profile and the normal Click/Play/Ride controller. Confirm
   Zwift enables virtual shifting. Verify its device-info and gear-status
   exchanges and inspect any unknown requests if it does not; acceptance by
   Zwift is the largest remaining interoperability uncertainty.
4. Test low-to-high gears on a flat road, then grades, coasting, starting from
   rest, and switching between SIM and ERG. Compare physical effort to expected
   load; adjust the trainer mass/physics assumptions if measurements require it.
5. Verify controller disconnect/reconnect behavior and mid-ride network recovery.
   Reconnection currently closes downstream sessions so Zwift must rediscover/
   reconnect and resubscribe; stale control commands are never replayed.
6. Install and enable the supplied systemd unit once interactive behavior is
   confirmed. The unit is supplied as an installation template, not a claim of
   an already-tested system service deployment.

No real resistance changes, Zwift pairing, shifting ride, ERG ride or physical
failure recovery were tested during the unattended work. The temporary live
bridge used for read-only verification was stopped after the checks.

## Circumference trial prepared, 2026-10-24

The interactive service was idle (zero clients) before switching to
`--shift-mode circumference --shift-baseline-circumference 2.0
--shift-baseline-ratio 1.68`. It remains running as `ftms56-test.service` at
the usual ports, logging to `.local/circumference-test-2026-10-24.jsonl`.

Live KICKR5 checks established Cycling Power discovery, Wahoo control subscription,
and acceptance of the baseline command `48 20 4e` (2000.0 mm). The trainer sent
`01 48 01 00 20 4e` on the custom characteristic. The bridge now requires both
the TCP response and that matching Wahoo result before recording confirmation.
The GUI was checked in Chrome: trainer ready, circumference method active,
requested/confirmed 2000.0 mm, difficulty 50%, no Zwift clients yet.

All **108 tests pass**. Added socket-level checks exercise every community ratio
in both TCP/result orderings, a nondefault first gear, skipped gears, unchanged
ratio suppression, unknown ratios, out-of-range rejection, TCP write failure,
TCP acknowledgement without a Wahoo result, flat-grade preservation, ERG baseline
restoration, and baseline restoration after the last client disconnects. The
GUI JavaScript passes Node's syntax check.

Only the baseline circumference was written to real hardware during preparation;
the all-gear sequence used the fake trainer. Physical load response, interaction
with FTMS simulation on the real trainer, ride-start initialization and multiple
rides within one Zwift launch remain for the user ride test. Restoration writes
the configured 2000 mm baseline, not the unreadable original setting; the user's
usual circumference should be restored in the Wahoo app after the trial.

### First circumference ride feedback and calibration review

The user reported a KICKR6 gear sweep followed by KICKR5 mechanical shifting,
with excessive effort above approximately virtual gear 20. The trace confirms
initial ratio 1.68 (community gear 8), progression to gear 24, down to gear 1,
then back to gear 8. Sent KICKR6 grades ranged from -0.79% to +0.12%; virtual
gearing was not also applied as equivalent grade. Confirmed circumference ranged
from 892.9 to 6535.6 mm. The live ratios include 2.6099, 4.2399 and 5.4899, one
wire unit below the community decimals. Table checks now tolerate that rounding
while circumference calculation continues to use the exact received ratio.

The gear-8 anchor intentionally preserves physical gearing at gear 8, but is
not calibrated to the absolute virtual sprocket ratios. Assuming the physical
gear was 52/17, it raises the whole effective gearing by
`(52/17)/1.68 = 1.8207`. Gear 24 therefore has the development of approximately
ratio 9.995 on a 2000 mm wheel, rather than the requested ratio 5.4899. This
provides a concrete explanation for the excessive upper gearing, without proving
every detail of the trainer load model. Confirm the physical cog used during the
virtual test before changing that calibration.

With 52/17 confirmed and the same 2000 mm wheel reference, absolute-ratio
calibration would set `C = 2000 mm * received_ratio / (52/17)`: approximately
1098.5 mm at gear 8 and 3589.6 mm at gear 24. The physical 52/11 top gear is ratio
4.7273; the virtual top would still be approximately 16% higher. Both methods
retain the same 7.32:1 virtual range; calibration shifts the range rather than
compressing it.

At virtual gear 20, samples with reported cadence above 20 rpm had median
91 W and 24 rpm. At gears 22-24 FTMS reported zero cadence despite nonzero
power, limiting cadence-based analysis of that low-speed effort. Do not interpret
zero reported cadence as proof the rider stopped pedalling. The KICKR5 comparison
contains no mechanical cog labels, so it cannot establish a matched-cadence,
matched-gear power comparison. Analysis artifact:
`.local/circumference-ride-review-2026-10-24.json`.

### Automatic range/style display inference

The estimator was replayed against all 341 captured ratio messages, including
the four user tests, the preceding Mixed Terrain sweeps and a ratio-0 disable.
It identified the observed preset changes, inferred SRAM-style during the
All-Rounder rear sweep, and ended with front/rear position 1-1 (35/33). The
estimates never replace or round the ratio used for load calculations.

All **115 tests pass**, including preset starts, shared-ratio disambiguation,
mid-session range/style changes, unknown ratios, reset and preservation of exact
incoming ratios. JavaScript syntax validation passes. After repeated zero-power,
zero-cadence checks, the service was restarted for this display update. Zwift
reconnected automatically, sending ratio 1.0606. Chrome showed All-Rounder inferred,
gear 1, 35/33 and Sequential marked as a guess pending further shifts; Wahoo
confirmed 1262.6 mm under the unchanged gear-8 anchor. Load calibration was not
changed in this update.

### Tiny Races calibration, 2026-10-24

The user confirmed physical 52/17 for the upcoming four 14:00/14:15/14:30/14:45
local starts. After confirming zero power and cadence, the transient service was
recreated with both `--physical-ratio` and `--shift-baseline-ratio` set to
`3.0588235294117645`, retaining the 2.0 m reference circumference. This replaces
the prior gear-8 anchor with `C = 2.0 m * received_ratio / (52/17)`.
Zwift reconnected automatically, sent All-Rounder ratio 1.0606, and the KICKR5
confirmed the resulting 693.5 mm setting. No ride-feel claim is made from that
command acknowledgement. The user can verify during warmup before racing.

Raw trace rows now include shift method, physical ratio, baseline ratio and
baseline circumference so the two calibrations can be separated during analysis.
The same append-only trace remains active. A deployment/status snapshot with the
planned race start times is in `.local/tiny-races-calibration-2026-10-24.json`.
All 115 tests still pass. The user plans SRAM All-Rounder, possibly Climbing for
the final race; style inference will settle again after several shifts.

### Four Tiny Races completed

The user reports SRAM-style in races 1–2 and Sequential in races 3–4. Trace
review from 13:45 to 15:10 local confirms All-Rounder throughout; no Climbing
ratios were observed. The calibration metadata in every reviewed packet uses
physical ratio and reference ratio 52/17. Every non-restoration circumference
write matched `2000 mm * latest_received_ratio / (52/17)` within 0.05 mm.

All 403 circumference writes in this warmup/race/cooldown interval received both
successful TCP replies and exact matching Wahoo results. Median full confirmation
latency was 11.1 ms and maximum 97.4 ms. All 14,971 FTMS simulation results were
success. No TCP write errors or unsupported ratios were found.

| Fixed start-time window | User-reported style | Ratio updates | Confirmed circumference writes | Maximum confirmation latency |
| --- | --- | ---: | ---: | ---: |
| 14:00–14:15 | SRAM-style | 37 | 37 | 93.0 ms |
| 14:15–14:30 | SRAM-style | 63 | 63 | 97.1 ms |
| 14:30–14:45 | Sequential | 62 | 61 | 97.1 ms |
| 14:45–15:00 | Sequential | 131 | 132 | 96.4 ms |

These are fixed analysis windows from the planned starts, not inferred official
race boundaries. They include intermissions, and racing appears to continue beyond
15:00 in the power trace. Command and ratio-update counts can differ through
deduplication and transactions crossing a window boundary. They are not evidence
of missed shifts. No per-race average power is asserted from these windows.

The inferred style was SRAM-style throughout the first window, mostly SRAM-style
in the second with four Sequential estimates near the transition, and Sequential
throughout the third and fourth windows. Maximum All-Rounder circumference was
3138.5 mm, versus the previous uncalibrated 5714.3 mm for the same maximum ratio.

Journal review shows one uninterrupted client session from 13:52:12 until
15:07:29, covering all four races. Discovery timed out after a warmup disconnect
at 13:48 and again after the final disconnect at 15:07; both recovered before
another ride, with no trainer timeout logged during the race block. The trainer
is now ready, no clients attached, with the configured 2000 mm baseline restored.
This establishes transport/control continuity, not a calibrated force measurement
or proof of correct subjective load. User ride-feel feedback remains separate.

Raw analysis and per-second/minute power evidence are retained in
`.local/tiny-races-review-2026-10-24.json`; reproduce using
`PYTHONPATH=. python .local/review_tiny_races.py`. No service restart or hardware
changes were made during this post-ride analysis.

### KICKR5 display-name experiment prepared

At the user's request, the idle service was recreated with
`--shifting-name KICKR5_54BD --hide-kickr5`. The shifting DNS-SD instance and
proprietary device-info field 3 now use `KICKR5_54BD`. The pass-through profile
is no longer advertised (its listener remains available). The shifting service,
characteristics, protocol responses, capability fields, virtual MAC and serial
identity remain unchanged. In particular, serial `ftms56-kickr6` is retained:
this experiment changes display names, not every identity string. The 52/17
circumference calibration is unchanged.

Live DNS-SD browsing verified only the renamed shifting instance from the bridge,
plus the physical trainer's separate `Wahoo KICKR 54BD` instance. Service status
is ready and the trainer confirmed the 2000 mm baseline. Raw traffic is recorded
separately in `.local/kickr5-name-experiment-2026-10-24.jsonl`; the setup snapshot
is `.local/kickr5-name-experiment-ready-2026-10-24.json`. Both forms of device-info
response and hidden advertisement behavior are tested; all 117 tests pass.
Zwift acceptance with the renamed profile awaits the user's pairing test, and
any positive result must account for possible cached identity/capability state.

The user then reported the working entry still displayed `ftms56 KICKR6`, with
the physical `Wahoo KICKR 54BD` entry not offering shifting. The renamed bridge
trace confirms a connection at 17:47:15 and ratio commands at 17:48, including
All-Rounder gears 5–7. The bridge was advertising `KICKR5_54BD` and returning
that device-info name, so the displayed old label is consistent with cached
identity metadata; this first experiment does not settle name-based recognition.

For a clean follow-up, the idle service was recreated with the same names,
capabilities and 52/17 calibration plus `--shifting-id ftms56-kickr5-name-test`.
This changes the virtual MAC seed and both proprietary/DNS-SD serial values,
removing the old identity and its literal `kickr6` serial suffix. The physical
trainer's own advertisement remains separate and cannot be withdrawn by hiding
our bridge's pass-through profile. Live DNS-SD verifies the fresh identity under
`KICKR5_54BD`; trace is `.local/kickr5-fresh-identity-experiment-2026-10-24.jsonl`.
All 118 tests pass. User pairing of this fresh identity remains to be verified.

### BLE upstream implementation and live validation

The user authorized trying BLE from the current host, with a laptop closer to
the trainer as a fallback. The powered `hci0` adapter discovered `Wahoo KICKR
54BD` at BLE address `FD:CB:E7:3B:C2:2B`, distinct from the Direct Connect TXT MAC.
Scan RSSI ranged approximately -96 to -86 dBm. An initial probe using the system
Bleak 1.0.1 connected/read features but errored on disconnect. The application
extra uses Bleak 3.0.2/dbus-fast 5.2.0 in the project virtual environment.

An isolated non-advertised BLE-backed bridge on ports 36965–36967 established:

- Live GATT discovery: nine services; FTMS/CPS and Wahoo proprietary control.
- FTMS Features `034000000c600000`, matching the native Direct Connect inspection.
- Complete read-only inspection via our TCP pass-through, with actual incoming
  Indoor Bike Data notifications (zero power/cadence/speed with the bike idle).
- Successful custom circumference command and matching Wahoo indication at 2000 mm.
- Zwift 2.4 handshake/device-info responses through the shifting TCP profile.
- FTMS Request Control and a neutral SIM command, accepted by the trainer over BLE.
  The ratio used for this check preserved the existing 2000 mm circumference.
- Baseline restoration and automatic BLE reconnect after the test client closed.

After checking the working bridge had no clients, both temporary services were
stopped and the main `ftms56-test.service` was recreated with BLE upstream on
the usual ports. It retains `KICKR5_54BD`, the fresh experiment identity,
hidden pass-through advertisement, and 52/17 circumference calibration. Status
reports ready, BLE address/adapter, and confirmed 2000 mm baseline. No further
control command was sent on cutover beyond that same known baseline. Original
TCP service configuration is saved in `.local/before-ble-cutover-unit-2026-10-24.txt`.
The isolated BLE test service is stopped, avoiding two live controlling bridges.

All **122 tests pass**. Added tests cover GATT operations/property mapping,
subscription deduplication, real result forwarding separately from write replies,
fragmented/coalesced IPC traffic, errors, ambiguous UUIDs, waiting for BLE readiness,
and helper-loss cleanup. These are transport/control checks, not a BLE ride test.
No pedalling power, long-duration radio reliability, or force/load response over
BLE has yet been verified. Weak RF may require a closer adapter or laptop.

Artifacts: `.local/ble-kickr-inventory-2026-10-24.json`,
`.local/ble-through-tcp-inspection-2026-10-24.json`,
`.local/ble-shifting-verification-2026-10-24.json`,
`.local/ble-main-ready-2026-10-24.json`, and
`.local/ble-upstream-main-2026-10-24.jsonl` (active trace).

### User BLE-to-Direct-Connect test succeeded

The user reports Zwift initially did not find the bridge while the physical
trainer was still network-connected. After exiting Zwift, unplugging that
connection and restarting, Zwift showed our advertisement alongside the physical
trainer's BLE entry, and operation through our bridge worked correctly. Because
both discovery conditions and the Zwift session changed, this does not establish
that native Ethernet must be disconnected for BLE operation. Earlier simultaneous
BLE and native TCP bench access succeeded. Discovery caching/selection remains a
possible explanation for the first attempt, not a confirmed cause.

The actual Zwift client connected at 18:13:41 and disconnected at 18:14:59.
During 18:13–18:15, the BLE-backed main trace contains 26 ratio commands spanning
1.6666–3.6923, 19 circumference writes and 19 successful Wahoo results. Pending
rapid ratio changes can coalesce, so those counts need not be equal. FTMS results
include successful Request Control and 134 successful SIM commands, with no
nonzero TCP result codes. Incoming BLE telemetry includes pedalling up to 77 W
and 35 rpm. Thus this test extends the idle bench check to a real user pedalling
and shifting through the BLE-to-TCP path, under the fresh KICKR5 display identity.

Baseline restoration and reconnect succeeded after the user disconnected; the
main service remains BLE-backed, ready and idle at 2000 mm. Sustained ride/race
reliability at this radio signal level remains untested. Summary artifact:
`.local/ble-user-test-2026-10-24.json`. No service changes were made during review.

## Installation and documentation packaging

The pre-rewrite README was preserved verbatim as `README-plan.md` (SHA-256
`390e0a9f858d3c7bd2cd25626e6d6d9939c383da06420ba3a980e114409214c1`). The new
README describes the project, dependencies, user-local installation, JSON settings,
optional systemd user service, pairing and operation. Legacy TCP system-service
templates remain for links in the archived README; the installer uses the new
`deploy/ftms56.service.in` user-service template.

`install.py` was executed in temporary paths under `.local/install-validation`,
including a virtual environment path containing a space. The package built and
installed with no third-party TCP runtime dependencies. The installed command,
JSON validation and packaged GUI resource worked from `/tmp`, outside the source
checkout. A second install preserved the existing configuration. A foreground
installed-process smoke test against the fake trainer reached ready and served
the GUI without sending control writes. No physical trainer was used in that test.

The generated user unit passed `systemd-analyze --user verify`. Unit registration,
explicit start semantics, custom-unit preservation and config validation have
automated coverage; no new user service was enabled or started on this host.
All **131 tests pass**. The existing interactive BLE service was left running;
the installation checks did not reconfigure or restart it. Default install paths
were not populated during validation.

## Long BLE workout and transport selector (2026-10-26)

The user completed approximately 90 minutes of hard workout over BLE, reporting
at least one drop and automatic recovery perceived as 4–5 seconds. Journal review
finds a loss at 13:07:08, BLE reconnection at 13:07:17, trainer ready and Zwift
reattachment at 13:07:19, and the next ratio at 13:07:20. That is about 11 seconds
from logged loss to Zwift reconnect; perceived interruption can differ. The log
includes a GATT Unlikely Error but does not establish the underlying cause.

Added read-only DIRCON/BLE discovery in a bounded helper process and a GUI panel
with mutually exclusive checkboxes. Before an explicit GUI preference is saved,
DIRCON is preselected when discovered; scanning never switches the actual upstream.
User choices are saved to JSON-configured installations and retained across reloads
and restarts. Individual-argument runs retain choices only for that process.
Selection/scanning is blocked while Zwift clients remain connected. Known devices
only may be selected, the bridge's own advertisements are filtered, and old-link
baseline restoration precedes switching where possible.

The live discovery scan saw BLE `Wahoo KICKR 54BD` near -92 to -90 dBm and no
DIRCON advertisement. It therefore cannot establish a live two-transport switch
until Ethernet discovery is available again. Chrome verification used the actual
GUI against a local two-device fixture to check DIRCON initially checked, BLE
unchecked, exclusive switching of ticks, and Apply availability. The fixture was
stopped afterward. The live GUI also renders the real BLE discovery result.

The interactive service was idle before deployment and now runs from
`.local/interactive-config.json`, preserving its existing BLE target, identity and
52/17 calibration, while enabling GUI choice persistence. The user can select
DIRCON after it appears in Find trainers. Tests cover partial discovery failures,
both-device/default handling, active-session/origin guards, unknown endpoints,
switching both directions, config preservation, remembering the current choice
without reconnecting, and old-trainer baseline restoration. No live radio or
trainer changes were made during the automated tests.
The complete suite passes **140 tests**, JavaScript syntax validation passes,
and the live GUI/API include the selector. The BLE connection initially retried
after deployment and then became ready again; the GUI remains usable during recovery.

The user supplied a new trainer IP, `192.168.40.227`. A read-only Direct Connect
inspection succeeded on port 36866 and the Device Information serial matched the
original trainer inventory. mDNS discovery still did not return that endpoint.
With no Zwift clients connected, the interactive JSON configuration was changed
directly to that verified address and preferred transport TCP. Restart reached
ready immediately, with a confirmed 2000 mm baseline and the 52/17 calibration
preserved. The configured DIRCON endpoint remains visible in the selector even
when its mDNS advertisement is absent; BLE can be rediscovered separately.

### GUI circumference scaler (2026-10-26)

Replaced the GUI Trainer Difficulty control with a 50–150% circumference scale,
initially 100%. It multiplies the absolute circumference derived from each Zwift
ratio; disconnect/shutdown still restores the unscaled baseline. Legacy slope
configuration/API remains available, with no GUI control. The scale resets to
100% on process restart and is recorded in status and packet traces.

Validation: 142 tests passed, including simulator checks for 80/120/100% live
changes, unchanged simulation grade and measured power, baseline restoration,
idle behavior, invalid input and cross-origin rejection. JavaScript syntax and
whitespace checks passed. With no Zwift clients, restarted the live bridge;
verified the new GUI, exercised the HTTP scale endpoint at 90% and back to 100%
while idle, and confirmed trainer ready with 2000 mm baseline. Physical riding
feel with the scaler remains to be tested.

### Hot DIRCON/BLE standby and telemetry failover (2026-10-27)

Added an isolated upstream router with independent DIRCON and BLE reconnect loops.
Both subscribe to Indoor Bike Data and Cycling Power. A Device Information serial
match is required before using the standby; the verified serial is saved with JSON
configuration so a later restart can use a backup while the primary is offline.
Standby initialization reads metadata and subscribes without acquiring FTMS control
or writing circumference. Only the active control link writes settings. Handover
restores subscriptions, control, the confirmed circumference, and the last load and
start/stop settings before accepting further commands. Absolute/idempotent writes
may be retried after ambiguous transport loss; other writes fail rather than being
automatically repeated. Replies and exact control indications remain paired.

Telemetry selects the primary while healthy, using an adaptive silence threshold
(minimum 350 ms, maximum 2.5 s). Standby selection requires recent Indoor Bike Data.
A single recent standby measurement may bridge a transition; cached watts are not
repeated as invented high-rate samples. Primary recovery requires a stable period
and multiple measurements before telemetry switches back. Link rates, ages,
verification errors and telemetry/control sources are exposed in the status GUI.
New primary selection is still idle-only. When a discovery finds exactly one
opposite-transport candidate, it is retained as the standby and verified on connect.
A full simultaneous outage cannot provide fresh measurements or maintain control.

Live evidence, with no Zwift clients and no rider load:

- Simultaneous DIRCON at 192.168.40.227 and BLE on hci0 both connected and returned
  the same trainer serial. A 12-second sample measured 10.00 Hz DIRCON and about
  1.03 Hz BLE for both measurement characteristics. Local evidence:
  `.local/dual-link-rate-2026-10-27.json`.
- Forced closure/cancellation of each link independently passed TCP→BLE→TCP and
  BLE→TCP→BLE telemetry and control handover. The tests used zero grade and a
  known 2000 mm circumference, restoring that baseline afterward. Measured
  closure-to-standby selection was 0.021 s and 0.259 s respectively; these are
  software-induced disconnects, not cable-pull or RF-blackhole detection times.
  Local evidence: `.local/live-failover-2026-10-27.json`.
- BLE connection resets and a GATT Unlikely Error occurred during the live trials;
  independent reconnect recovered. Weak BLE RF remains a reason for the standby.
- The running bridge now retains DIRCON as primary and the verified BLE endpoint
  as standby. Both were connected in the live GUI, with DIRCON near 10 Hz and BLE
  near 1 Hz, baseline confirmed at 2000 mm, and no Zwift clients connected.

Automated independent peers cover dropped links, silent measurements, standby
failure, total outage without replayed power, serial mismatch, known-serial startup
through backup, lost acknowledgements, indication-before-reply ordering, control
state replay, non-idempotent retry prevention, and the same downstream Zwift socket
surviving primary failure and recovery with its ratio retained. Physical sustained
riding, race-load behavior, and actual cable/RF fault timing remain unverified.

Final checks: 157 tests passed; JavaScript syntax and `git diff --check` passed.
After the final restart, both links were connected and serial-verified, with
DIRCON at 10.00 Hz and BLE at approximately 1.02 Hz. Browser inspection confirmed
the primary/standby rows and live source/rate panel. The GUI avoids automatic
rescanning when a backup is already configured, leaving manual discovery available.

### Physical chainring and rear-cog settings (2026-10-27)

Added GUI tooth-count inputs and `/api/drivetrain`. Both counts must be integers
within 1–100. Applying them derives both the physical ratio and the circumference
baseline ratio, recalculates the current virtual gear, and preserves the scale and
unscaled restoration circumference. JSON configuration saves tooth counts and both
ratios atomically before applying them; a failed save leaves live calibration
unchanged. Existing configurations with ratios alone remain valid and do not have
fictional tooth counts inferred from them.

Validation: 169 tests passed, including live simulator recalibration from 52/17 to
52/14 with scale applied, unchanged grade and measured power, client retention,
baseline restoration, invalid inputs, cross-origin rejection, persistence/reload,
and failed-save handling. JavaScript syntax and whitespace checks passed. With no
Zwift clients connected, restarted the live service, applied the user's known
52/17 setup, and verified the browser fields, ratio 3.0588 and Apply gearing save
confirmation. The live baseline remains 2000 mm with scale at 100%.

### Virtual trainer naming (2026-10-27)

Default emulated names now use `vKICKR5` / `vKICKR6` in advertisements, status and
Zwift device-info responses. Explicit custom names remain supported. The running
bridge is named `vKICKR5_54BD`, verified in status and live mDNS discovery. Pairing
identity and physical trainer naming are unchanged. Updated GUI emulation labels
and README pairing instructions. Relevant protocol/bridge checks: 92 tests passed.

### External BLE Cycling Power input and zbook2 installation (2026-10-27)

Added read-only Cycling Power meter discovery and connection independent of FTMS
and the trainer control link. The input validates 0x2A63 optional field lengths,
reads signed instantaneous watts, decodes optional crank cadence for diagnostics,
and reads supported 0x2A65 features / 0x2A5D location metadata. It never writes to
the meter. Trainer discovery now distinguishes power-only advertisers so a power
meter is not automatically selected as the trainer's BLE standby.

The GUI selects trainer or a configured external meter as primary, retaining the
other as hot standby. Both watt readings, ages, current source and fallback state
are shown. Disconnection and measurement silence cause fallback to a fresh source;
return requires stable primary measurements. The configuration saves primary,
meter address/name/adapter. Source changes appear in the event log, and raw meter
packets plus source identity metadata enter an enabled trace.

Forwarding replaces power consistently in FTMS, Cycling Power Measurement and the
Zwift riding-data feed. External power notifications retain the actual meter update rate;
intermediate trainer FTMS packets carry speed/cadence without trainer power.
Trainer average power, energy and force/torque/balance fields are omitted when
inconsistent with external power. Cadence/control and ERG targeting remain with
the trainer; this does not implement external-meter ERG power matching or change
the virtual trainer's advertised identity.

Validation: 182 tests passed; JavaScript syntax and whitespace checks passed.
Independent simulated meter/socket checks cover CPS without FTMS, metadata reads,
absence of GATT writes, malformed fields, zero/negative watts, crank rollovers,
source silence/disconnect and stable recovery, both primary choices, consistency
across all three downstream formats, preservation of trainer cadence, and retention
of the connected downstream client during meter failure. Installer checks include
preserving BLE dependencies for a TCP trainer with an external BLE meter.

Installed on SSH host `zbook2` (reported hostname `zbookg2`, current LAN address
192.168.40.40), using its existing user SSH key. Source:
`/home/sl/work26/ftms56/ftms56`; installed app:
`/home/sl/.local/share/ftms56/venv`; config:
`/home/sl/.config/ftms56/config.json`; trace:
`/home/sl/.local/state/ftms56/packets.jsonl`. Installed Bleak 3.0.2 / dbus-fast 5.2.0
and the missing OS `avahi-utils` package. The generated `ftms56.service` user unit
is enabled and active, user lingering is enabled, and systemd unit validation
passed. Installed hashes for six runtime modules/assets match local source.

With zero Zwift clients, stopped the whiskey transient bridge and started the
laptop service to avoid competing trainer controllers. Preserved the virtual
`vKICKR5_54BD` pairing identity, 52/17 gearing and 2000 mm baseline. The laptop
connected via DIRCON at 10 Hz. Its BLE trainer standby was still searching at the
current location. Live mDNS discovery resolves the virtual trainer to zbookg2.local
at 192.168.40.40 (and the laptop's IPv6 address), rather than whiskey.

Browser validation at `http://zbook2:36865/` confirmed trainer readiness, the Power
source controls, trainer watts, and a successful empty power-meter scan with the
expected wake/move/retry guidance. An independent laptop BLE power-only scan also
returned no devices and no errors. Physical power2max discovery, its measurements,
and race/ride use remain to be tested after moving the laptop into range and
waking the meter.

### Zwift Play profile identification and proxy research (2026-11-03)

The user confirmed rechargeable Zwift Play controllers, rather than Click V2.
Added `controllers-discover` with manufacturer-based legacy left/right and linked
Play identification. Optional inspection reads standard firmware/hardware/battery,
dumps GATT properties, skips an existing host connection, avoids initializing
button traffic, and disconnects afterward. It refuses automatic inspection when
more than two candidate Play advertisers require an explicit address choice.

Staged the diagnostic module and CLI in zbook2's source checkout without replacing
or restarting its running trainer application. After the user powered on both
controllers, live inspection found the original manufacturer IDs 2/3, firmware
1.3.1 and hardware B.0 on both, each at 14% battery. The actual proprietary service
and its notify/write-without-response/read+indicate channels matched the published
Play profile; characteristic 6 was also present. Standard DIS, GATT and Battery
services were recorded. Detailed evidence remains in the ignored local artifact
`.local/play-inspection-2026-11-03.json` and the laptop's state directory.

The right disconnect exceeded the diagnostic's original two-second wait; direct
BlueZ Connected reads subsequently confirmed false for BOTH controller addresses.
The diagnostic's bounded disconnect wait is now five seconds. Neither button
initialization nor firmware changes were attempted, and no virtual controller was
advertised. The trainer service remained active and ready, with zero clients at
the initial check. Laptop hci0 supports peripheral advertising with five reported
advertising instances; this is not proof of two distinct virtual identities.

Documented the full verified profile, legacy/new firmware distinctions, protocol
references, virtual transport alternatives, analog remapping requirements,
press/release/neutral handling, pairing/reconnect leases and the anti-reacquisition
rule in `docs/controller-proxy-plan.md`. The game-facing proxy remains planned,
not proven or enabled. Initial full suite: 189 tests passed; all eight diagnostic
tests passed after adding the many-advertisers guard. Whitespace checks passed.

### Two separate virtual Play devices selected (2026-11-03)

The user chose separate virtual left/right Play devices to preserve all other
functions, and plugged the physical pair into charging cables for development.
Updated the controller plan to make this the selected architecture, rather than
a combined Ride-style emulation. It specifies independent identities, full GATT
profiles, per-side battery/feedback/unknown-channel routing, four independently
keyed physical/virtual sessions, surgical button-field changes and per-side
connection leases. Combined-controller and DIRCON controller experiments are
deferred alternatives, not automatic fallback behavior.

Read-only checks reconfirmed one BlueZ adapter on zbook2 and five advertising
instances; whiskey's USB adapter reports four advertising instances. The chosen
initial implementation uses a separate BLE adapter for each virtual controller.
Additional adapters and mixed central/peripheral capacity must be validated;
advertising-instance counts alone do not prove two independent virtual GATT
identities. No adapters were reset or re-addressed, no controller peripheral was
advertised, and the running laptop trainer service remained active. The eventual
sleep test must also be repeated unplugged, since charging may affect sleep/LED
behavior. The user was asked whether a spare USB BLE adapter can be attached to
zbook2. These are documentation changes; whitespace checks passed.

### First extra BLE adapter and peripheral preflight (2026-11-03)

Detected the user's added TP-Link UB500, USB ID 2357:0604, at hci1. Kernel logs
show RTL8761BU firmware loaded. It has a distinct address from built-in hci0,
is powered, and exposes GattManager1 and four advertising instances. The built-in
adapter exposes five. Stable hardware-address inventory is saved in ignored
`.local/play-adapters-2026-11-03.json`.

Temporary non-Zwift read-only GATT applications were used to check peripheral
support without advertising actual Play devices. An initial test helper mistakenly
overrode ServiceInterface.name; this was corrected, so the initial empty scans
are not evidence of RF failure. With the corrected helper, built-in hci0 rejected
the connectable advertisement (kernel/BlueZ Invalid Parameters 0x0d). The USB hci1
advertisement registered and was seen as ftms56R locally at about -40 dBm and
externally at about -90 dBm. A cross-radio GATT read timed out; a later external
connection attempt did not see the device during its scan. Actual characteristic
read/notification/indication operation is NOT validated yet.

The working topology is therefore planned as built-in central plus two USB
peripheral radios; the user was asked to add the second newer dongle. All temporary
GATT applications/advertisements were unregistered, both adapters reported zero
active advertising instances afterward, and the trainer was again ready with
DIRCON around 10 Hz and BLE around 1 Hz, with zero Zwift clients. No radio addresses
were changed and the trainer service was not restarted. Whitespace checks passed.

### Second UB500 address collision and adapter preflight (2026-11-03)

The user's second newer TP-Link UB500 is physically detected at USB 2357:0604,
kernel hci2, with RTL8761BU firmware. Both UB500s report the same factory address
E8:48:B8:C8:20:00. BlueZ explicitly logged `Bluetooth address for index 2 match
index 1` and did not export the second adapter on D-Bus. It was not merely missing
from the USB bus. The user was asked to swap only this second dongle for KINIVO or
older TP-Link, leaving the first UB500 in place. No address override, controller
reset or firmware modification was performed.

Added a read-only `controllers-adapters` diagnostic. It reports each exposed
adapter's address, powered state, GATT server and advertising capacity, plus kernel
radios hidden from BlueZ. Optional pair validation rejects duplicate addresses,
same-adapter choices, missing/offline/unsupported adapters and exhausted slots;
it explicitly does not claim a successful connection test. Ten controller
identification/adapter tests passed. The command was staged and run on zbook2,
reporting hci0/hci1 with zero active advertisements and hidden kernel hci2.
Full suite after the adapter preflight addition: 192 tests passed; whitespace
checks passed.

### Distinct replacement USB radio (2026-11-03)

The replacement Broadcom BCM20702A0 (0a5c:21e8, 5C:F3:70:A5:AB:1F) is exposed
as hci2 alongside built-in hci0 and the first UB500 hci1. Pair preflight passes
using the two USB hardware addresses. Both temporary non-Zwift connectable
advertisements registered simultaneously and were observed from whiskey; signals
were weak (roughly -94 dBm). Bluetooth characteristic reads timed out locally
and externally. Privileged direct D-Bus reads returned the expected left/right
bytes; this proves callbacks only. No working Play emulation or button remapping
is claimed.

Corrected advertising-slot accounting: BlueZ SupportedInstances reports available
slots; total capacity is SupportedInstances plus ActiveInstances. See the
[BlueZ advertising API](https://bluez.readthedocs.io/en/latest/advertising-api/).
Eleven controller diagnostic tests cover this and the earlier identification and
adapter checks. Temporary advertisements/applications were removed; all three
radios then reported zero active advertisements. Trainer status remained ready,
with DIRCON 10 Hz, BLE 1 Hz and zero Zwift clients. No trainer-service restart.
Full suite: 193 tests passed in 9.80 seconds; `git diff --check` passed.

### Windows client in the Zwift room (2026-11-03)

SSH to sl@vulcan reaches vulcan11, Windows 11 build 26200.9711 via Cygwin sshd.
Windows reports a working TP-Link Bluetooth USB adapter. Installed separate native
Python 3.12.10 and Bleak 3.0.2 under C:\Users\sl\ftms56-test (no PATH change),
leaving Cygwin Python and Zwift untouched. The user reports 30–40 cm between
laptop and tower. Windows measured the test advertisements at approximately
-56 dBm (UB500) and -64 dBm (Broadcom).

A Windows BLE connection discovered the Broadcom's test service and read `right`.
A later connection to the UB500, requesting only the test service with uncached
service discovery, read `left`. Thus both have individually completed real
Bluetooth GATT reads. Several other attempts timed out or failed during service
or descriptor discovery, including a later Broadcom attempt with the filter;
filtering has not been shown to resolve the underlying problem. Kernel logs
included an unexpected advertising-set-terminated event on hci1 and an unknown
ACL handle on hci2. These observations do not establish the cause. Neither
notifications/indications nor Play handshakes have been tested.

The final attempted concurrent test discovered only the Broadcom advertisement;
it completed five consecutive reads while connected. The UB500 was absent from
that scan, so simultaneous two-radio GATT operation remains unverified. Temporary
applications/advertisements were explicitly removed afterward.

### Opt-in Play proxy prototype and GUI (2026-11-03)

Implemented a separate two-radio BlueZ worker and independent legacy Play key
exchange/frame translation, with opt-in steering/shift field swapping. Unit
checks cover independently calculated HKDF/AES-CCM material, both forwarding
directions, authentication failure, fresh sessions on re-handshake, preservation
of unknown fields/braking/navigation, press/release mapping, new-wake gating,
virtual disconnect cleanup, stale/dead worker status, passive discovery and
controller errors leaving trainer operation intact. Full suite: 202 passed in
9.88 seconds. Python compilation, GUI JavaScript syntax and whitespace checks
passed. These checks do not establish physical controller or game compatibility.

Installed `[play]` on zbook2, with cryptography 47.0.0 and the existing Bleak
3.0.2. Added an external play-proxy.json with the identified physical/adapter
addresses, swap false, 120-second pairing lease and 15-second reconnect grace.
Backed up the previous bridge config before adding play_proxy_config. The bridge
was restarted only after confirming zero Zwift clients and no active controller
links. It returned to ready with TCP/BLE trainer connections.

Chrome rendered the deployed controller panel and its Start/Release/Re-arm/Swap
controls. Clicking Start launched the worker and showed separate left/right
physical, virtual, handshake, subscription, battery and packet fields. At this
stage both sides are waiting for physical advertisements. Real Play handshakes,
labelled button mapping, both virtual connections in Zwift, feedback, channel 6
behavior, sustained ride use and unplugged sleep remain unverified. The proxy
worker was left running, swap off, for the user's next wake/pairing check.

### First right-side ride and explicit per-side recovery (2026-11-03)

The user reported successful pairing of virtual right and an in-ride button
response after release/re-arm attempts. Inspection confirmed right physical and
virtual links, established crypto, subscription, 68 button packets and zero
authentication errors. Left had expired its independent pairing window and was
blocked/not advertising. That explains the final absence; the earlier discovery
failures are not fully explained. Kernel hci1 advertising errors are still an
unresolved observation. Initially re-armed only the missing side, preserving the
working right connection.

Added an explicit game-facing state machine per side: offline, advertising,
pairing, active, recovering, sleeping. Physical Play setup is serialized on the
central radio. Both halves get a full initial window once both advertise. An
active game session keeps its missing partner available; when no game session
remains, finite grace/release preserves battery sleep. Handshake/subscription
failures retry after 45 seconds without rebuilding the physical link. Separate
Retry left/right actions and missing-side Re-arm protect an established partner.
The GUI/API expose state age and bounded transition history; events also reach
the journal. Explicit clean release no longer appears as a worker failure.

Tests cover delayed second availability, finite idle windows, partner retention,
failed-pairing recovery, physical-link preservation, independent advertisement
refresh, no reset of healthy sessions, repeated traffic not extending failed
pairing forever, subscription loss and late disconnects during sleep. Full suite:
211 passed in 9.90 seconds. Python compilation, GUI JavaScript syntax and
whitespace checks passed.

Installed on zbook2 after verifying Zwift disconnected; the user also confirmed
Zwift was closed. Worker restarted with swapping off. Live API reported right
physical connected/virtual advertising (44% battery), left awaiting physical
advertisements, no proxy error, zero Zwift clients, trainer TCP 10 Hz and BLE
about 1 Hz. HTTP served both new Retry controls and the virtual state display.
Browser automation could not refresh/inspect this revision due a browser-tool
error; no fresh rendered-UI validation is claimed. Both-side Zwift pairing and
button remapping still require another physical test.

### Four independent machines; physical enable/disable (2026-11-03)

The user explicitly superseded the paired lifecycle: virtual left/right and
hardware left/right must operate independently. Removed all pairing/sleep/idle
leases, reconnect grace and partner-retention decisions. Physical connections
are explicitly enabled/disabled in the GUI; while enabled, discovered devices
are connected and failed/dropped links retry indefinitely. A single central-radio
lock serializes connection starts, without tying their lifetimes together.

Virtual profiles register without hardware and own their key exchange and
transmit counters. Each hardware endpoint independently initializes its physical
Play session. Plaintext is forwarded/re-encrypted across available endpoints;
missing hardware discards/counts commands and never queues stale haptics. Hardware
loss releases buttons without changing the virtual key or connection. A virtual
disconnect changes neither hardware key nor physical connection. It refreshes
only its own advertisement. Either virtual side alone is a valid ready state.
The unknown characteristic 6 remains cached/raw and is not fully validated.

New tests exercise all four state machines, virtual-only handshake/read/write,
physical drop/reconnect/disable preserving an established virtual key/counter,
virtual disconnect/rekey preserving hardware, old-generation notification
rejection and no command replay. Obsolete lease/sleep tests were replaced. Final
suite: 206 passed in 9.96 seconds; Python compilation, GUI JavaScript syntax and
whitespace checks passed.

Native Windows BLE probes on vulcan individually completed encrypted handshakes
with virtual right (authenticated idle 0x15 packets) and virtual left (0x07 neutral
and 0x15 idle packets), with hardware disabled. Left required a targeted hci1
power cycle before discovery; no other radio was powered off. Later scans saw
both, but repeated Windows connection attempts still timed out intermittently.
No claim of reliable simultaneous pairing or a completed new Zwift ride is made.

A native right-side BLE connection then remained connected and received
33 authenticated packets, with no authentication errors, across physical-enable
and physical-disable API commands. Actual physical handshakes did not complete
in that toggle check: journal showed BlueZ InProgress failures. This proves
virtual-session preservation through the toggle, not physical input delivery.
The test artifact is ignored .local/independent-play-toggle-2026-11-03.json.

The toggle test exposed duplicate implicit scans while the shared scanner was
already active. Physical managers now wait for that scanner's BLEDevice rather
than creating implicit scans by address. Failed pre-session attempts no longer
emit repeated neutral frames. Those final fixes are covered by tests; physical
connection after waking the controllers still requires a live check.

Installed the final version on zbook2, with virtual devices running, hardware
connections disabled and swapping off. Removed unused legacy lease/grace fields
from its external Play config with a retained before-independent backup. HTTP
serves the new physical toggle and four-state display; browser automation has
not revalidated the rendered layout in this revision. Trainer health is checked
separately from controller availability.

### TP-Link duplicate-address cause confirmed by vendor (2026-11-03)

Reviewed the original kernel/BlueZ journal while the Play proxy was stopped.
At 10:32:09 the second 2357:0604 USB adapter enumerated as hci2 and loaded the
RTL8761BU firmware/config successfully. BlueZ then logged `Bluetooth address for
index 2 match index 1`. Both units had reported E8:48:B8:C8:20:00, matching the
previous local inventory. USB enumeration and firmware loading were not the
reason BlueZ omitted that adapter.

TP-Link's own knowledge-base article, "How to Edit the MAC Address for Bluetooth
Adapter" (2024-10-31, updated 2024-11-01), confirms that UB500/UB5A V1 units may
share a MAC address and fail when used together. It says the usual MAC changer
does not work on those models and directs users to technical support. It lists
UB500/UB5A V2 and UB500 Plus V1 as having unique addresses:
https://community.tp-link.com/en/home/forum/topic/713450

This establishes a vendor-documented identity issue matching our observation;
it does not determine the printed hardware revision of the user's units. Check
the physical Ver label. Matching chipsets could reduce test variables, but must
have distinct addresses and still need Linux peripheral-mode validation. No
address changes, firmware writes or adapter resets were performed for this
investigation; the proxy remains stopped for the user's USB rearrangement.

### Three-chipset peripheral comparison on zbook2 (2026-11-03)

With the Orico hub moved next to vulcan's TP-Link antenna (approximately 20 cm
apart), all three external adapters enumerated with distinct addresses. The
built-in Intel adapter remained available for physical-device connections.
The normal Play proxy stayed stopped throughout this comparison.

| Adapter | USB ID | Bluetooth address | Hub port | Successful sessions |
| --- | --- | --- | --- | --- |
| CSR / BlueCore family | 0a12:0001 | 00:1A:7D:DA:71:15 | 2-6.1 | 1 / 3 |
| Broadcom BCM20702A0/A1 | 0a5c:21e8 | 5C:F3:70:A5:AB:1F | 2-6.4 | 0 / 3 |
| TP-Link / Realtek RTL8761BU | 2357:0604 | E8:48:B8:C8:20:00 | 2-6.2 | 0 / 3 |

Each adapter ran the same production virtual-left profile in isolation, with
physical controllers disabled. The native Windows Bleak client on vulcan ran
three cycles per adapter: fresh six-second discovery, connection/service setup,
independent encrypted Play handshake, and three authenticated idle notifications
before disconnecting. This was a protocol probe, not an actual Zwift ride test.
Ignored `.local/chipset-*.json` files retain the client results.

When discovered, Windows measured RSSI between -34 and -38 dBm. Most failures
timed out during connection/service setup before the encrypted handshake; later
attempts sometimes did not rediscover the advertisement. The successful CSR
attempt completed the handshake and received three authenticated notifications.
One success in three attempts does not establish a reliable chipset winner.
Broadcom also reports a missing BCM20702A1 firmware patch in the kernel log;
no firmware or driver changes were made for this baseline comparison.

A separate Linux-client control from whiskey found the Realtek peripheral at
approximately -84 dBm and timed out twice. The much weaker signal makes that
control inconclusive for separating Windows behavior from Linux peripheral
behavior. HCI tracing is needed to locate the connection/service setup failure;
these results alone do not identify a firmware, BlueZ, or Windows cause.

All comparison servers were stopped afterward. All four laptop adapters were
powered with zero active advertisements, and the normal Play proxy remained
stopped. The trainer bridge remained ready with verified DIRCON telemetry at
10 Hz and BLE standby telemetry at approximately 1 Hz.

### Nearby Linux client control: zbook5 (2026-11-03)

Connected to `sl@zbook5` (actual hostname `zbookg5`, kernel 6.14.0-37-generic,
BlueZ 5.79-2ubuntu1.1). Its built-in Intel 9460/9560-family adapter is
04:EA:56:18:36:E7, USB 8087:0aaa. Installed only an isolated test environment
under `/home/sl/ftms56-test`, with Bleak 3.0.2 and cryptography 47; no bridge
service, firmware changes, or Bluetooth service restarts were installed there.

Repeated the same three-cycle encrypted-session probe against each zbook2
adapter, with physical forwarding disabled and the normal Play proxy stopped.

| Peripheral on zbook2 | Successful sessions | RSSI at zbook5 | Observed failure |
| --- | --- | --- | --- |
| CSR | 0 / 3 | -72 to -68 dBm | First connection reached services, then GATT Unlikely Error; two connection timeouts |
| Broadcom | 0 / 3 | -60 to -57 dBm | Three connection/service setup timeouts |
| Realtek | 0 / 3 | -66 to -61 dBm | Three connection/service setup timeouts |

The first CSR attempt returned from Bleak connect but failed before the Play
handshake; its precise failing subscription was not instrumented. Subsequent
Broadcom/Realtek probes recorded the failing stage as connect/service setup.
The server observed some incoming BLE connections but no completed encrypted
Play handshake. This reproduces failures with another client OS and radio;
it does not establish which layer or chipset causes them. Discovery signal was
stronger than whiskey's earlier -84 dBm control but weaker than vulcan's.
Client reports were retained under ignored `.local/zbook5/` in the checkout.

The initial physical-left control probe did not discover the sleeping controller.
After the user woke both Plays, direct controls from zbook5 succeeded for each:

| Physical controller | RSSI | Connection after scan | Handshake after scan | Authenticated packets |
| --- | --- | --- | --- | --- |
| Left F4:63:0E:01:3F:90 | -80 dBm | 1.83 s | 2.85 s | 3, no authentication errors |
| Right E9:14:30:9F:80:2E | -72 dBm | 1.72 s | 2.58 s | 3, no authentication errors |

Both returned opcodes 0x15 and 0x2a. These are single successful control sessions,
not endurance or button-remapping tests. They establish that the same Linux
client and protocol implementation can communicate with real Plays even at
weaker signal than most virtual-adapter probes. The virtual-peripheral
connection/GATT path remains suspect, without isolating application, BlueZ,
firmware, or radio as the cause. Unprivileged btmon failed with Operation not
permitted; no privileged HCI capture was collected in this pass.

Reversed roles for an additional server-radio control: the same virtual-left
implementation ran temporarily on zbook5's built-in Intel adapter, with vulcan
as client. An initial six-second scan missed it; a subsequent independent scan
saw the correct address/name/manufacturer identity at -54 dBm. The next session
completed the encrypted handshake and three authenticated notifications. A
three-cycle repeat then passed twice, with one discovery miss. Across these
five connection attempts, three completed encrypted sessions and two missed
discovery. Successful-session RSSI ranged from -58 to -54 dBm; no authentication
errors were reported. The successful single session and three-cycle repeat
reports are retained as `.local/zbook5/intel-first-success.json` and
`intel-repeat.json`.

Intel on zbook5 is therefore a useful working virtual-peripheral reference,
but these short tests do not establish reliable reconnection or a chipset-only
cause: host workload differs, and zbook2 has BlueZ 5.79-2ubuntu1.3 versus
zbook5's 5.79-2ubuntu1.1 (both use kernel 6.14.0-37-generic). All temporary
peripheral processes were stopped afterward; no persistent proxy was enabled
on either laptop. The main zbook2 trainer bridge remained ready, with DIRCON
at 10 Hz and BLE standby near 1 Hz.

### Hub moved to zbook5; full installation and partial repeat (2026-11-03)

Installed the current checkout on zbook5 under
`/home/sl/work26/ftms56/ftms56`, with the user-local venv and systemd unit created
by `install.py --ble --systemd`. Installed the Play extra as well. Copied the
existing trainer/drivetrain configuration and Play config, changing the Play
central adapter to 04:EA:56:18:36:E7. Configuration validation passed. zbook5's
dependencies match the probes: Bleak 3.0.2, dbus-fast 5.2.0, cryptography 47.0.0.

Verified zero Zwift clients before stopping zbook2's trainer service and starting
zbook5's. The trainer bridge is running at http://zbook5:36865/, with verified
DIRCON at 10 Hz and BLE standby near 1 Hz. zbook5's service was started for this
comparison but has not been enabled at boot; zbook2's existing service is stopped
and its previous boot enablement remains unchanged. The normal Play proxy stays
stopped for isolated radio tests.

The same three USB adapter addresses enumerated, powered, on zbook5. Repeated
three-cycle probes using the production virtual-left profile, with physical
controller forwarding disabled:

| Server adapter on zbook5 | zbook2 Linux client | vulcan Windows client |
| --- | --- | --- |
| CSR 00:1A:7D:DA:71:15 | 0 / 3 | 1 / 3 |
| Broadcom 5C:F3:70:A5:AB:1F | 0 / 3 | 1 / 3 |
| Realtek E8:48:B8:C8:20:00 | Interrupted for hardware swap | Not run |

For both completed Linux cases, the first attempt returned from service
discovery but stalled at subscribing to TX indications; later attempts timed
out during connect/service setup. CSR RSSI was -55 to -57 dBm; Broadcom was
-64 dBm. Windows completed authenticated sessions on CSR at -46 dBm and on
Broadcom at -52 dBm; its other attempts missed the six-second discovery window.
Additional test-helper logging records D-Bus method headers without key or
packet payloads. Successful Windows sessions show StartNotify, WriteValue and
Confirm; no production protocol behavior was changed by this instrumentation.
Reports/logs are retained under ignored `.local/hub-flip/`.

The user then proposed replacing the nano TP-Link on vulcan and moving the two
antenna-equipped TP-Link radios from whiskey/vulcan onto zbook5's hub. Stopped
the test runner, in-progress Realtek client, and all temporary peripherals before
that rearrangement. Confirmed zero active advertisements on all four zbook5
adapters, normal Play proxy stopped, and trainer bridge still ready. The partial
Realtek run is excluded from success-rate comparisons.

The user clarified the product labels: the small TP-Link units are Bluetooth
5.0, and the antenna-equipped units are Bluetooth 5.3; earlier conversational
references to "3.0" were incorrect. These are user-reported product labels,
separate from the USB/HCI identities measured above. Vulcan's replacement nano
radio was verified through WinRT as E8:48:B8:C8:20:00. At the initial post-swap
check, zbook5 still enumerated only the Intel, original nano and CSR devices;
neither antenna unit had appeared in USB enumeration yet. Further antenna-unit
tests were held pending physical connection verification. No test result is
attributed to the proposed antenna configuration at this point.

### Two antenna-equipped TP-Link adapters on zbook5 (2026-11-03)

After reseating, both adapters appeared in USB and BlueZ, powered and with
distinct identities:

| Adapter | Address | USB path | Linux client zbook2 | Windows client vulcan |
| --- | --- | --- | --- | --- |
| Previously on whiskey | 0C:EF:15:47:87:15 | 1-5.4 | 0 / 3 | 1 / 3 |
| Previously on vulcan | 3C:78:95:84:CC:B7 | 1-5.1 | 0 / 3 | 1 / 3 |

Both have USB ID 2357:0604 and load RTL8761BU firmware 0xdfc6d922, the same
driver/firmware family measured on the nano units. hciconfig reports HCI/LMP
5.1 for both under this firmware; the user's Bluetooth 5.3 product label is
recorded separately and does not by itself establish different silicon.
Vulcan's current client radio was separately verified through WinRT as the
Bluetooth 5.0 nano, E8:48:B8:C8:20:00.

Each of the four cases used three fresh six-second discovery scans, the same
virtual-left profile and independent Play encryption, and required three
authenticated notifications per successful session. Tests ran one peripheral
and one client at a time with physical forwarding disabled. These are short
protocol probes, not Zwift game, simultaneous two-Play, or ride/endurance tests.

For 0C:EF:15:47:87:15, Linux saw -49 to -46 dBm but all three connection/service
setup attempts timed out. Windows saw -52/-60 dBm: one connection timeout, one
successful encrypted session, and one discovery miss. For 3C:78:95:84:CC:B7,
Linux saw -51 to -49 dBm: the first attempt reached service discovery then
stalled subscribing to TX indications, and two later attempts timed out during
connection setup. Windows saw -68 dBm: one successful encrypted session, one
connection timeout, and one discovery miss. Both Windows successes received
opcodes 0x07 and 0x15 with zero authentication errors. The short discovery window
is part of this baseline and a miss does not prove that longer discovery would
fail. The strong Linux signal and continued failures do not support attributing
all failures to range; they do not isolate the underlying stack/firmware cause.

Retained client summaries and server D-Bus method-header logs under ignored
`.local/antenna-test/`, including `summary.json`. Updated zbook5's external Play
config to use 0C:EF:15:47:87:15 for virtual left and 3C:78:95:84:CC:B7 for virtual
right, preserving a `play-proxy.before-antenna-pair.json` backup. Physical
connections and button swapping remain disabled. All comparison servers were
stopped afterward; all three zbook5 radios have zero active advertisements and
the normal Play proxy remains stopped. Trainer readiness and verified DIRCON
10 Hz / BLE standby approximately 1 Hz were checked after cleanup. No firmware,
kernel, BlueZ, or production protocol changes were made for these tests.

### Paired HCI traces: MIDI interference and early ACL loss (2026-11-03)

Captured bounded btmon sessions on zbook2 hci0 (client) and zbook5 hci1
(0C:EF:15:47:87:15 peripheral). Increased discovery to 20 seconds and kept the
same Play implementation. The baseline still failed during connection setup
after 42.05 seconds, despite discovery at -56 dBm.

The traces show unrelated Bluetooth MIDI reads during service discovery,
`Insufficient Encryption`, SMP pairing, and a user-confirmation request. Tested
disabling BlueZ's MIDI plugin alone, then WirePlumber's MIDI monitor alone;
both variants still showed the security-pairing sequence. Interrupted those
multi-cycle runs after observing the continued failure; they are not complete
three-cycle comparison sets. With both components disabled on zbook5, an
initial Linux session succeeded and a subsequent three-cycle run passed 3/3.
Each delivered three authenticated Play packets with zero authentication errors.
Connect times after discovery in the repeat were 3.24, 2.97 and 5.67 seconds.
No client cache deletion or Play protocol change was required.

The effective host settings and rollback are documented in
[bluez-midi.md](bluez-midi.md). They remain applied on zbook5 only. The original
BlueZ service file was not edited; the daemon option is in a new systemd drop-in.
WirePlumber's audio monitor remains enabled. No kernel or firmware was changed.

Windows did not improve in this run: with the same 20-second discovery window,
two connection timeouts and one discovery miss produced 0/3 successes. ZwiftApp
was confirmed closed. Tested an independent minimal Python GATT server exposing
only a readable value, notifications and indications, without ftms56 imports or
Play encryption. Windows discovered it at -52 dBm but timed out during connect
after 40.16 seconds; no application read/subscription completed.

A separate HCI capture of that minimal Windows test isolates packet ordering:

| Trace time | Event |
| --- | --- |
| 28.250284 | Incoming ACL handle 24: Windows ATT Exchange MTU Request |
| 28.251354 | LE Enhanced Connection Complete establishes handle 24 |
| 28.381892 | BlueZ sends its own ATT Exchange MTU Request |
| 28.472379 | Windows answers BlueZ's request |

Windows' first request arrived 1.070 milliseconds before the connection event.
The matching kernel log reports `ACL packet for unknown connection handle 24`.
No response to Windows' original MTU request appears in the capture, while
subsequent reverse-direction GATT traffic works. This is strong evidence that
the early packet was discarded below the application and caused this timeout;
it does not establish that every previous discovery miss has the same cause.

An upstream patch proposal describes the same USB interrupt/bulk endpoint
ordering issue and queues early ACL packets:
https://lkml.iu.edu/hypermail/linux/kernel/2607.3/14640.html
The review requests implementation changes, so this is not evidence of a
released fix. No specific fixed kernel release was established in this session.
zbook5 runs 6.14.0-37-generic; its cached apt metadata offers that same kernel,
and installed btusb has no early-ACL/poll-sync module option. A kernel/driver
workaround needs separate validation rather than a blind BlueZ upgrade.

Captures, decoded logs, kernel evidence and client reports are retained under
ignored `.local/bluez-diagnostic/`; local captures have mode 0600. The minimal
server/client scripts are diagnostic artifacts, not installed product features.
All capture and temporary peripheral processes were stopped after testing.
The normal Play proxy remains stopped and the trainer bridge on zbook5 is ready.

### 2026-11-03 — btusb kernel-module experiment

Verified zbook5 kernel/source/header version 6.14.0-37.37, Bluetooth core and
USB driver modular, Secure Boot disabled, poll synchronization compiled in,
and HZ=1000. Built a btusb-only diagnostic patch using the exact Ubuntu source
and installed headers; no Bluetooth-core structure changes. Build and shared
imported-symbol CRC checks passed. Details and rollback are in
[btusb-kernel-test.md](btusb-kernel-test.md).

The first attempted insertion failed because `modprobe -r btusb` also unloaded
its helper modules. Stock restoration then produced duplicate `isoc_alt` sysfs
entries, USB suspend refcount warnings, and a kernel page fault. The subsequent
unload blocked; the candidate had not loaded. This is a failed live deployment,
not a failed connection test of the patch. Saved the kernel journal and obtained
user approval to reboot and load the candidate at startup instead.

Staged the candidate under the exact kernel's `updates/ftms56` directory and
created a module-options file with `poll_sync_min_ms=4`; `modinfo -n btusb`
selected the candidate. The stock file was not overwritten. The staging script
completed and requested reboot after `sync`. It did not run `update-initramfs`
(the preflight found no btusb module in that image).

The host continued answering ping but rejected new SSH sessions during shutdown.
Requested a local screen check/power cycle from the user. Post-boot verification,
Windows reconnect tests, and restoration of the normal trainer service remain
pending. The main ftms56 and WirePlumber user services had been stopped for the
module replacement; the Play proxy was already stopped. No claim of a working
kernel fix is made from the successful build alone.

### 2026-11-03 — patched module after local reboot

The user completed the reboot locally (reporting the machine had been mid-boot).
Verified the running module's `poll_sync_min_ms` parameter is 4 and all three
radios are present. Original stock-module hash is unchanged. No new refcount
warning/page fault occurred. Adapter enumeration changed to hci1 for Intel,
hci2 for left 0C:EF, and hci0 for right 3C:78. Updated the backed-up trainer and
power-meter configuration to hci1; Play resolves adapter MACs already.

With the same 20-second scan and single-controller Windows client as before,
0C:EF passed 3/3 reconnects, including encrypted handshake and three verified
notifications each. Connect times after scanning were 17.30, 6.39, and 9.03 s.
The initial capture now shows LE Connection Complete at 37.508400, Windows MTU
request at 37.519168, and the bridge's MTU response at 37.559779. No unknown-handle
errors were logged. This supports the workaround; reboot/cache effects are not
separately controlled, and it is not a sustained Zwift ride test.

Started the normal proxy with physical links disabled and tested both virtual
sides concurrently from Windows for five reconnect rounds. Each session held a
10-second encrypted stream. With a 20-second per-connection timeout, 8/10 passed
(four on each side); all passing sessions received 11 authenticated packets,
with no authentication errors. The other two timed out in connect. Both devices
were discovered on every round. One failed right-side attempt reached HCI
connection-complete around 21 seconds after the connection phase began, followed
by a successful MTU exchange, consistent with exceeding the test client's limit.
No unknown-handle errors occurred; the existing `Unexpected advertising set
terminated event` messages still appear on disconnect. Do not claim the kernel
patch fixes all connection delays or advertising behavior.

The trainer service was restored: DIRCON about 10 Hz and BLE standby about 1 Hz.
Found `avahi-utils` absent on zbook5 and installed it to support trainer mDNS
publication; restarting the bridge to activate publishing follows the tests.

Repeated three paired rounds with a 40-second per-connection limit: 6/6 passed,
all with 11 authenticated packets and no authentication errors. Actual connect
times were 1.83–4.73 seconds, so this run did not need the added allowance and
does not prove that increasing the timeout solves the intermittent delays.
Across the post-patch tests, 17/19 attempts passed: 3/3 single, 8/10 paired with
20-second limit, and 6/6 paired with 40-second limit. No unknown-handle errors,
refcount warnings, or page faults appeared in the post-reboot kernel log. Existing
advertising-termination messages remain. These are WinRT/Bleak protocol tests,
not an actual Zwift UI pairing test or sustained ride.

Stopped all diagnostic clients/captures, restarted the normal bridge after the
Avahi installation, and started its two virtual Play advertisements. The physical
side and button swapping remain disabled for the user to enable in the GUI.
The experimental module remains installed for this kernel; rollback is documented
in [btusb-kernel-test.md](btusb-kernel-test.md). Evidence is retained under ignored
`.local/kernel-patch/`, including single/paired Windows JSON results, HCI captures,
post-boot kernel log, and a GUI status snapshot showing both virtual sides active
with zero authentication errors. No application protocol changes were made for
this experiment.

Post-test discovery exposed a separate network configuration issue: zbook5's
Ethernet interface has both 192.168.40.41/24 and 10.0.0.1/8. Avahi resolves
`vKICKR5_54BD` through `zbookg5.local` to 10.0.0.1, confirmed from zbook2 as well
as locally. Asked whether the secondary address is intentional before changing
network configuration. This affects trainer network discovery, not the BLE Play
results. The GUI remains directly reachable at http://192.168.40.41:36865/.

The user subsequently authorized removal of 10.0.0.1/8. Removed only that address
from NetworkManager's saved `Wired connection 1` profile and from the live
`enp0s31f6` interface, without cycling the connection. Verified the remaining
address is 192.168.40.41/24, gateway remains 192.168.40.254, a fresh SSH connection
works, and ftms56 remains active.
A fresh Avahi browse from zbook2 now resolves `vKICKR5_54BD` to
192.168.40.41:36866, confirming corrected discovery from another LAN host.

During the subsequent Zwift test, both virtual Plays connected and authenticated,
but trainer pairing failed. Found 10.0.0.1/8 had returned on the live interface
while NetworkManager's saved profile still contained only 192.168.40.41/24.
Deleting the live address with `ip address del` had not updated NetworkManager's
applied connection state. Ran `nmcli device reapply enp0s31f6` successfully;
verified both the kernel and NetworkManager now list only 192.168.40.41/24.
Windows hostname resolution then returned only 192.168.40.41 for IPv4. A Zwift
trainer client subsequently connected and sent protocol requests, while both
physical and virtual Play sessions remained active with zero authentication
errors. No bridge or Bluetooth restart was required for this correction.

### 2026-11-03 — steering/shifting swap update prepared

Implemented per-side paddle hysteresis and mapped-control GUI status. Verified
threshold jitter, held input, release, simultaneous small-button/paddle input,
left/right independence, opaque/brake/navigation field preservation, encrypted
forwarding, neutral release/reset, and the connected-client mapping-change guard.
Focused tests: 27 passed. Full suite: 210 passed on rerun; the initial run had
209 passes plus an unrelated bridge-fixture setup error from duplicate randomly
allocated listener ports. JavaScript syntax check and `git diff --check` passed.

Updated source/tests/README staged at `/home/sl/ftms56-swap-staging/` on zbook5.
The existing Zwift session was still connected, so the live installation and
mapping were left unchanged pending the user's confirmation that the session
was finished. No network settings were changed for this feature.

### 2026-11-03 — swap update deployed for next Zwift test

After the user exited Zwift, verified zero trainer clients and both virtual Play
clients disconnected. Built old/new wheels from the host checkout, confirmed
new wheel contents match the staged mapper/proxy/GUI files, and installed without
changing runtime dependencies. Rollback package/config/source files are retained
on zbook5 at `~/.local/state/ftms56/swap-update-20261103-143637/`. The first install
validation command had a shell-quoting error and rolled back automatically; the
corrected deployment script then installed and validated successfully.

New wheel SHA-256:
`b38ab20a1c096c753b3eb2cad273fe6c22c41696edfd4b94d99aa84c29eff3ab`.
Set startup defaults `swap=true`, `hardware_enabled=true`, and
`release_threshold=20` (existing press threshold 30 and shift field 7 retained).
Restarted the bridge and started the virtual Play worker. Live status confirms
swapping enabled, both physical handshakes active without errors, both virtual
sides advertising, and DIRCON trainer telemetry at 10 Hz. HTTP serves the new
physical-input/mapped-controls labels. BLE trainer standby was still reconnecting
at this initial check. No network configuration changes were made.

The deployment establishes software readiness only. Labelled physical-button
mapping and the swap-enabled Zwift ride still require the user's next test.

### 2026-11-03 — first swapped-game test exposed shift-field mismatch

User reported virtual Play pairing took approximately 10–15 seconds per side.
In-game, the large paddles did neither steering nor shifting, while small shift
buttons continued shifting. Live status confirmed swapping was enabled and
there were no authentication failures. This does not validate the swap.

The older MAKINOLO write-up and QZ `.proto` label field 7 as shift, but QZ's
`src/zwift_play/controllerNotification.h` decoder labels field 6 as shoulder and
field 7 as power. Using field 7 explains the observed unchanged small-button
shift and suppressed paddle steering. Requested labelled left shoulder/paddle
presses; no presses arrived during the initial two-minute status capture.

While Zwift was disconnected, backed up the Play configuration to
`play-proxy.before-field6.json`, set `shift_field=6`, and restarted only the Play
proxy. Trainer process and network configuration were untouched. The existing
mapper supports this setting. Added regression coverage for field-6 shifting,
field-8 steering, releases and field-7 power preservation on both sides;
15 focused protocol/independence tests passed. A longer bounded status capture
is recording the requested presses. Labelled physical confirmation and the next
swap-enabled game test remain outstanding.

The first proxy restart after changing `shift_field` encountered BlueZ
`Already Exists` registration errors on both virtual sides. A clean proxy stop,
five-second cleanup interval, and restart restored both advertisements without
a Bluetooth service or trainer restart. Field 6 remains explicitly configured;
the library's legacy field-7 default has not yet been changed pending the
requested labelled hardware confirmation.

### 2026-11-03 — labelled left-button capture confirmed mapping and sensitivity

The user held the left small shift button and then operated the left paddle.
Recorded small-button input: field 6=0, field 7=1, steering field 8=0. Corrected
output: field 6=1 and field 8=199 (zigzag -100); release returns to neutral.
This physically confirms field 6 for this controller, rather than field 7.

Four recorded paddle samples had field-8 wire values 7, 11, 23, 31, decoding to
-4, -6, -12, -16, each followed by neutral. None crossed the previous press
threshold of 30. Set the live Play configuration to press threshold 3 and release
threshold 1, retaining field 6 and swapping enabled. Backed up the prior settings
to `play-proxy.before-light-paddle.json`, stopped/restarted only the Play proxy
with a five-second cleanup interval, and preserved the trainer service/network.
Replay regression coverage verifies that all four captured presses now produce
shift press/release, the small button produces steering/release, and field 7 is
preserved. Focused suite: 30 passed. Source defaults and README example now use
field 6; the installed package uses its explicit field-6 configuration. General
library sensitivity defaults remain 30/20; this host's 3/1 is calibrated to the
observed input. No claim yet of the corrected mapping succeeding in-game or of
right-side labelled confirmation. Capture retained in
`.local/play-mapping/swap-labelled-field6.jsonl`.
Both physical Plays subsequently completed their handshakes and both virtual
advertisements are available with the calibrated configuration. Full suite:
213 passed; JavaScript syntax and whitespace checks passed. Updated source and
tests are synced to the host checkout; the live behavioral correction is the
explicit Play configuration, so no additional package/bridge restart is needed.

### 2026-11-03 — corrected swap confirmed in Zwift

User confirmed that the field-6 mapping with calibrated 3/1 paddle thresholds
worked in-game. Reported approximately 12 seconds for Zwift to recognize/start
using each virtual Play, ending with an individual vibration/buzz on each
physical controller. Live inspection shows both physical and virtual sessions
active with zero authentication errors; host messages continue to reach both
physical controllers. This confirms short in-game swapped operation, not yet a
sustained ride or a measured repeat-rate test.

The current mapper preserves held/released states and has no synthetic shift
repeat timer. It maps each decrypted button packet and publishes it immediately;
the virtual one-second loop sends idle heartbeats, not button/shift events. Any
hold-repeat behavior currently observed in Zwift is therefore not a bridge
repeat-rate setting. Faster synthetic press/release sequences would be a new,
optional behavior requiring measurement of Zwift's accepted cadence and special
handling of simultaneous-button SRAM front shifts.

### 2026-11-03 — optional held-paddle shift repeat

Added a GUI selector for None and 1–5 repeats/sec. None preserves native held
states. With swapping enabled, a single held paddle produces an immediate 50 ms
press, release, and further presses at the chosen rate. Incoming physical held
reports do not reset the timer or overwrite the synthetic release intervals.
Other control fields are copied from the latest mapped packet. Release,
neutralization, and virtual disconnect clear pending repeats; inactive hardware
cannot generate new pulses. Both held paddles suspend the pulse streams and
preserve held states for the SRAM gesture. Rate changes require released paddles.
The GUI setting applies to the current worker; JSON `repeat_rate` defaults to 0.

Full suite: 227 passed, followed by the additional socket-level rate-validation
test passing. Coverage includes all five timings, duplicate held reports, delayed
event-loop wake-up without catch-up bursts, encrypted notifications, preservation
of other fields, release/drop cancellation, two-paddle behavior, and strict API
validation. JavaScript syntax and whitespace checks passed. Actual accepted
shift cadence and SRAM gesture behavior still need an in-game test.

Built and byte-verified the deployment wheel on zbook5. The prior installed
package and current calibrated Play configuration are backed up under
`~/.local/state/ftms56/repeat-update-20261103-151656/`. Before installation the
host still reported a trainer client and both virtual Play sessions connected,
and vulcan still showed ZwiftApp.exe running. Asked whether the remaining app is
idle before interrupting those connections; installation has not yet occurred.

The user confirmed that Zwift's workout-selection screen had kept its links open,
then fully closed Zwift. Installed the verified wheel after observing no game
clients, restarted the bridge, and started the Play proxy. Installed package
bytes match the wheel; all prior Play configuration values were preserved, with
only `repeat_rate=0` added. The served GUI contains the selector. Live API tests
set and observed rates 1, 2, 3, 4, 5, and 0 without command errors, leaving None
selected. Both physical Plays completed their handshakes, both virtual sides are
advertising without errors, and trainer DIRCON (10 Hz) and BLE (1 Hz) are connected
and verified. In-game pulse acceptance and SRAM chord behavior remain untested.

### 2026-11-03 — faster repeat choices after game test

User confirmed synthetic repeat works in Zwift: roughly eight seconds to move
from gear 1 to 24 with None, versus five to six seconds at 5/sec (rough manual
timing). Changed GUI, configuration and API choices to None or 5, 6, 7, 8, 9/sec
as requested. Pulse duration remains 50 ms. All five higher-rate timing cases,
release handling, encrypted forwarding, SRAM chord suppression and API range
validation passed: 26 focused tests. JavaScript syntax and whitespace checks
passed. The higher rates still need in-game verification.

Installed the byte-verified wheel on zbook5 after confirming no game clients.
Rollback package and configuration:
`~/.local/state/ftms56/repeat-update-20261103-152712/`.
The served selector contains exactly 0, 5, 6, 7, 8, 9. Live API smoke tests
acknowledged each choice without errors and left None selected. Both physical
Plays are active, both virtual sides are advertising, and trainer DIRCON is
verified at 10 Hz after restart.

### 2026-11-03 — extra initial repeat delay for single shifts

User reported difficulty producing a single shift with the higher repeat rates.
Added an adjacent Extra delay before repeat selector: 50, 75, 100, 125 ms,
default 100 ms. The initial press is immediate, its release remains at 50 ms,
and the first repeated press is scheduled at one repeat interval plus the extra
delay. Later repeats use the regular interval. Release during the initial wait
cancels the pending repeat. None ignores the delay and keeps native held states.
Both settings require released paddles and apply to the current worker; JSON
`repeat_delay_ms` configures the startup delay. Existing SRAM chord handling
suspends repeats while both paddles are held.

259 tests passed, including all 20 rate/delay combinations, unchanged subsequent
intervals, release during the initial wait, fresh taps, command validation and
rejection of delay changes while held. JavaScript syntax and whitespace checks
passed. The new wheel was byte-verified; prior package/configuration backup on
zbook5: `~/.local/state/ftms56/repeat-update-20261103-171127/`.
Installation completed with no game clients connected. Installed package bytes
match the wheel and prior calibrated configuration is preserved. The live GUI
serves exactly the four delay choices; API checks acknowledged all choices without
errors. Left the current worker at repeat None and extra delay 100 ms. In-game
single-tap feel remains to be checked by the user.

### 2026-11-03 — provisional local Play shifting

Implemented local shift prediction from the same published press edges sent to
Zwift, including the selected repeat/delay behavior. Duplicate held reports do
not generate extra predictions. The worker emits immediate IPC events and the
bridge selector watches its stdout pipe, avoiding status/telemetry polling
latency. Pending ratios are separate from the authoritative Zwift ratio.
Confirmations retire matching pending commands; older confirmations do not
rewind newer predictions. Different ratios correct to Zwift; absent confirmations
expire after 750 ms. Unknown/ambiguous gearing, SRAM chords, pending reversals,
ERG/pass-through and inactive sessions skip prediction. Controller resets and
unsubscription cancel pending intent. The GUI provides an enabled-by-default
live switch and synchronization counters, plus trainer and Zwift acknowledgement
timing measured from the published press.

271 tests passed. Socket-level test with an independent trainer peer and real
subprocess IPC proves a circumference write is acknowledged before the simulated
Zwift ratio response; matching confirmation causes no duplicate write. Coverage
also includes multiple pending shifts, coalesced confirmations, mismatch and
timeout restoration, stale/already-confirmed events, gear limits, ambiguous
models, SRAM rear ratios, edge detection, unsubscribed input, and ERG/pass-through
isolation. JavaScript syntax and whitespace checks passed. This is software
validation; actual latency improvement and ride feel remain unmeasured.

Deployed to zbook5 with no trainer or virtual Play game clients connected.
Installed package bytes match the verified wheel; calibrated Play settings were
preserved. Rollback package/configuration is under
`~/.local/state/ftms56/repeat-update-20261103-233113/` (host-local timestamp).
The live GUI serves the prediction switch/status, and API smoke checks toggled
prediction off/on successfully, leaving it enabled. Repeat remains None with
100 ms initial extra delay. Real Zwift confirmation timing remains a ride test.
Both physical Plays subsequently became active, and both virtual sides advertise
without errors. Trainer DIRCON and BLE backup are connected and verified at
approximately 10 Hz and 1 Hz respectively. Startup included left Play stale-device
and handshake retries plus a trainer BLE timeout; both recovered automatically.

### 2026-11-04 — current bridge installed on zbook2

Synced the current source, tests, documentation and deployment files to
`/home/sl/work26/ftms56/ftms56` on zbook2 and installed a freshly built wheel into
its existing user venv. Verified installed package bytes against the wheel and
staged source; `pip check`, trainer/Play configuration parsing, BLE/crypto imports,
and repeat-delay/prediction import smoke checks passed. Configuration files and
systemd unit are byte-for-byte preserved. The service remains stopped, with its
existing boot-enabled setting unchanged; no trainer or controller connections
were opened for this deployment.

Backup of the previous package, metadata, source and configuration:
`~/.local/state/ftms56/update-20261104-094308/`. The existing Play configuration
still specifies old virtual adapter addresses `E8:48:B8:C8:20:00` and
`5C:F3:70:A5:AB:1F`, field 7, threshold 30, swap off and physical connections
disabled. It needs the intended dongle addresses and the verified field-6/3/1
mapping calibration before a current swapped-Play test; this version-only push
did not change those settings. No physical ride test was performed on zbook2.

### 2026-11-04 — moved virtual Play dongles to zbook2

Detected the two antenna adapters on zbook2: left `0C:EF:15:47:87:15` is hci2,
right `3C:78:95:84:CC:B7` is hci1. Both expose GATT server/advertising support.
The physical central remains built-in Intel `A4:C4:94:C6:64:79` on hci0; the
running patched btusb still reports the 4 ms floor. zbook5's bridge is stopped.
Backed up zbook2's Play configuration to
`~/.config/ftms56/play-proxy.before-hub-20261104-094956.json`, assigned the dongles,
and applied the tested field-6 swap with press/release thresholds 3/1. Hardware
connections are enabled, repeat is None, extra delay 100 ms. Local prediction
is enabled by the current bridge default.

Started zbook2's bridge and Play proxy. GUI is `http://192.168.40.40:36865/` and
serves the current repeat, delay and prediction controls. Trainer DIRCON/BLE
are connected and verified at 10/1 Hz; vKICKR5_54BD mDNS publication is established.
Both virtual Plays advertise independently with no proxy/scanner errors. Neither
physical Play initially advertised; requested the user wake them before claiming
controller connection validation. No Bluetooth MIDI or network configuration
changes were made on this host.

### 2026-11-04 — delayed left Play discovery on zbook2

Right Play connected and authenticated on hci0, while left remained in waiting
for advertisement with no connection attempts. The user reported a flashing blue
left power light. A ten-second hci2 antenna scan found left
`F4:63:0E:01:3F:90` at -66 dBm; a separate hci0 scan returned zero advertisements
of any kind. BlueZ reported hci0 discovering, and a bounded HCI capture showed
ongoing right Play/trainer ACL notifications but no advertising reports. zbook5
remained stopped and ZwiftApp.exe was absent on vulcan.

Issued a scoped `btmgmt --index 0 --timeout 5 stop-find -l`; BlueZ automatically
restarted discovery. This did not immediately recover left within the first
20-second observation. Later, the second capture recorded left advertisements
at -74/-83 dBm, successful LE connection, then application handshake completion
at 10:16:00 host-local time. Those advertisements preceded the subsequent
read-supported-states command and second discovery refresh, so the exact cause
of recovery is not established. No bridge, Bluetooth daemon or adapter restart
was performed; right's original connection remained active throughout.

The second btmon process crashed in userspace while decoding the diagnostic
traffic. The bridge and controllers continued running; this was not a kernel
panic. Traces and text are under `~/ftms56-diagnostics/` on zbook2. Both Plays
subsequently stayed active for at least 49 seconds (left) and 697 seconds (right),
with zero authentication errors/reconnects. Trainer DIRCON/BLE remained verified
at 10/1 Hz. The user added a spare CSR adapter `00:1A:7D:DA:71:15` (hci3,
USB 0a12:0001); it is available but unassigned because the existing physical
connections recovered. Both virtual Plays remain advertised for the Zwift test.

### 2026-11-04 — isolate continuous Play discovery from client connections

Reviewed the user's `trainer_dashboard` scanner-child architecture, Linux
external-scanner selection, eight-second scan windows and connection-side device
resolution. The previous Play worker ran its continuous BleakScanner and both
BleakClients in one process. It already passed BLEDevice objects (avoiding the
usual MAC-only implicit lookup), but still shared Bleak/BlueZ manager state.

Added `ftms56.play_scanner`: a dedicated subprocess streams bounded JSON
advertisement records containing the actual BlueZ path. The proxy reconstructs
BLEDevice objects, preserving adapter/address identity and avoiding implicit
lookup in the connection process. The scanner renews discovery every eight
seconds, sends heartbeats, exits on parent-pipe EOF, and is independently reaped
and retried on process failure, stale heartbeat or a stalled scan cycle. Existing
physical/virtual sessions are untouched by scanner restart. Known removed-device
errors clear the stale candidate and wait for a fresh advertisement. GUI status
includes scanner PID, cycle/advertisement counts and restart/error information.
Trainer/power helpers retain their existing separate processes and sequential
scan-before-connect behavior.

Full suite: 278 passed, plus a subsequently added real-subprocess parent-EOF
cleanup test passed (279 distinct passing tests). Coverage includes JSON/backend
identity handoff, avoiding implicit client scans, wrong-adapter/stale rejection,
scan renewal, real IPC, cancellation/reaping, scanner failure independence and
fresh-advertisement recovery after BlueZ removes a device. JavaScript syntax and
whitespace checks passed. Hardware improvement remains to be established.

Installed on zbook2 after verifying no Zwift clients, with rollback package/config
at `~/.local/state/ftms56/repeat-update-20261104-103418/`. Installed package bytes
match the verified wheel. Live process inspection showed scanner PID 4868 under
Play proxy PID 4867, with a distinct `ftms56.play_scanner` command. Five scan
cycles produced 107 advertisement callbacks and six accepted Play reports. Both
physical Plays authenticated; left had two startup retries, right none, and both
had zero authentication errors. Both virtual Plays advertised; trainer DIRCON
and BLE were verified at 10/1 Hz.

With Zwift still disconnected, deliberately sent SIGTERM only to scanner PID
4868. Supervisor restarted it as PID 4950; it completed two scan cycles and
reported 224 advertisement callbacks. Every one-second sample kept both physical
handshakes active; reconnect/auth-error counters stayed left 2/0, right 0/0.
Trainer remained ready. Scanner restart count 1 is from this intentional test,
not a spontaneous failure. This confirms discovery process recovery without
tearing down established physical sessions; it does not establish long-ride
reliability or prove the precise cause of the earlier silent discovery.

## 2026-11-04: Longer initial shift-repeat delay

User reported single shifts remained difficult at 125 ms extra delay. Live setting
was 6/sec plus 125 ms: expected first repeated press at 292 ms. The tail of the
prediction history contained pairs about 299 and 296 ms apart, consistent with
that timer; the history does not distinguish physical re-presses from generated
repeats, so paddle chatter is not excluded. No repeat-timer defect was found.

Added extra-delay choices 250, 375, 500 and 750 ms, preserving existing options
and timing semantics. First press remains immediate; subsequent repeat rate is
unchanged. API now shares the timing module's delay validator. All 310 tests
passed, including expanded delay/rate combinations, encrypted forwarding at
longer delays, release cancellation, a half-second single press and rapid manual
taps. Whitespace check passed.

Installed on zbook2 after verifying trainer clients and both virtual Play links
were disconnected. Backup: `~/.local/state/ftms56/repeat-update-20261104-105620/`.
Installed module/GUI bytes match the staging source. Live GUI serves all new
choices; API restored the user's 6/sec rate and reports 500 ms extra delay.
Saved startup delay is now 500 ms; startup rate remains None. At 6/sec this gives
about 667 ms before the first repeat. Actual single-shift feel with the longer
delay still needs user testing.

## 2026-11-04: Physical Play disable incident and GUI separation

Preserved three hours of bridge, BlueZ and kernel journals, process/service
state, Play configuration and initial API status in
`.local/diagnostics/play-drop-20261104-100811/`; original remote snapshot is at
`~/ftms56-diagnostics/play-drop-20261104-110825/` on zbook2. The host clocks differ
by one hour. Review notes distinguish observed events from inferred cause.

Both physical sessions transitioned active -> disabled at 11:04:35 zbook2 time.
The bridge, Play proxy and scanner continued; no preceding physical loss event
or reconnect was logged. Both virtual sessions remained until Zwift exited.
The user noted the hardware-enable button was above the delay menu and may have
been clicked accidentally. This fits the state transition but cannot be proven
from the old log, which omitted control requests. No evidence here establishes
internal Play button latency: complete physical down/up timestamps were absent.

Moved connection buttons into a collapsed Connection controls section, separate
from shift selectors. Added validated control-request logging in the bridge and
applied/rejected command logging in the proxy. Extended the existing session
regression test to cycle delay choices sixteen times without changing physical
tasks, connections or virtual keys. Targeted bridge/proxy tests: 81 passed.
JavaScript syntax, HTML control grouping and whitespace checks passed.
Deployment prepared with rollback at
`~/.local/state/ftms56/repeat-update-20261104-111037/` on zbook2.
Installed while all Zwift links were disconnected. Live API verifies both physical
Plays active, trainer ready, hardware enabled and runtime settings restored to
6/sec plus 250 ms. Served GUI contains the new section; journal records both
requested and applied delay/rate commands with hardware_enabled=True. Recovery
journal and post-update status were added alongside the original evidence,
with a SHA-256 manifest; complete evidence copied back to zbook2 as well.

## 2026-11-04: Fast release A/B control

Added `fast_release` (strict boolean, default false) to Play configuration,
status, live API and GUI. Off retains the configured release threshold; on
releases below the press threshold (threshold minus one). Current host uses
press=3, normal release=1, fast release=2. Only the analogue-to-button mapping
changes; initial/repeat timing and controller firmware are unchanged. Both
paddles must be released before toggling. Both sides update without reconnects,
and effective thresholds are exposed in status and shown beside the checkbox.
Existing command audit logs record requested/applied mode changes.

Full suite: 320 passed. Tests cover both directions, unchanged press threshold,
normal/fast release, preservation of other fields, strict boolean API validation,
held-input toggle rejection and cancellation of pending repeats on release at 2.
Switching back restores release at 1 while preserving physical and virtual keys.
JavaScript syntax and whitespace checks passed. Actual A/B feel remains a ride
validation task; narrower hysteresis can admit extra paddle jitter.

Prepared/installed on zbook2 with no Zwift clients connected, rollback at
`~/.local/state/ftms56/repeat-update-20261104-112033/`.
Live API toggled on/off and confirmed both sides' thresholds 3/2 then 3/1;
journal records both commands as applied with hardware enabled. Installed bytes
match staged source; live GUI serves the checkbox. Final state: Fast release
off, repeat 6/sec plus 250 ms, both physical Plays active and trainer ready.

## 2026-11-04: 425 ms delay and pre-workout log snapshot

Added 425 ms between 375 and 500 in the delay validator, GUI, error text,
documentation and parameterized timing/API checks. Targeted tests: 145 passed;
JavaScript syntax and whitespace checks passed.

Preserved the Fast release test status plus three hours of bridge/BlueZ/kernel
journals, process state and clock information in
`.local/diagnostics/fast-release-test-20261104-103343/`, also copied to
`~/ftms56-diagnostics/fast-release-test-20261104-103343/` on zbook2, with SHA-256
manifest. Capture settings: Fast release on, 6/sec, 750 ms extra delay. Zwift
held trainer and both virtual-controller connections; installation was staged
pending an idle window or explicit restart authorization.


## 2026-11-04: Shift timing recorder, dual displays and bounded held repeats

Added independent outgoing/returned gear displays, with inferred Sequential or
SRAM labels and half-second direction arrows. Compact `/api/shift-status`
updates about every 50 ms; actual timing statistics use server monotonic event
timestamps, not browser polling. Matching is independent of trainer prediction.
Only unique one-to-one returned ratios contribute to mean/population standard
deviation; coalesced, unmatched, reversed/ambiguous, stale-IPC and expired events
are excluded and counted. The display does not measure Zwift rendering time.

Start button test resets statistics and enables a persistent JSONL recorder in
`~/.local/state/ftms56/shift-tests/`. It captures raw full button fields with BLE
callback and decode times, mapped magnitude/button state, published shift edges,
returned ratios, control changes and trainer queued/acknowledged writes. Stop
recording closes the file. These timestamps measure reported duration and software
transport, not finger movement or actual trainer resistance response.

Max auto-shifts offers 2/3/4/5 total presses including the initial press (default
5), resetting after release. Applies only to synthetic 5–9/sec repeat mode;
None and native SRAM two-paddle gestures retain existing behavior. Live changes
require released paddles. The previously staged 425 ms option is included.

Full suite: 359 passed. Coverage includes all cap/rate combinations, fresh-press
reset, strict API input, physical/virtual trace paths, matched timing mean/stddev,
coalescing/reversals/timeouts/late IPC, unknown labels and durable recording.
JavaScript syntax and whitespace checks passed.
Installed on zbook2 after verifying all Zwift links idle; package bytes match the
staged build. Rollback: `~/.local/state/ftms56/repeat-update-20261104-164946/`.
Live API accepted all four caps and reported their application. Final settings
preserve Fast release on, 6/sec and 750 ms delay; cap=5. Chrome headless rendered
the actual dashboard and both large panels; screenshot saved in
`.local/diagnostics/shift-display/dashboard.png`. This checks rendering/layout,
not physical-button-to-screen latency. Recording started at
`~/.local/state/ftms56/shift-tests/shift-test-20261104T235107.800412Z.jsonl`.
Both Plays authenticated after the restart (right required three startup retries).
Trainer DIRCON ready at 10 Hz; BLE standby was still reconnecting at this check.
Final readiness check: both physical Plays active, trainer DIRCON and BLE standby
connected, and recorder running. Actual button/ride acceptance remains pending.

## 2026-11-05: Native Zwift repeat explains sent/returned gear divergence

Preserved live status and recorder snapshot under
`.local/diagnostics/native-repeat-20261105-135502/`. The GUI showed outgoing
inferred gear 4 but received gear 6. Trace has one right press (id 62), followed
by ratios for gears 4/5/6 at +299/+600/+801 ms, with no additional press edges.
Live rate was None (0), Fast release off, delay 500 ms, cap 5. None forwards held
state for native Zwift repetition, so the last-sent estimate can stay behind
returned ratios. This is consistent with native repeats, not proof of physical
hold duration: raw tracing was absent in this segment.

Recorder continued across explicit proxy stop/start, but the restarted worker
reset raw tracing and runtime options. Started a fresh recording without touching
live links/settings, at `shift-test-20261105T215537.007045Z.jsonl`; requested
three isolated taps to establish the held duration from fresh raw evidence.

Prepared (not deployed while Zwift connected) two narrow changes: proxy start
re-enables raw trace when a recording is open, preserving its file/statistics;
GUI None label clarifies that Zwift repeats. Two targeted regression tests pass;
whitespace check passes. These changes do not alter shifting behavior.

## 2026-11-05: One short shift pulse per decision, including repeat Off

User requested one Zwift shift per bridge circumference decision. Repeat rate 0
now means Off (single shift): an immediate press is released after 50 ms (or
sooner on physical release), and continued held reports remain released until a
fresh physical press. Synthetic repeat modes retain timed pulses and caps.
Unsapped controls and the existing SRAM two-paddle chord explicitly retain
native held-state behavior. A native chord returning to single-pulse mode is
tracked separately so it cannot leave a stuck press.

Matching Zwift ratios confirm the canonical predicted target, including the
known tiny encoding difference, without another trainer write. Actual differing
ratios and timeout/cancellation still reconcile to Zwift. The prior raw-trace
restart fix is included: restarting a proxy while recording re-enables its trace.

Tests cover the seven measured native hold durations (331-691 ms) plus a five
second hold producing one pulse, encrypted held-report masking, new physical
presses, chord exit, exact/rounded confirmations and mismatches. Suite: 372 passed,
one unrelated socket-test setup hit duplicate ephemeral ports; that test passed
when rerun alone (373 distinct passing tests). Earlier targeted set: 197 passed.
JavaScript syntax and whitespace checks passed.

User explicitly authorized restart with Zwift connected. Built verified wheel
and installed on zbook2 with rollback at
`~/.local/state/ftms56/repeat-update-20261105-150309/`. Repeat remains Off for
single-pulse hardware validation; actual one-change acceptance needs live taps.
Live check: installed bytes match staged source; GUI serves Off (single shift).
Trainer and its Zwift client reconnected; both physical Plays are active and both
virtual Plays advertising pending Zwift reconnect. New raw recording is active:
`shift-test-20261105T220355.860956Z.jsonl`. Rate 0, Fast release off, delay 500 ms
(inactive with repeat Off) retained. No physical tap has yet validated this build.

## 2026-11-05: Live paddle press/release thresholds

Added an Apply thresholds form and strict live API action
`{"action":"thresholds","press":50,"release":30}`. Both sides update as one
validated pair, without reconnecting or changing virtual keys. Integers only:
press 1–100, release 0 to press minus one; changes are rejected while either
mapped shift is held. Startup still uses existing JSON threshold/release_threshold
settings. GUI changes last until proxy restart, matching other runtime controls.

Fast release remains a separate override to press minus one. GUI shows configured
and effective thresholds, disables release editing under that override, and
waits for both sides to report the new settings before confirming application.
The raw test trace now includes effective thresholds on every mapped sample.

109 targeted protocol/proxy/socket tests passed, including invalid API values,
atomic held-state rejection, live-key preservation and replay of a recorded
100 -> 24 -> 100 dip: 3/1 produces one press, 50/30 produces two. This is an
algorithm check, not proof that each dip represents an intentional finger tap.
JavaScript syntax and whitespace checks passed. User authorized restart. Initial checks showed all Zwift links disconnected,
but Zwift reconnected during build preparation. The installer refused the first
attempt; installation proceeded under the existing explicit restart authorization.
Installed package bytes verified against stage; rollback is
`~/.local/state/ftms56/repeat-update-20261105-173825/`. Live API applied 50/30 to
both sides, then restored 3/1. Fresh recording started at
`shift-test-20261106T003916.415526Z.jsonl`. Both physical Plays became active;
trainer and Zwift trainer link reconnected. Chrome headless rendering verified
the new numeric fields and Apply button; screenshot retained at
`.local/diagnostics/paddle-thresholds/dashboard.png`. Runtime single-shift mode,
Fast release off and baseline thresholds 3/1 retained for user A/B selection.

## 2026-11-05: optional repeat undo on paddle release

Added live Off/75/100/125/150/200 ms undo window. First press remains immediate; only the latest automatic press can be undone. A matching changed ratio is required before the opposite pulse, preventing incorrect shifts away from gear limits. Confirmation-before-release and release-before-confirmation, timeout/mismatch/new-input cancellation, discrete opposite press/release, API validation and local circumference restoration are tested. A physical press interrupts an in-flight correction without losing its own rising edge.

Validation: full suite 394 passed; one additional physical-interruption regression passed separately (395 distinct tests). JavaScript syntax check passed. Real Play/Zwift ride behavior remains untested. Deployment is staged separately and requires reconnecting active Zwift clients.

Deployment completed on zbook2 after user authorized the Zwift restart. Installed all 26 package files verified byte-for-byte against staging. Backup: `~/.local/state/ftms56/undo-update-20261105-184127/`. Live settings retained: 5/sec, 375 ms extra delay, cap 3, thresholds 50/30, Fast release off, local prediction on; repeat undo enabled at 150 ms. Both physical Plays active and virtual Plays advertising; trainer DIRCON ready at 10 Hz and BLE standby connected at 1 Hz. Served GUI and headless Chrome render verified. Fresh recording: `shift-test-20261106T022354.933396Z.jsonl`. Actual undo behavior in Zwift still awaits the user test.

## 2026-11-05: whole-press commitment and local-only provisional shifts

Replaced per-repeat undo with a whole-press classification window and a globally serialized committed pulse queue. Regression tests cover the captured 721 ms single (two local provisional repeats discarded; one actual Zwift tap), holds crossing 750 ms (all queued without opposite correction), 50 ms press/release spacing, delayed event-loop execution, reset while physically held, queued reversals with repeated ratios, HTTP validation and local circumference transfer without double application. The GUI first display now follows requested trainer ratio, including provisional changes; the returned-ratio display and response timing use actual Zwift traffic.

Full suite: 391 passed in 12.86 seconds. JavaScript syntax and diff whitespace checks passed. Obsolete per-repeat-undo tests and module were replaced by the new classifier/queue tests. Ride timing at the chosen pulse spacing remains unverified.

Deployment completed while Zwift was disconnected. Preserved 5/sec, 250 ms extra delay, cap 3, 50/30 and Fast release off; enabled 750 ms single-press classification. Both physical Plays active, both virtual endpoints advertising, DIRCON 10 Hz and BLE standby approximately 1 Hz. Installed package verified against staging; headless GUI render verifies the new selector and trainer-request display. A final queued-opposite-side regression exposed and fixed false native-chord classification; all 30 affected controller/classifier tests pass (392 distinct tests including the earlier full suite). Removed the unused old module from the wheel by clearing stale build output; final clean wheel SHA-256 4733f14199d59e2ab6edb841029935e1dd26bedbf4718eb10cfe9e2abf33b20f. Pre-feature backup: `~/.local/state/ftms56/commit-update-20261105-195006/`. Fresh recording: `shift-test-20261106T025155.054717Z.jsonl`. User ride test remains outstanding.

## 2026-11-19: i3nuc installation

Stopped and disabled zbook2 ftms56 at user request. Installed current source with BLE/Play dependencies on `sl@i3nuc` (`192.168.40.207`, Ubuntu 25.10, kernel 6.17.0-5-generic, Python 3.13.7). Enabled systemd user service and lingering. Persisted configs copied; planned physical central changed to USB CSR `00:1A:7D:DA:71:15` because NUC has no detected internal Bluetooth. Virtual radio identities retained. Trainer/power-meter hci indices must be verified after hub transfer.

Verified 26 installed source files, configuration validation and an encrypted Play round trip with the new Python dependencies (bleak 3.1.0, dbus-fast 5.2.0, cryptography 47.0.0). GUI/API reachable on port 36865. DIRCON connected to the matching trainer at 10 Hz and mDNS advertisements established. No BLE/Play hardware validation yet; old kernel-specific patch was not copied into the NUC kernel. Details retained in `.local/deployments/i3nuc-20261119/INSTALLATION.txt`.

## 2026-11-19: NUC virtual host ownership and adapter assignments

Vulcan logs confirmed repeated virtual Play connection/discovery failures. NUC
and historical zbook2 service logs also contained false additional-host errors.
The proxy now acquires ownership only from a peer writing to its GATT service;
BlueZ generic link events only release an existing owner on disconnect.
Unrelated trainer/meter links cannot claim a virtual Play or be disconnected as
extra hosts. A second actual GATT writer is still rejected. New regression
exercises actual characteristic writes, shared-adapter events and owner reconnect.

Added persistent radio-address resolution for trainer/meter helpers and BLE
discovery; missing, duplicate or unpowered addresses fail instead of choosing a
different adapter. Full suite: **394 passed**. Wheel SHA-256
`146f6e16cb3e70811f1816f408637a440903207af1d09972efa01efa7b8a7a3b`.

Installed on i3nuc after explicit authorization to interrupt the live links.
Backups and wheel: `/home/sl/ftms56-install/deployment/host-fix-20261119/`.
Both main adapter settings now use CSR address `00:1A:7D:DA:71:15` (currently
hci1); virtual right TP-Link `3C:78:95:84:CC:B7` is hci0, virtual left TP-Link
`0C:EF:15:47:87:15` is hci2. Three installed changed modules match local SHA-256.
Restored and persisted the pre-restart GUI settings: 7/sec, delay 75 ms,
single-press window 500 ms, cap 5, Fast release on.

Initial live check: trainer DIRCON 10 Hz and BLE standby approximately 1 Hz.
Right virtual Play established an encrypted session with Vulcan. Left connection
attempt still produced an unknown-handle ACL kernel message, so the application
fix does not establish that the earlier Linux USB ordering problem is resolved.
Physical Play reconnection and a full ride still require verification. No kernel
or Windows driver/service changes applied. Diagnostics under ignored
`.local/diagnostics/vulcan-20261119/` and `.local/deployments/nuc-host-fix-20261119/`.

Follow-up: both physical Plays reconnected on hci1. HCI capture
`reconnect.btsnoop`/`reconnect.txt` confirms left adapter packet ordering:
Windows Exchange MTU Request at capture 4.866212 s precedes LE Enhanced
Connection Complete at 4.867952 s by 1.740 ms; kernel reports unknown handle.
This reproduces the earlier ordering symptom on NUC kernel 6.17. The left
virtual handshake remained unavailable at this checkpoint, while right was
active. A matching NUC kernel workaround remains necessary to test separately.

## 2026-11-19: haptic identification capture

Added opt-in recording of decrypted host application commands at the existing
Play forwarding point (`controller-host-command`, side, monotonic time, UUID,
payload hex). Session/key-exchange material is excluded. Forwarding is unchanged:
connection buzz, short feedback and all other commands still pass through.
This is preparation for local shift feedback; no haptic suppression enabled yet.
QZ's checked-out source uses pattern 0x20 for shift success and 0x60 for gear
failure, but current Zwift connection/shift patterns still need observation.

23 independent-Play tests passed, including unchanged command forwarding and
no handshake capture. Installed wheel SHA-256
`a8e715b0212f47b2aacd5c9cd502ed5b800f8b5d2c6f4043ba46886dcb9d3f94`
on NUC after verifying zero trainer clients and no virtual Play connections.

## 2026-11-19: local shift haptics

Saved user connection/shift capture under
`.local/diagnostics/haptics-20261119/capture.jsonl`. Connection buzz was pattern
0x48 (once per side); 12 successful-shift feedback commands used custom waveform
`12120c0a0a08021000220400646400`; two gear-limit commands used pattern 0x20.
See protocol.md for exact payloads and matching limits.

Added optional Local shift buzz GUI checkbox and `local_shift_haptics` proxy
config. Local circumference queueing triggers the captured short waveform.
Preview/commit tokens prevent duplicate local buzzes; rollback/authoritative
updates do not generate one. Only recent per-side matching short confirmations
are suppressed. Connection, gear-limit, unknown and unmatched feedback pass
through. Failed or stale local feedback requests fail open; a 250 ms deadline
prevents delayed buzz replay. The physical write uses the existing serialized
encryption session and never blocks trainer control.

Validation: full suite 400 passed; after adding the stale-request deadline,
all 104 affected bridge/controller/haptic tests passed. JavaScript syntax and
headless GUI render checked. Installed wheel SHA-256
`68653a22f2af7699714cfe34eb0482a180408889506239ed0c8c62a37f8cc4e2`
on i3nuc while trainer and both virtual Play clients were disconnected. All
four changed installed runtime files match local source. Enabled local haptics
in config; retained existing repeat/classification settings. Both virtual Plays
advertising after startup; physical reconnect and rider feedback test pending.
Recording enabled for the next test. Backups/wheel under
`/home/sl/ftms56-install/deployment/local-haptics-20261119/`; prior trace-only
wheel retained in sibling `haptic-trace-20261119/` for rollback.

## 2026-11-20: stronger local shift buzz

User reported the captured Zwift buzz was barely noticeable while riding with
the fan running. Local output now uses `0,127,127,127,127,0` instead of
`0,100,100,0`. This raises amplitude to the documented maximum and doubles
active sample count, without claiming a measured duration or loudness increase.
Incoming confirmation matching still uses the original exact waveform, so
connection/gear-limit/other feedback remains untouched.

29 haptic/independent-controller tests passed, including protobuf length/field
validation, original confirmation suppression and long connection pass-through.
Saved the prior recording under
`.local/deployments/nuc-strong-haptics-20261120/capture-before.jsonl`: 926
successful local haptic writes and 543 suppressed confirmations. Those counts
include provisional buzzes and are not expected to be equal.

Installed on i3nuc with zero trainer/virtual Play clients, preserving live
settings. Wheel SHA-256:
`703edcf66a83576898c91eeec8ced156a6ae0c5f6259d9596dfe8382c8bb849b`.
Previous wheel retained under deployment/local-haptics-20261119.
Stronger physical sensation remains for the user's on-bike test.

## 2026-12-08: source review and commit preparation

Reviewed the accumulated trainer failover, external power-meter, Play proxy,
shift classification/prediction, haptic feedback and GUI changes. Corrected two
error paths found during review:

- Selecting DIRCON with a discovered BLE standby now persists the standby's
  adapter identifier as well as its address. A configuration reload regression
  test verifies that the selected radio survives restart.
- Diagnostic recording write/flush errors now disable recording and retain the
  error without interrupting bridge shutdown. Three injected-failure cases
  reproduced the previous exceptions and pass after the fix.

Validation: 405 tests passed; GUI JavaScript syntax and `git diff --check`
passed. A wheel built from a clean source copy includes all 27 runtime Python
files/assets and imports the bridge/runs CLI help without optional dependencies.
Both retained btusb patch files parse successfully. No live service restart,
hardware retest, kernel build or deployment was performed during this review.
Raw traces, local configurations and build outputs remain outside Git in the
existing ignored locations; protocol findings and reproducible patches are
retained in the repository.

## 2026-12-08: i3nuc remote coach connection setup

Installed the current wheel and `websockets==15.0.1` into the existing user-service
venv, retaining BLE/crypto dependencies. Backed up the previous package, metadata,
service and configuration under `~/.local/share/ftms56/deployments/20261208-remote/`
on i3nuc. No trainer or virtual Play clients were connected during the restart.
Existing trainer/Play configuration hashes and Play behavior settings were unchanged.

Trainer readiness recovered. Restored the running Play proxy; both virtual sides
advertise, but physical controllers were still waiting for advertisements at the
end of verification. No new Zwift pairing/ride test was performed.

Verified the client setup page/API over LAN. A temporary client on the NUC used
the installed code to complete approval and signed peer heartbeats through live
Cloudflare to the whiskey coach. Both ends confirmed OK across multiple heartbeat
intervals. Removed the temporary client identity, disabled/reset the automated
coach test entry and left the real bridge's saved coach list empty for user setup.
No provisioning/admin credentials were installed on the client.

## 2026-12-08: encrypted FTMS/vshifters remote telemetry

Added 1 Hz trainer measurements and logical vshifters state, authenticated NaCl
session encryption, bounded SQLite client queue, durable ACK/replay, separate
fresh live snapshots and streaming CSV export. 461 Python tests passed; local
Wrangler integration verified two coaches, encrypted samples, offline replay,
ACK cleanup and clearing stale live readings. TypeScript build and GUI JavaScript
syntax checks passed. See `docs/remote-trainer-data.md` for limits and protocol.

Deployed Worker version `bb9cc5e4-5f2c-4cfd-a30d-19edc9901886`, coach receiver and
NUC client. The existing relay object initially retained handshake-only code due
to Cloudflare's deferred Durable Object updates. Reapplying the same version with
immediate object code updates resolved this; retained samples replayed afterward.

Verified real idle trainer power/cadence/speed at the coach, signed heartbeat OK,
encrypted data status and advancing recording checkpoints. HTTP CSV export
returned consecutive sequences and expected fields. Trainer and Play settings
were retained; trainer ready, both physical Plays reconnected and virtual Plays
advertising. Non-zero riding/real Zwift gear transitions remain a user test.

The NUC clock was discovered about 75 minutes behind accurate UTC; Chrony has no
reachable/selectable sources. Clock correction approval is pending. Live freshness
uses monotonic time, but exported source timestamps are currently inaccurate.

## 2026-12-08: client and coach MCP companions

Added optional official MCP SDK 2.x services with Streamable HTTP at `/_mcp`
and stdio. Read-only tools expose live devices/readings, connection state and
coach roster/recordings with bounded pages, 64-bit sequence strings and summary
statistics. SQLite is opened read-only; no device control or key-management tools
are exposed. See `docs/mcp.md` for setup, tool contracts and access boundaries.

Validation: 480 tests passed in the base environment (optional SDK protocol module
skipped); 23 focused MCP tests passed in the SDK 2.3.0 environment, including real
HTTP/stdio initialization, structured tool results, resources, Host/Origin
rejection, paging/client isolation, read-only SQL and 64-bit precision. A separate
MCP 1.28.1 client successfully initialized and called the deployed coach service.

Installed independent optional-extra venvs and enabled user systemd services:

- i3nuc: `ftms56-client-mcp.service`, loopback port 36869.
- whiskey: `ftms56-coach-mcp.service`, loopback port 36870.

Both hosts have user lingering enabled. Genuine MCP requests verified all four
client and seven coach tools, including the coach's existing recording samples
and summary. The NUC endpoint was tested through an SSH tunnel. Both main app
PIDs were unchanged (trainer 181824; coach 318161). No trainer/Play connections
were interrupted. Remote access remains via SSH; no public MCP route was added.
The companion code is portable but Windows service installation remains untested.
Wheel SHA-256: `d462bf8b01a84f921fa01f0f713945ad595ac10876c1988f255a3c16582a1fff`.
Local deployment evidence: `.local/deployments/i3nuc-20261208-mcp/` (not committed).

## 2026-12-08: i3nuc clock synchronization repaired

User authorized repairing time synchronization. Chrony 4.7 was enabled but had
never selected a source, with the clock 4488 seconds slow. TLS/NTS key exchange
probes worked, but Chrony received no NTP responses using NTS, including an
AEAD-15 compatibility test. Plain NTP probes worked. Exact NTS failure location
(host versus network) remains undetermined.

Enabled the documented ordinary NTP definitions in
`/etc/chrony/sources.d/ubuntu-ntp-pools.sources`, added Cloudflare as an independent
ordinary NTP source in `ftms56-time.sources`, and removed the temporary AEAD
override. Original configuration is backed up under
`/var/backups/ftms56-time-20261208/` on i3nuc. Chrony remains enabled at boot.

Chrony stepped forward 4488.089793 seconds, then synchronized normally with
multiple responding sources; final selected-source uncertainty was about 1.5 ms.
`timedatectl` reports synchronized and RTC UTC; hardware clock was explicitly
updated. Compared with whiskey UTC, measured difference was within SSH timing
uncertainty (29 ms difference with 30 ms half round-trip).

Retained `America/Vancouver`: installed tzdata 2026b already implements permanent
UTC-7, verified for January, July and December 2027. Its displayed abbreviation
is still MST, not PCT; the numeric offset and transition behavior are correct.
No Phoenix substitution or custom timezone database was needed.

Trainer and MCP PIDs unchanged; trainer ready and encrypted coach data connected.
Earlier recorded source timestamps retain the original clock error; subsequent
samples use corrected UTC. Detailed local evidence is in
`.local/deployments/i3nuc-20261208-time/` (not committed).

## HRM and dashboard sensor feed — 2026-12-09

Added isolated BLE Heart Rate Service input with original RR preservation,
FTMS bpm insertion and HRS notifications on the existing DIRCON endpoint.
Tests cover uint8/uint16 HR, contact/energy flags, multiple RR per packet,
truncated records, FTMS optional-field ordering/removal, freshness, two independent
DIRCON subscribers, no RR replay, HRM reconnect isolation, configuration persistence,
MCP cursor/epoch/retention handling and actual-meter versus trainer fallback data.

Initial complete suite: 495 passed, 1 optional-MCP skip; separate MCP 2 environment:
26 passed. The synthetic original-RR → local HTTP → MCP/stdIO test (30 events)
measured 1.96 ms median, 3.20 ms maximum delivery, with no duplicates or snapshot
cache delay. This does not measure BLE/strap latency or polling wait time.
An additional mDNS add/remove check passed after the full suite.

Installed on i3nuc in both the bridge and separate MCP environments. Trainer-ready
state and preserved configuration verified; Play proxy restored and both physical
controllers reconnected. Remote MCP handshake and `sensor_events` verified through
SSH from Whiskey. Test/install evidence and prior-package backups are under
`.local/deployments/i3nuc-20261209-hrm` locally and
`~/.local/share/ftms56/deployments/20261209-hrm` on i3nuc.

JavaScript syntax checked and served GUI verified by HTTP. Browser automation was
unavailable (desktop browser attachment requires an app update); visual layout
review remains manual. Live strap/actual Zwift validation is separate from the
synthetic checks above.

Live H10 check later in the same session: discovered **Polar H10 9F65612A** on
central adapter `00:1A:7D:DA:71:15` at -64 dBm and connected without requesting
pairing. Source reported bpm and raw RR (contact flag unsupported). Saved selection
survived in the GUI/configuration. A real TCP DIRCON client from Whiskey discovered
HRS and its notify characteristic, read FTMS HR support and received 5 original
HRS packets plus 56 FTMS packets carrying HR during a five-second check. It then
disconnected, leaving Zwift free to pair.

Live HTTP MCP over the SSH tunnel, polled every 50 ms for 45 seconds, delivered
42 consecutive H10 packets in one connection session with no history gaps or
client errors. Receipt-to-consumer **upper estimates** were 33.50 ms median and
56.48 ms maximum. These exclude strap/BLE/helper delays before bridge receipt;
they are not ECG-to-screen timing. Evidence: `dircon-result.json` and
`live-sensor-feed.jsonl` in the local deployment directory. Actual Zwift Heart Rate
slot recognition remains the user's next pairing test.

## Separate sensor DIRCON identities — 2026-12-09

Added independently advertised read-only Cycling Power and HRS endpoints, sharing
existing physical connections. Four TCP/protocol tests cover concurrent trainer
plus power/HR observers, exact raw measurement fan-out, subscription isolation,
trainer-loss independence, rejection of controls, metadata reads, unique mDNS
identities, disabling endpoints and bind-failure isolation. The full suite passed
500 tests (one optional-MCP module skipped); GUI JavaScript syntax also passed.
Source-only power on the new endpoint never uses trainer fallback. The combined
trainer remains unchanged. Deployment/test artifacts are retained under
`.local/deployments/i3nuc-20261209-sensor-dircon`.

Deployment completed after the initial Zwift attempt was found to still be running
the earlier build. Both bridge and MCP packages updated on i3nuc, with previous
packages/configuration backed up. Live mDNS discovery from Whiskey resolved all
three names at `192.168.40.207`: `vKICKR5_54BD:36866`, `vPower2Max:36871` and
`vPolarH10:36872`, with distinct serials/MACs and the intended service UUID lists.
Real TCP checks verified discovery, model-name reads, subscription acceptance and
per-endpoint client counts on both new ports. Physical sensors were disconnected
at that moment, so this check verified endpoints but not live sensor notifications.
Evidence: `mdns-live.json`, `live-result.json` and `install.txt` in the deployment
directory. Zwift's separate-device discovery remains the next user test.

The user subsequently confirmed Zwift paired both separate sensor identities
(vPower2Max and vPolarH10) with its BLE/ANT+ dongles unplugged; the supplied pairing
screenshot showed 60 bpm from vPolarH10. Nonzero power was not established by that
screenshot.

## Native Play DIRCON transport — 2026-12-09

Added optional `virtual_transport=dircon`, with independent native Play endpoints
on 36873/36874. The physical BLE connections and native encrypted Play protocol
remain in use. Four actual-TCP tests cover independent handshakes, encrypted
buttons/haptic forwarding, disconnect/reconnect and key isolation, fragmented and
coalesced packets, malformed-peer isolation, subscriptions, discovery permissions,
unique advertisements and configuration. Full suite: **504 passed, one optional
MCP module skipped**. GUI JavaScript syntax passed; browser visual review remains
manual.

Installed on i3nuc after confirming no active virtual trainer, sensor or Play
clients. Updated both bridge/MCP environments, retaining prior packages and Play
configuration under `~/.local/share/ftms56/deployments/20261209-play-dircon`.
Wheel SHA256: `42984d34019673c195f42a40ae97c14a019117f38ad1c84e54ca0bfdfb181a13`.
Live discovery from Whiskey resolved **vPlay Left:36873** and **vPlay Right:36874**
on 192.168.40.207, each advertising the native Zwift service and distinct identity.
Concurrent real TCP probes completed each native encrypted handshake and decrypted
the released-button message, then disconnected. No session keys were recorded.
Evidence is retained in `.local/deployments/i3nuc-20261209-play-dircon` as
`tests.txt`, `install.txt`, `mdns-live.json` and `live-result.json`.

This verifies our deployed transport and protocol implementation; actual Zwift
recognition, handshake and in-game behavior await the user's test. Native Play
manufacturer-data identification over DIRCON remains an unverified boundary.

User's first native Play test: other DIRCON sensors remained visible, but neither
vPlay appeared in the Controls picker. Retrieved Vulcan's Zwift log for the
12:31–12:33 session. Zwift explicitly logged `CreateWFTNPDevice` for both vPlays,
recognized the advertised 128-bit Zwift service, registered characteristics
02/03/04/06, and listed both as `Non-Selected ... [BLE (LAN)]`. Live proxy counters
showed zero TCP connections/requests for both endpoints, with both physical Plays
connected. This establishes mDNS ingestion and internal device registration, but
not Controls-role recognition or a native handshake. It does not establish that
Play traffic itself cannot traverse DIRCON. The missing native BLE manufacturer
identity is a candidate explanation, not confirmed causation. Log retained at
`.local/deployments/i3nuc-20261209-play-dircon/discovery-test/zwift-log.txt`.

Name-only follow-up: changed just the two DIRCON service instance names to
`Zwift Play-L 0056` and `Zwift Play-R 0057`, as requested. Four focused TCP tests
passed. Patched `play_dircon.py` in both installed environments on i3nuc, backing
up the original files under `20261209-play-name-test`, and restarted only the
Play proxy with no virtual Play clients connected. Source SHA256 matches local:
`d62db69c03e84117d5a36a3539e40856fd7b0736b76f7c6e0c506a2c758a6913`.
Live mDNS comparison confirmed identical addresses, ports and all TXT records
(including original service UUIDs, MACs and serials); only instance names changed.

Compared the failed native DIRCON session with a retained working BLE session
(`zwift-ble-old5.txt`, 15:14–15:15). BLE logs add component type 21 for right and
20 for left before connecting, then report firmware 1.3.1 and select Right Input /
Left Input after connection. The native DIRCON log lacks those component entries.
The working BLE session also lists controllers as Non-Selected before assignment,
confirming that this label alone is not an error. No identification rule has yet
been established from these logs. Name experiment result awaits user test; TCP
request metadata will distinguish discovery reads from writes if Zwift connects.

Name experiment failed in the user's next session: neither Play appeared in
Controls. Zwift logged both new names and their service, but proxy TCP connection
and request counters remained zero, with both physical Plays connected.

The same session also exposed separate sensor No Signal/reconnect loops. Retained
`zwift-name-test.txt` and `status-no-signal.json` under the discovery-test evidence
directory. Zwift explicitly configured inactivityTimeout=10s and disconnected
both sensor endpoints with error 35 after ten seconds. Bridge packet trace for
13:49:30–13:53:00 i3nuc local time (Zwift log clock is an hour behind) shows 15
successful discovery and subscription cycles per sensor, successful metadata
reads, and zero incoming HRM or power-meter measurements. All 210 traced sensor
replies recorded combined power source `trainer`. Thus GUI combined power could
be live through fallback while the separate vPower2Max had no samples. H10's last
recorded measurement in the inspected recent trace was at 13:45:49.809. Both
physical sensor helpers repeatedly logged TimeoutError; exact scan versus connect
failure phase is not exposed by current helper errors. Pending a live awake-sensor
test; no invented samples or trainer fallback were added to standalone sensors.

FC82 probe result: user saw and selected **KICKR BIKE PRO 0056**. Vulcan's
Zwift log assigned role **Steering** and added component type 17 before connection,
then the ZwiftProtocol component after connection. Probe journal confirms real
TCP connections from Vulcan (192.168.40.60), service/characteristic discovery,
ASYNC and SYNC TX subscriptions, metadata reads, and a write to RX containing
exactly eight bytes: `52 69 64 65 4f 6e 02 04` (`RideOn`, 02, 04). No public key
was present. Zwift retried this write about every six seconds. The discovery-only
probe intentionally returned UNSUPPORTED, so a completed protocol session or
functional controls are not claimed. This establishes selection with the combined
KICKR BIKE PRO name/FC82 advertisement, not which of those fields alone is sufficient.
Port 36875 worked for discovery and connection; 36867 was not required for this
experiment. Saved logs: `discovery-test/zwift-fc82.txt` and
`discovery-test/fc82-probe-journal.txt` under the Play DIRCON deployment evidence.

## FC82 gateway and sensor follow-up — 2026-12-09

Implemented an optional FC82 gateway over the existing native Play TCP proxies.
The gateway completes RideOn 02 04 → 02 00, serves input-only device information,
configuration and battery replies, combines processed native Play states into
Ride keypad messages, and clears/reconnects each source independently. Tests cover
exact known keypad frames, pre-handshake rejection, configuration replies,
handshake-before-subscription queueing, actual simultaneous native TCP sessions,
combined inputs, one-side disconnect release, ownership and teardown. Full suite:
506 passed, one optional MCP module skipped.

Installed wheel SHA256
`e98ed5a1ecb931cabca7783be71e6ec76031f4191c7073bde7cfccd907492feb`
in both i3nuc environments with backups at
`~/.local/share/ftms56/deployments/20261209-ride-gateway`.
Stopped the discovery-only probe and enabled the optional `ftms56-ride.service`.
The deployed gateway completed a real network simulator handshake, answered GET
objects 0, 16, 1024, 771, connected to both native Play sessions, and supplied three
idle keypad frames over 14 seconds. Both real physical Plays remained connected;
closing the simulator released both native virtual sessions. This is not yet
confirmation of in-game Zwift button operation. Host-originated Ride haptics are
not translated; existing local shift feedback remains in the native worker.

H10 reconnected after the installation and supplied fresh bpm and RR data.
A live TCP reader of vPolarH10 received six original HRS notifications containing
seven RR intervals (65–66 bpm). It remained connected in the subsequent health
check. Power2Max was not advertising while the user was away from the bike.
Improved helper errors now explicitly identify address, adapter and failure phase;
the latest Power2Max failure was `scanning for advertisement: TimeoutError`, not
a failed GATT write or DIRCON subscription. Its awake/nonzero-power test remains
pending. Evidence: `tests.txt`, `install.txt`, `mdns.json`, `live-gateway.json` and
`live-hrm.json` under `.local/deployments/i3nuc-20261209-ride-gateway`.

Awake-sensor follow-up: after the user returned to the bike, Power2Max connected
and primary power returned from trainer fallback to `meter`. Concurrent real TCP
subscribers on vPower2Max and vPolarH10 received 36 packets each in approximately
35 seconds, with no receive timeouts. Raw power ranged from -1 to 446 W (26 nonzero
positive samples); HR ranged 67–73 bpm. Both streams were genuine physical source
measurements. This verifies nonzero sensor-to-DIRCON fan-out; Zwift consumption
and sustained-ride reliability still require the user's next test. Evidence:
`live-sensors-awake.json` in the gateway deployment directory.

First real Zwift session with the gateway: Zwift completed the FC82 handshake,
reported `Comms established`, decoded the synthetic device information as Zwift
Ride, and added component type 23. It then unpaired the endpoint during this
classification sequence (local disconnect reason=game); sustained controls are
not yet verified. User also observed KICKR BIKE PRO 0056 in Power Source despite
this endpoint exposing no Cycling Power/FTMS service and emitting no power data.
The name/FC82 presentation causes initial trainer classification before identity
reads. Saved log: gateway deployment `zwift-test.txt`.

After reselecting Controls, user reported everything connected, with HR selected
through KICKR5_54BD. Live check confirmed Zwift's FC82 session remained connected
for about 53 seconds with completed handshake, all four configuration requests
answered, both native Play inputs active and 11 keypad frames sent. Power2Max was
selected without fallback (281 W in the snapshot), its standalone DIRCON endpoint
had one client, and H10 was supplying fresh HR/RR (67 bpm). Separate vPolarH10 had
no client, consistent with HR being consumed through the combined trainer.
Actual shift/steer/button behavior still awaits user confirmation.


### 2026-12-09 — Play brake sign correction

The live tutorial brake hold was captured in the local deployment evidence
`i3nuc-20261209-ride-gateway/brake-samples.jsonl`. Raw field 8 reached wire
200 on the left and 199 on the right, but the old absolute-magnitude mapper
converted it into shifting and cleared the analog field. Field 9 remained zero.
The mapper now consumes only the steering direction for shifting and passes
braking through. Older left-steering test fixtures that used positive paddle
values were corrected to the captured negative steering direction.

Validation: 509 tests passed, one optional module skipped. After simplifying the
mapper conditional without changing behavior, the 47 protocol, independent Play
session and Ride gateway tests passed again. Regression cases cover left/right
brake preservation, shift release, simultaneous small-button/brake input, and
exact Ride analog frame encoding. Actual tutorial acceptance still requires the
user's retry; unit tests do not establish Zwift's interpretation.

### 2026-12-09 — Combined KICKR BIKE PRO endpoint

513 tests passed, one optional MCP module skipped. New actual-TCP tests cover the
merged service catalog, exact power/HR notification forwarding, FTMS ERG writes
and indications, Zwift ratio SET routing and host disconnect after backend loss.
Settings tests cover persistence, active-session rejection and stale status.
The identity test verifies our intended capability encoding, not acceptance by
Zwift.

Deployed wheel SHA256:
`2694237564df48677a6885085ba692186a04baf21ef2269c2045124feb7f12fa`.
Both i3nuc virtual environments passed pip check. A live TCP probe on 36875
verified all six services, RideOn handshake and real Cycling Power, Indoor Bike
Data and H10 notifications. Management HTML contains the new selector and its
POST API persists combined mode. JavaScript syntax checked. Browser integration
could not attach, so visual rendering remains unchecked. Actual combined-role
Zwift pairing, shifting and resistance behavior await the user's trial.

Combined identity follow-up: actual Zwift pairing delivered power, cadence and
HR, but rejected the flat DevInfo payload, leaving controls uninitialized despite
both native Play links and emitted input frames. Corrected the FC82 nested
DeviceInformation wrapper; six combined/controller gateway tests passed. This
is a targeted reply-format correction pending live acceptance.

Follow-up live validation: controller identity decoding and button operation
recovered; user confirmed buttons. Added modern 0x3f SET translation with 0x40
correlated replies, verified in actual Zwift logs. Corrected grade/wind to
preserve their existing zigzag values; captured +1.55% and negative-grade tests
cover the wire conversion. Final suite: 516 passed, one optional module skipped.
Combined dual capability identity (trainer 209, input 1) now decodes successfully.
Live ratio reached 5.4899/gear 24 with trainer-acknowledged circumference 2956.1 mm;
grade matched 1.58%. User confirmation of the warning disappearing remains open.
EBrake is rejected as unsupported; graceful gateway stop with active TCP sessions
also remains a follow-up issue.

Combined endpoint confirmed by user: changing its internal identity to the short
bridge name `vKICKR BIKE`, without Zwift Ride manufacturer/product/UID fields,
resolved the reported warning in the user's test ("works"). The advertised
pairing name remains KICKR BIKE PRO 0056. Retained the accepted protocol 2.3,
trainer/input capabilities (20/1), modern SET translation and neutral-brake
handling. Final identity regression checks: ten focused tests passed. This does
not isolate name versus product-field effects or constitute a long ride test.
