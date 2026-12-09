# Remote trainer data milestone

8 December 2026. Extends the [coach application](coach-app.md) and
[remote coaching plan](../ftms56-remote-bridge-implementation-plan.md).

## What is sent

The ftms56 bridge captures one snapshot per second for enabled coach destinations:

| Logical device | Fields | Source |
|---|---|---|
| `ftms` | power (W), cadence (rpm), speed (m/s) | Existing trainer telemetry decoder, from trainer FTMS / Cycling Power notifications. No external power-meter substitution. |
| `vshifters` | gear index, display label, ratio, gear-range label | Ratio last confirmed by Zwift; gear/range labels inferred using the existing community/captured tables. |

`vshifters` is a logical device in the remote data model, not an additional BLE
advertisement or a new trainer connection. The bridge's existing radio and
Direct Connect data paths are reused. Neither the coach nor relay can send
trainer or shift commands through this protocol.

Trainer measurements older than three seconds are sent as null, not zero.
Shifter values are null without an active virtual-shifting trainer session and
an observed ratio. The coach labels these absent values with a dash. Heartbeat
OK means the connection is alive; it does not mean the rider is pedalling or a
trainer reading is available. An idle trainer may correctly report zero watts.
No HRM, separate power meter, Moxy or VO2Master data is included in this milestone.

## Encryption and authentication

The existing Ed25519 identities still authenticate the signed connection and
heartbeat messages. Each approved connection now exchanges fresh Curve25519
public keys inside identity-signed welcome/data-key messages, bound to the relay
connection ID. Private session keys are generated locally and never persisted.
The established [PyNaCl Box](https://pynacl.readthedocs.io/en/latest/public/)
implementation supplies authenticated encryption and random nonces; the app does
not implement a cipher or key-derivation algorithm itself.

Encrypted plaintext includes protocol version, connection ID, sender role and a
strictly increasing per-direction counter. These are checked on receipt to reject
replay, wrong-session data and reflection. The ciphertext envelope is also signed
by the sender's pinned identity. Fresh session keys/counters are created after
reconnect; durable recording sequence numbers are separate and survive outages.

Cloudflare sees routing codes, public keys, heartbeats, ciphertext sizes/timing
and connection IPs, but not trainer measurements or encrypted recording ACKs.
Local SQLite recordings and queues are not encrypted at rest; filesystem access
must be protected. Initial directory trust is unchanged. This is not a claim of
independent security audit or GDPR compliance.

The optional `remote` and `coach` extras now include PyNaCl as well as cryptography
and websockets. Old handshake-only clients can continue heartbeats with an updated
coach; they must be updated to send data. Updated clients retain their queue if
the coach does not advertise the data protocol. No plaintext telemetry fallback.

## Durable queue, sessions and replay

Sampling does no network or SQLite work on the trainer event loop. It places a
snapshot on a bounded in-memory queue; a background writer commits samples to a
SQLite spool beside the saved coach configuration, using `synchronous=FULL`.
Each enabled destination has its own recording stream and positive signed-64-bit
sequence, encoded as a decimal string on the wire. A destination receives only
samples captured while that destination was enabled. Disabling it preserves its
already queued samples for later delivery.

The client declares a stream. The coach returns its highest contiguous committed
sequence; the client then sends subsequent batches. The coach uses the existing
transactional receive journal to deduplicate retries and only ACK after commit.
The client deletes samples after durably recording that coach's ACK. Losing an
ACK or either process restarting causes replay, not duplicate archive rows.
A coach checkpoint below the client's already acknowledged/deleted data is an
error requiring recovery, not permission to silently skip missing history.

One bridge process run creates a new recording session per selected destination.
These are **capture sessions, not automatically detected Zwift workouts**. Trainer
samples are recorded while a destination is enabled, including idle samples.
Explicit workout start/finish controls and FIT export remain later work. Existing
sessions continue replaying after a bridge restart before newer sessions drain.

Each encrypted sync message carries the latest live snapshot separately from its
archive batch. Catch-up traffic therefore cannot masquerade as current values.
The client stops presenting a snapshot as live after three seconds without a new
capture; the coach clears the live display after five seconds without a live
update. Archive ACKs do not maintain the heartbeat OK status.

The initial spool limit is 100,000 retained sample rows across all destinations
(about 28 hours at 1 Hz for one offline coach; proportionally less for multiple
offline destinations). The memory handoff holds 120 captures. Queue saturation or
storage failure omits new captures and reports the error/count in the client GUI;
it never silently evicts unacknowledged history. Samples not yet committed can be
lost on abrupt power/process failure. Capture omission counters are process-local.
This bounded first implementation is not a guarantee of unlimited offline retention.

## Coach display and exports

The coach GUI shows a live FTMS row and vshifters row per connected client. Saved
sessions appear in the recording table with sample counts, receive checkpoints
and a **CSV** download. CSV contains sequence, source UTC timestamp, trainer
power/cadence/speed and virtual gear/label/ratio/range. Exports stream from SQLite
rather than assembling an entire recording in memory; formula-like text is escaped.
Downloading an in-progress session gives the rows present in that read snapshot.

Data remains segregated by authenticated client code and stream/workout UUID in
`coach.sqlite3`; no workout storage is added to Cloudflare. A wrong source clock
produces wrong source timestamps even though live heartbeat timing remains correct.
System clock synchronization should be checked before using recordings as evidence.

## Validation

- 461 Python tests passed, including encryption tampering/replay/reflection,
  stale trainer fields, bounded spool behavior, destination isolation, lost ACK
  recovery, persistent replay and CSV preservation/escaping.
- Local Wrangler integration passed with two coaches, signed approval, encrypted
  samples, durable ACK cleanup, coach outage/replay and stale live clearing.
- TypeScript checking, Worker packaging and GUI JavaScript syntax checks passed.
- One earlier test run hit an existing ephemeral-port allocation collision in the
  bridge test harness; the full rerun passed without a product-code change.
- Hardware deployment and live verification results are recorded in validation.md.

## Planned extension: game context and derived metrics

The goal is to let the coach see the conditions presented to the rider alongside
measured effort. This section records the next data-model requirements; the
current deployed schema above still contains only `ftms` and `vshifters`.

Use three independently identified groups:

| Group | Examples | Treatment |
|---|---|---|
| Device measurements | Trainer and power-meter power, HRM/beat intervals; future Moxy and VO2Master measurements | Retain each device's identity, units and timestamps. Select a primary display/export source explicitly while retaining the other sources. |
| Game context | Virtual road grade/speed, world/course, route, event/subgroup, event name/type, event state, position/gap and distance | Read through the Sauce MCP service. Keep virtual values distinct from physical/trainer values. |
| Derived metrics | DFA exponents, HRV statistics, W′ balance and other available calculations | Retain the producing application, metric definition, input source, calculation window and quality information when supplied. Missing method details remain unknown. |

Zwift-reported power/cadence/heart rate may be useful for comparison or an explicit
fallback, but must not overwrite direct device measurements or be represented as
independent measurements. The selected power source in Zwift is not necessarily
the bridge's primary source. A future primary-source change should be recorded so
an exported power trace can be interpreted correctly.

Keep **virtual road grade**, **grade commanded by Zwift to the trainer** and
**grade actually sent by the bridge** separate. Trainer Difficulty, downhill
handling and bridge settings can make them different. Similarly, virtual speed
and trainer speed have different meanings. Correlating these observations lets a
coach examine response to hills, descents and flats without equating the on-screen
slope with the trainer's resistance.

Event name is useful descriptive context. Classify race, group ride or RoboPacer
ride using explicit source metadata when available; a name-based guess must be
labelled as inferred. Absence of an event ID alone does not identify a free ride
or RoboPacer session. Preserve IDs as well as human-readable world/route/event
names, including changes during a capture session.

### Confirmed source code and remaining discovery

The adjacent `zwift_s4z_mcp` service currently exposes `sauce_status` and
`rider_snapshot`. Its normalized snapshot provides virtual grade/speed,
course/route/subgroup IDs, event name and explicitly Zwift-reported
power/cadence/heart rate. World names, event classification, further game metrics
and derived metrics need endpoint/field discovery and wrapper additions before
FTMS56 can consume them.

The existing trainer dashboard's `trainer_dashboard/ble/zwift.py` maps Sauce
state grade/speed/altitude/distance/course/route, event position/participants,
gap, lap information, athlete W′ and `stats.power.wBal`, and retrieves event
subgroups. Its `fitfile/fit_activity.py` maps world IDs and uses world/event names
for recordings. These are useful implementation references, not proof that every
field remains available in the currently installed Sauce release.

In the checked dashboard code, `hrv/features.py` computes **DFA alpha1 locally**
from corrected/smoothed beat intervals using `hrv/dfa.py` (scales 4–16). The Sauce
mapping does not contain DFA alpha2, and the checked Sauce tree did not reveal a
DFA implementation. An alpha2 source is therefore unconfirmed. Keep alpha1 and
alpha2 as separate metric names; do not relabel either or infer beat-interval
metrics from an ordinary heart-rate-in-bpm stream. Retain interval quality,
artifact corrections and window boundaries with a derived value when available.

### Collection, transport and exports

- Poll the local Sauce MCP service outside the trainer loop, initially at 1 Hz.
  Preserve source observation time, wrapper receive time and bridge receive time;
  do not equate API polling time with the instant a game state occurred.
- Archive only live, distinct Sauce observations, identified by rider ID and
  `updated_ms`. Keep game freshness independent of device freshness. Device data
  must continue through a Sauce outage, and stale game context must not be
  displayed as current. Associate context with a capture/workout without copying
  an old observation into each new second as though it were newly measured.
- Retain rider identity, source identity and schema version with observations.
  Carry new fields inside the existing encrypted payload and durable sequence/ACK
  mechanism. Update the bounded schema, batching limits, receiver validation,
  CSV export and coach MCP together; the relay remains opaque to measurements.
  Gate new schema versions on receiver support so an older coach cannot silently
  discard extra fields or indefinitely block the replay queue.
- Present measured effort and virtual conditions together in the coach GUI and
  MCP, with independently visible source age. Derived metrics need their own
  observation windows and freshness; they are not instantaneous sensor samples.
- Preserve full data in the journal and CSV. For planned FIT export, validate
  mappings against the FIT SDK: use suitable standard fields where semantics
  match, and explicit developer fields/metadata for extra context and metrics.
  Record the chosen power source and distinguish virtual from physical speed or
  grade. Third-party FIT consumers may ignore developer fields, so successful FIT
  serialization alone will not establish that coaching software displays them.
