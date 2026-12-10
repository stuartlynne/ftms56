# Heart rate and independent sensor feeds

The bridge can own one BLE Heart Rate Monitor connection alongside the trainer
and external Cycling Power meter. Use **Heart rate monitor → Find heart rate
monitors** in the web GUI, select the strap and apply. Wear/wake the strap first;
close competing BLE clients and disconnect Zwift before a discovery scan.
Selection persists in the normal bridge JSON configuration. **Disabled** releases
the strap. Reconnects are automatic, independent of the trainer and Plays.

**Request BLE pairing** enables Bleak's `pair=True` connection option for straps
that require bonding. Leave it unchecked for existing open-mode straps. Pairing
may need OS/strap setup; this option requests pairing and is **not** proof of an
encrypted live link. See [Bleak's pairing API](https://bleak.readthedocs.io/en/stable/api/client.html).
No new dependency is needed beyond the existing `[ble]` extra.

## Zwift test

Once the strap is connected and bpm is visible in the GUI, reopen Zwift's pairing
screen and look for the virtual trainer in the **Heart Rate** slot. Keep the
virtual trainer selected for power/resistance as before. Two paths are provided:

- FTMS Indoor Bike Data includes the selected strap's bpm (feature bit 10,
  measurement bit 9). Out-of-range uint16 HR is omitted, never clamped to 255.
- The same DIRCON endpoint advertises Heart Rate Service `180D`, with notify-only
  Heart Rate Measurement `2A37`. Each original packet, including RR and contact
  information, is forwarded unchanged to each subscribed client.

FTMS contains bpm only. RR is never inserted into FTMS, repeated with trainer
updates, or replayed when a reader subscribes. Stale/disconnected HR (five seconds)
and reported poor skin contact suppress FTMS bpm; HRS still preserves original
packets and contact flags. An application may retain its last displayed HR until
its own timeout. Source bpm of zero is treated as unavailable for FTMS.

Service discovery advertises configured HRM capability even while the strap is
asleep. Removing/adding the strap changes the advertised service list; re-pair in
Zwift if it has cached the previous list. **Zwift recognition/use requires a live
ride test; packet-level tests alone do not establish application compatibility.**

## Dashboard via MCP (preferred first integration)

The client MCP companion adds `sensor_events(epoch, after_seq, limit)` and
independent `power_meter`/`hrm` entries in `live_readings`. The latter is a cached
snapshot for GUIs, not an RR stream. Use `sensor_events` for recording/analysis:

1. Call with no cursor. For live-only use, retain returned `epoch` and
   `latest_seq`; to consume retained history instead, start with the returned
   page and `last_seq`.
2. Poll with `epoch` and `after_seq=last_seq`. A 50 ms interval is a starting point;
   calls bypass the normal 500 ms snapshot cache.
3. Consume **every** event and every element of its `rr_ticks` array, in order.
   `rr_ticks` is raw unsigned 16-bit HRS data in 1/1024 second; `rr_ms` is its exact
   conversion. `raw_hex` preserves the measurement for later review. No NN
   correction, interpolation or DFA calculation is performed.
4. Drain pages immediately while `more=true`. Save `last_seq` only after
   processing the page. Each reader has its own cursor; reads do not consume
   another reader's events.
5. `reset=true` means the bridge restarted. `dropped>0` reports events older than
   the bounded 4096-event memory history. A change of a sensor's `session` UUID
   means its BLE worker reconnected. Mark these as discontinuities. This history
   is not a durable workout archive; it cannot detect losses inside the strap or
   radio before receipt. Do not silently interpolate across gaps.

Sequences are decimal strings to avoid JavaScript rounding. Events distinguish
`source=hrm` and `source=power_meter`, with device identity and connection session.
Power-meter events contain **actual meter** watts/raw CPM, regardless of which
power source Zwift currently uses. They never substitute trainer fallback power.
`live_readings.devices.ftms` remains actual trainer telemetry.

Times are bridge **receipt** (`received_monotonic_s`, `received_unix_s`), not beat
occurrence timestamps. The sensor helpers are checked at up to 20 ms selector
intervals when configured; OS scheduling and other work can add time. Arrival
jitter must not be used to recalculate RR durations. Measuring the sensor's own
latency requires separate BLE/ECG instrumentation.

Example, from this checkout in the separate MCP environment:

```sh
# Remote access remains through a tunnel; do not expose the unauthenticated MCP.
ssh -N -L 36869:127.0.0.1:36869 sl@i3nuc
.local/mcp-venv/bin/python examples/sensor_feed.py --duration 60 --period .05
```

The example prints raw events and an upper estimate of receipt-to-consumer delay
using the bridge's monotonic timestamps plus request RTT. It does not compare
monotonic clocks between hosts. MCP is read-only and runs outside the trainer
process. It adds no device discovery or competing BLE connections.

Equivalent local/LAN HTTP cursor API:
`GET /api/sensor-events?epoch=<uuid>&after=<decimal>&limit=256` (maximum 512).
This has the same network access boundary as the existing management/status GUI;
keep it on a trusted network or behind your authenticated HTTPS proxy. DIRCON
itself is plain TCP, not an encrypted transport.

## Dashboard via DIRCON

Connect to the same virtual-trainer port/profile that Zwift is using. Discover
service `0000180d-0000-1000-8000-00805f9b34fb`, enumerate characteristics and subscribe
to `00002a37-0000-1000-8000-00805f9b34fb`. Notifications contain original BLE HRS
values, including multiple RR intervals per packet. Unsubscribing one reader
does not stop collection or affect another reader. There is no notification
history/replay over DIRCON.

The Cycling Power service on the trainer endpoint remains the **selected virtual
trainer power** (including fallback). Two additional independent DIRCON endpoints
are advertised when their respective sensors are configured:

| Endpoint | Default port | Data |
| --- | --- | --- |
| `vPowerMeter` (i3nuc: `vPower2Max`) | 36871 | Original Cycling Power measurements from the meter only |
| `vHRM` (i3nuc: `vPolarH10`) | 36872 | Original HRS measurements from the strap, including RR |

Each has its own `_wahoo-fitness-tnp._tcp` mDNS advertisement, stable serial and
locally administered virtual MAC, and standard service UUID. They share existing
BLE connections and accept up to eight independent readers apiece. They remain
available through trainer outages and permit concurrent trainer control and sensor
reading. Sensor disconnects produce no synthetic zero/fallback notifications; the
source reconnects automatically. No cached RR is replayed when a reader subscribes.

The power profile offers Cycling Power Feature and Sensor Location reads from the
physical meter's discovered metadata; until available, reads report unavailable.
It retains measurement feature bits 0–8 and force/torque context bit 16, omitting
control-point capabilities. Manufacturer/model/serial identify the virtual proxy.
Calibration/control, Polar ECG and vendor-specific features are not forwarded.
This is standard GATT data over TCP, not an additional BLE advertisement.

For the Zwift experiment, select **vPower2Max** for Power Source and **vPolarH10**
for Heart Rate, keeping **vKICKR5_54BD** for Resistance. Wake both physical sensors
first. Cadence may also be available from the meter's crank-revolution fields.
The GUI reports each virtual sensor's advertisement, port, app-connection count,
source connection and errors. A stale source remains discoverable but has no new
measurements to send.

## Configuration fields

`hrm_address`, `hrm_name`, `hrm_adapter` (defaults to the trainer's central adapter),
and `hrm_pair` (default false). A null address disables the connection. No extra
BLE peripheral adapter is required for the HRM central connection, subject to the
adapter's connection capacity.

The Internet coach schema still contains its existing trainer/vshifters data.
This addition exposes HRM/RR locally; remote HRM archival needs an explicit schema
and coach-consumer extension. It does not silently add RR to coach uploads.

## Initial hardware result

On 2026-12-09, the i3nuc bridge connected to a Polar H10 and forwarded live bpm/RR
to both a DIRCON test client and the MCP consumer. With 50 ms MCP polling over an
SSH tunnel to Whiskey, 42 consecutive packets had an estimated receipt-to-consumer
upper delay of 33.5 ms median / 56.5 ms maximum. No reconnect or history gap occurred
in that short test. This supports trying the dashboard integration; sustained rides
and actual Zwift HR pairing still require testing.

Separate sensor DIRCON settings: `sensor_dircon` (default true),
`power_dircon_port`/`hrm_dircon_port` (36871/36872) and
`power_dircon_name`/`hrm_dircon_name` (`vPowerMeter`/`vHRM`). Ports must be distinct
from the other bridge listeners. Only configured sensors get listeners and mDNS
advertisements. Set `sensor_dircon: false` to disable both extra endpoints.

Moxy has its own optional `vMoxy` endpoint; see [the shared dashboard connection
contract](moxy.md). `sensor_dircon: false` disables that endpoint as well.
