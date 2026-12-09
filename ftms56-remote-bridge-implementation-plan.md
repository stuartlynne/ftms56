# ftms56 remote coaching: follow-up design and implementation plan

8 December 2026 · Proposed implementation · No deployment performed

This follows [ftms56 remote bridge for live coaching](ftms56-remote-bridge-design.md)
and incorporates the subsequent discussion. Read that document for the original
Worker/Durable Object routing, directory, migration and capacity model. Where
the documents differ, the decisions below take precedence. The earlier
[remote coaching notes](docs/remote-coaching-plan.md) remain background research;
their Cloudflare Tunnel and ten-digit enrollment proposal is superseded.

Implementation status: the [initial coach app](docs/coach-app.md) now manages
coach registration and client codes, with a tested local receive journal. Its
counter contract uses positive signed 64-bit event numbers encoded as decimal
strings, with contiguous durable acknowledgements per authenticated client and
stream UUID. Network replay, client spooling and FIT/CSV export remain later work.

The next administration milestone is described in [Coach administration and controlled
enrollment](docs/coach-administration-plan.md): `ftms_manage` assigns and controls
coach codes; distributed coach apps enter an assigned code and request approval.
The current shared registration credential remains development-only.

## 1. First deliverable

Extend the existing athlete application, create an independently runnable
`ftms56-coach` application, and deploy a Cloudflare WebSocket relay. Demonstrate
that one athlete can continue using the local trainer bridge while two or more
coach instances independently receive and archive the same workout as FIT and
CSV. A coach can also archive several athletes concurrently.

Both applications use a web GUI for management. The coach needs no BLE adapter
or third-party coaching software for this demonstration. Its archive is useful
even with the GUI closed. Later, the same receiver can feed coaching software
through JSON/API or reconstructed BLE/ANT+ profiles.

Changes from the original design:

| Area | Decision for this implementation |
|---|---|
| Archive ownership | The coach app writes FIT/CSV itself, independently of coaching software. |
| Athlete destinations | Save a list of coach/client relationships and select any subset concurrently, from the first version. |
| Human-readable codes | Use two eight-digit decimal strings, preserving leading zeroes. This replaces the original alphabet of 32 symbols. |
| Client identity | The client code is a stable identifier within one coach's roster, not the permanent authentication secret. |
| Initial trust | Trust the HTTPS/WSS directory and relay during enrollment; remember the resulting peer identities. |
| Payload privacy | Encrypt measurements between athlete and coach applications in addition to WSS. |
| Outages | Retain a bounded athlete-side spool and acknowledge durable coach receipt. No cloud measurement archive. |
| First live integration | Deferred. Initial acceptance is correct FIT/CSV archives and an unaffected local ride. |
| First platform | Linux on the existing test machines; portable archive/protocol code, with Windows/macOS integration evaluated separately. |

## 2. Components and data flow

```mermaid
flowchart LR
    S[Trainer and sensors] --> A[ftms56 acquisition]
    A --> L[Existing local output to Zwift or other app]
    A --> J[Workout journal and remote exporter]
    J -->|Independent encrypted WSS stream| RA[Coach A relay object]
    J -->|Independent encrypted WSS stream| RB[Coach B relay object]
    RA --> CA[ftms56-coach A]
    RB --> CB[ftms56-coach B]
    CA --> FA[FIT and CSV archives A]
    CB --> FB[FIT and CSV archives B]
    CA -. later .-> O[Live JSON or BLE output]
```

Each application opens outbound WSS connections on port 443. An athlete uses
one connection per selected coach relationship initially; a coach receives its
athletes through one multiplexed connection. Different coach codes select
different Durable Objects. One authenticated coach app is active per coach code.
For local testing, each coach instance gets its own code, state directory, archive
directory and GUI port. Running several instances requires no radio emulation.

The local training application remains the owner of trainer control. Remote
messages may acknowledge archives and manage sharing, but cannot set trainer
resistance, ERG power, circumference or controller behavior.

## 3. Athlete extension

### Acquisition integration

The current repository has physical trainer notifications in
`Bridge._trainer_packet()` and external power-meter measurements in
`Bridge._meter_measurement()` in [ftms56/bridge.py](ftms56/bridge.py).
`_publish_selected_power()` constructs selected-power output for local clients.
Attach remote collection before that selection/rewrite so trainer watts and
meter watts remain distinguishable. Reuse existing decoders where applicable;
retain original notification bytes for interpretation and debugging.

The current bridge is not a general multi-sensor event bus. Add a small shared
event representation and bounded subscriber interface. Include device identity,
service/characteristic, raw value, normalized fields and units where supported,
measurement time, connection state and provenance. Do not feed imported samples
through `_bootstrap()`, which performs physical-trainer initialization.

Keep socket operations, encryption and disk writes outside the trainer's
notification/control path. Use a separate exporter process with bounded IPC;
its failure or full queue must not block local power delivery. Overflow must
produce a visible archive-gap indication, not an unbounded memory queue.

Start with trainer and existing external-meter inputs, plus a synthetic source
that needs no hardware. HRM is the next sensor extension. Moxy and VO2 Master
remain subsequent adapters, not prerequisites for the archive demonstration.

### Multiple coach relationships

Each saved entry contains a local label, directory URL, coach code, client code,
expected coach identity, relationship-specific client identity/credential,
sharing selection and per-destination progress. Do not reuse one recipient's
encryption keys or ciphertext for another recipient.

The web GUI provides:

- Add, pair, rename and remove a coach relationship.
- A checkbox per destination and Start sharing / Stop sharing controls.
- Per-destination connection, pairing and upload state, last durable receipt,
  queued bytes/time, archive gaps and the latest actionable error.
- Start / pause / resume / finish workout and current workout identity.
- An explicit option for automatic sharing on future workouts; default off.

Do not assume a Zwift connection is exactly one workout. For the prototype,
explicit workout controls define boundaries. Starting sharing with no active
workout offers to start one. Sensor drops and transport reconnects do not finish
it. A recovered unfinished workout is shown for resume or close, not silently
merged with a later ride.

One slow or unavailable coach must not delay another. Selection during a workout
starts sharing at that point by default; it does not disclose earlier samples
automatically. Each destination has explicit authorized sequence ranges. Stop
sharing immediately stops transmissions and automatic replay for that destination;
unsent data is not uploaded later unless the user explicitly resumes that pending
upload. Revocation stops both live transmission and backfill.

### Local spool

Use one local workout journal with independent delivery cursors/ranges per
destination. A practical initial implementation is SQLite in the exporter
process. Keep receipt and retention policies separate: a slow coach cannot keep
the spool growing forever. Provisional limits are 1 GiB and seven days, configurable;
when limits force eviction, record the affected ranges and display a warning.

Spool data is sensitive local storage. Use restrictive file permissions and
document disk encryption for installations retaining real athlete data. Disable
physiological payload logging by default. Test disk-full and journal corruption
without changing local trainer operation.

## 4. Coach application and archives

Create a separate `ftms56-coach` entry point in the same repository, sharing
protocol, schema and decoding modules. It must run without trainer discovery,
Avahi publishing, BlueZ initialization or Play dependencies. Multiple local
instances must have no shared mutable state unless explicitly configured.

Use a long-running receiver with a local SQLite archive journal/index. Validate
and decrypt each message, bind it to the authenticated relationship, then commit
it transactionally. Only after durable commit send an application acknowledgement.
An acknowledgement means the coach can regenerate the archive after a crash;
it does not mean a WebSocket send succeeded or the FIT file is already finalized.

Proposed output layout, using UTC date of workout start:

```text
archive/<coach_code>/<client_code>/<YYYY-MM-DD>/<workout_id>/
    manifest.json
    activity.fit
    measurements.csv
    events.csv
```

Use validated identifiers as path components, never arbitrary remote filenames.
Labels and the name-to-client-code mapping remain local to the coach.

| Output | Contract |
|---|---|
| Manifest | Schema/export versions, workout boundaries and state, source inventory, selected FIT channels, gaps, clock quality and completeness. |
| Measurements CSV | Full-resolution normalized samples in long form: workout, source, event sequence, elapsed time, UTC time, metric, value, unit and quality. Preserve independent sensor rates. |
| Events CSV | Connection/lifecycle changes and original notification values where present, allowing unsupported data and decoding decisions to be inspected. |
| FIT activity | Standard activity messages for supported metrics, with explicitly documented source selection and aggregation. This is an activity file, not a structured workout prescription file. |

Retain trainer power and meter power separately in the journal and CSV. For the
first FIT export, choose one power source explicitly and record that choice;
similarly select cadence, speed and HR sources. Do not silently combine two
power sources or claim that all original samples fit into a standard FIT record.

Propose one-second FIT records: mean of valid power samples in the second,
latest fresh cadence/speed/HR values within documented per-metric freshness
limits, and missing fields for unavailable data. Preserve measured zero values;
missing data is not zero. Define timer events and elapsed/timer durations from
the explicit workout lifecycle. Any later automatic source fallback must be
recorded as a source change.

Select and verify a maintained FIT encoder before implementing export. Validate
with an independent decoder and a real importing application. Unsupported
physiological fields remain in CSV initially; developer fields can follow, but
their presence does not imply a coaching application displays them. Garmin
documents [activity encoding](https://developer.garmin.com/fit/cookbook/) and
[developer fields](https://developer.garmin.com/fit/cookbook/developer-data/).

Write exports to temporary files and atomically replace completed files. Generate
them on workout finish or explicit export, and regenerate after accepted late
backfill. A disconnected or crashed athlete produces an interrupted/incomplete
workout, not a falsely complete one. A received finish marker with unresolved
gaps remains incomplete until repaired or explicitly accepted with those gaps.

The coach GUI shows roster and enrollment, connected clients, current workouts,
sample age, archive progress, disk usage, completeness, and FIT/CSV downloads.
It supports revoke/re-enroll and archive retention/deletion. Initial numeric
readouts are diagnostic; full coaching analytics and charts are outside this
milestone. Archive collection continues without an open browser.

## 5. Identity, enrollment and encryption

Generate coach and client codes uniformly using a cryptographic random source,
formatted as eight decimal digits. Reserve coach codes atomically in the
directory and enforce client-code uniqueness in each coach roster; retry on
collision. The same client code under two coach codes is valid. Codes identify
records and routes; they are not encryption keys or permanent login credentials.

Use WSS with normal certificate verification at both ends. Also use an established
end-to-end authenticated encryption protocol/library between athlete and coach.
The implementation must select a supported protocol and key-storage approach,
with test vectors and reconnect/rekey behavior, before real-data testing. Do not
invent a cipher or assume that bare public-key exchange supplies authentication.

The agreed trust model is:

1. The trusted directory binds the coach code to its registered owner identity;
   coach registration and relay login require strong credentials, not the code.
2. On first enrollment, the athlete trusts that directory/relay binding. The
   coach creates a roster entry and accepts a bounded pending enrollment for it.
   Knowing the code tuple alone must not silently claim an existing client.
3. Each application retains its private identity material and stores the peer's
   authenticated public identity. Subsequent sessions prove possession and
   establish fresh session encryption keys using the selected protocol.
4. Unexpected identity changes stop the connection and require explicit
   re-enrollment. Restoring a coach identity/roster requires a protected backup.
5. Revocation is per relationship. It ends active sessions and prevents subsequent
   admission without affecting other athletes or coach destinations.

No manual fingerprint comparison is required for this initial trust model.
Cloudflare and the relay are trusted during initial enrollment: compromise at
that point could substitute identities. During normal forwarding the relay sees
routing, traffic sizes/timing and connection IPs, but receives encrypted sample
payloads. This is payload confidentiality, not anonymity or proof of GDPR
compliance. EU deployment still needs consent/lawful-basis, retention, processor
and international-transfer arrangements appropriate to the service.

Keep keys and enrollment credentials out of URLs, ordinary config exports and
logs. Use application credentials separate from coach/client codes. Management
GUIs bind to loopback by default; LAN access must be deliberate and authenticated,
with appropriate HTTPS or a secure access path. Protect state-changing requests
against CSRF and reject unexpected origins. Production key storage is a separate
implementation decision from the prototype's restricted local files.

## 6. Wire data, timing and recovery

JSON remains the logical application format. Encrypt its serialized payload and
carry ciphertext in a versioned outer envelope (base64 initially). Only the coach
code and protocol/session routing metadata need be visible. The relay assigns
connection handles; it never trusts a client-supplied destination connection ID.

Logical content before encryption:

```json
{
  "v": 1,
  "type": "samples",
  "coach_code": "12345678",
  "client_code": "87654321",
  "workout_id": "<random-workout-id>",
  "stream_id": "<acquisition-clock-epoch>",
  "first_seq": 184,
  "events": [
    {
      "seq": 184,
      "device_id": "power-meter-1",
      "elapsed_us": 45750000,
      "metric": "power",
      "value": 250,
      "unit": "W"
    }
  ]
}
```

The encrypted coach/client tuple must match the authenticated relationship.
Include routing/session context in the protocol's authenticated data so changing
an outer route cannot silently relabel a sample. Envelope details are illustrative,
not a replacement for the chosen encryption protocol's nonce/replay rules.

Required message families: enrollment/session authentication, inventory and
device changes, workout start/pause/resume/end, sample batches, durable receipt,
resume/range requests, permanent-gap declarations, errors and sharing stop.

- A workout ID survives network reconnects. A stream ID identifies an acquisition
  clock/sequence epoch; process restart starts a new stream if continuity cannot
  be proved. A relay connection ID is temporary and never an archive identity.
- Sequence individual journal events within each stream, not merely WebSocket
  frames. Deduplicate by authenticated client, workout, stream and event sequence.
  Rebatching and replay must not change those identities.
- Require a UTC anchor and elapsed monotonic timestamps for each stream. Retain
  original time and clock-quality metadata. Report clock jumps/uncertainty;
  never subtract monotonic clocks from different machines.
- Receipts identify committed ranges. A missing sequence must not block all
  later progress; explicit gap records distinguish unavailable data from data
  still expected. Maintain a separate receipt cursor for every coach destination.
- Retry unacknowledged events after reauthentication. Lost acknowledgements may
  cause retransmission but never duplicate archive records. Reject conflicting
  content under an already committed event identity.
- Mark replay as historical. Prioritize current samples over backfill and rate
  limit recovery so one destination cannot consume the machine's resources.
  Freshness uses source time and synchronization uncertainty, not just arrival
  time. Later live adapters must never present historical replay as current.

Start with the original 250 ms batch target, preserving every acquired timestamp
within a batch. Measure overhead with multiple destinations: sending to three
coaches means approximately three times the outbound payload and relay traffic.

## 7. Cloudflare setup

Keep a small TypeScript Worker project under `relay/`, with Wrangler configuration,
locked dependencies, schema fixtures and deployment/runbook instructions. Use
separate development and production namespaces and secrets.

Proposed resources:

- A directory component with atomic coach-code registration, owner identity and
  relay revision. Initially a singleton SQLite-backed Durable Object is enough.
- A `COACHES` binding to SQLite-backed per-coach Durable Objects. Both athlete
  and coach routes dispatch by canonical coach code to the same object.
- One authenticated coach socket per code and bounded pending/admitted athlete
  sockets. Only that coach can admit or revoke its pending connections.
- Hibernation-compatible WebSocket handling and serializable socket attachments.
  Reconstruct routing/roles after eviction; do not rely on process memory.
- Limits on pending connections, message size, rate and queues; heartbeat,
  disconnect and quota errors that applications can distinguish and recover from.

The relay forwards encrypted payloads and targeted receipts. It stores ownership
and routing state, not workouts, FIT files, sample queues or decryption keys.
Coach offline means the athlete spools locally. Relay restarts or coach replacement
require fresh admission; a failed authentication must not evict a valid coach.

Provisioning sequence:

1. Implement and test Worker/objects locally with Wrangler and synthetic traffic.
2. Configure development bindings and migrations, then provision registration
   credentials through Cloudflare's secret mechanism. Keep credentials out of Git.
3. Deploy to a development endpoint; configure both applications with its directory
   URL. A custom domain can follow; no per-coach DNS is needed.
4. Register two independent coach instances and test simultaneous routes, pairing,
   isolation, hibernation, reconnects and archive acknowledgements.
5. Record resource names, versions, rollback procedure and measured usage. Recheck
   current quotas before a real pilot; backfill, receipts and multiple destinations
   add traffic beyond the original single-destination capacity example.

Cloudflare documents [Worker/DO setup](https://developers.cloudflare.com/durable-objects/get-started/)
and [WebSocket hibernation](https://developers.cloudflare.com/durable-objects/best-practices/websockets/).
This document specifies the setup work; it does not claim resources are provisioned.

## 8. Implementation order and acceptance

| Stage | Work | Evidence required before moving on |
|---|---|---|
| 1. Schema and archive | Synthetic event source, coach journal, workout lifecycle, CSV and FIT exports | Known input produces correct timestamps, units, gaps and FIT summaries; independent FIT decode and sample import. |
| 2. Athlete integration | Acquisition subscriber, separate exporter, local spool and destination list | Existing trainer behavior remains unchanged when exporter stalls, exits or fills its queue; original meter/trainer values retained. |
| 3. Local end-to-end | Worker/DO development relay, encrypted sessions and coach admission | One athlete sends to two coaches at once; both independently archive; two athletes with identical device names remain separate. |
| 4. Web management | Athlete destination checkboxes and workout controls; coach roster/status/downloads | Browser-tested enrollment, selection, stop, revoke, incomplete archives and independent instances. |
| 5. Cloudflare deployment | Development resources and reproducible setup | Same scenarios over real WSS; no inbound ports at athlete or coach; hibernation and namespace separation verified. |
| 6. Recovery and ride | Real trainer/meter session, network faults, restarts and final export | Local ride unaffected; missing ranges repaired within retention limits; all exports regenerated without duplicate samples. |

Specific demonstration: run coach A and coach B on separate ports/directories,
pair one ftms56 athlete to both, and record a ten-minute workout. Disconnect B
for two minutes while A continues. Restore B, wait for its backlog to drain and
finish the workout. Compare canonical measurements and archive completeness
between A and B; recipient-specific identifiers and metadata need not match.
Download FIT/CSV through each GUI and open FIT in an independent application.

Also exercise: application crash after commit but before receipt; lost finish
message; interrupted workout recovery; sensor disconnect; clock adjustment;
disk full; spool eviction; one malicious/oversized stream; revoked credentials;
unexpected peer identity; stale replay; coach restart; and duplicate codes.
Report hardware, unit, browser, relay and importing-application results separately.

## 9. Packaging and later extensions

Keep the base local bridge lightweight. Add optional dependency groups for remote
transport/crypto and coach FIT encoding after selecting maintained libraries.
SQLite and CSV can use the Python standard library. Node/Wrangler belongs to
relay development/deployment, not the athlete or coach runtime installation.

Offer separate Linux user-systemd units for the bridge/exporter arrangement and
coach service, with documented state, archive and GUI-port configuration. Do not
assume Windows BLE or service support is solved by a portable WebSocket library;
the present bridge also contains Linux-specific discovery and process integration.

Later phases add HRM and physiological sensors, live JSON integrations, and one
selected athlete's BLE/ANT+ output. Selecting a live athlete must never stop
other archives. A future shared coach server can host separate coach identities
and stores, but the first version uses independent processes for straightforward
testing and isolation. No custom Windows kernel driver is part of this plan.

Before implementation, settle the crypto protocol/library and FIT encoder through
small compatibility tests. Before deployment, choose the Cloudflare account and
development endpoint. Neither choice changes the two-code UI or the requirement
for multiple simultaneous coach destinations.
