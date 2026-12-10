# Moxy and Polar feeds for the dashboard

The bridge offers independent sensor devices through DIRCON (GATT operations over
TCP). Each has its own `_wahoo-fitness-tnp._tcp` mDNS advertisement. A dashboard
connects to these endpoints without making additional BLE connections to the
physical sensors. Trainer control and sensor readers are independent.

| Device | Default TCP port | Service | Measurement |
| --- | --- | --- | --- |
| `vHRM` (i3nuc configured as `vPolarH10`) | 36872 | `180D` | `2A37` |
| `vMoxy` | 36877 | `6404d801-4cb9-11e8-b566-0800200c9a66` | `6404d804-4cb9-11e8-b566-0800200c9a66` |

Use mDNS's advertised address/port and full service UUID, rather than requiring a
particular device name. The Moxy vendor UUID must not be shortened to `D801` in
Bluetooth's standard base UUID. The GUI shows advertisement state, source
connection, app connection count and errors for each endpoint.

## Polar: original RR retained

The existing HRM endpoint forwards **every original Heart Rate Measurement
packet**, byte for byte, to every subscribed reader. That includes flags, uint8
or uint16 bpm, optional energy and all RR intervals in their original order and
1/1024-second units. No correction, interpolation, deduplication, synthetic RR,
or cached packet replay on subscription is performed. FTMS carries only bpm;
use the separate HRS characteristic for dashboard RR analysis. Polar ECG/vendor
services are not provided. See [heart-rate integration](heart-rate.md).

## Moxy setup

Install the existing `ble` extra; no new runtime dependency is required. In the
bridge web GUI, use **Moxy muscle oxygen → Find Moxy sensors**, then select the
awake sensor and **Use selected Moxy**. Disconnect Zwift before discovery. The
scanner runs in a separate process and connection/reconnection uses an isolated
BLE helper, like the HRM/power-meter paths. Selecting **Disabled** releases Moxy.
This first version supports one selected Moxy, shared by up to eight DIRCON readers.

Configuration fields:

- `moxy_address`: BLE MAC; null disables collection.
- `moxy_name`: physical device display name.
- `moxy_adapter`: adapter address/name; defaults to `ble_adapter`.
- `moxy_dircon_name`: `vMoxy` by default.
- `moxy_dircon_port`: 36877 by default; must differ from other bridge ports.
- `sensor_dircon`: existing shared switch for the separate power/HRM/Moxy endpoints.

An endpoint is advertised while configured, even if the physical device is asleep.
No measurements are synthesized during outages. Readers keep their subscriptions
across a physical reconnect. Switching/disabling the source closes its consumers;
they must reconnect. A trainer outage does not close independent sensor feeds.

## Moxy wire contract

Source: `Moxy 5 BLE profile 2018_9_10.xlsx`, sheet **Rev B**, cells **A74:G83**,
provided at
`/home/sl/work25/trainer_dashboard/trainer_dashboard/references/bluetooth/`.
SHA-256: `5bf1c5782d1a149dff1d326e46d41f3f9c199e7427c90d84d5ab30218f68aabf`.
The supplied dashboard's `ble/smo2.py::parse_smo2` corroborates the little-endian
`<HHHHB` layout and scaling. The original workbook is unchanged.

| Offset | Type | Meaning | Status conversion |
| --- | --- | --- | --- |
| 0 | uint16 LE | Sensor count | Integer, unchanged |
| 2 | uint16 LE | Current saturated haemoglobin | ÷10 → SmO₂ percent |
| 4 | uint16 LE | Previous saturated haemoglobin | ÷10 → previous SmO₂ percent |
| 6 | uint16 LE | Total haemoglobin | ÷100 → g/dL |
| 8 | uint8 | Request time set flag | 0/1 → false/true |

Subscribe to the measurement characteristic with the ordinary DIRCON SUBSCRIBE
operation. Notifications contain all nine original bytes. Counters are not used
to discard duplicates or fabricate missing samples. The bridge does not guess a
counter rollover/gap rule beyond the supplied profile. Unsupported lengths are
reported as a sensor error and trigger reconnection rather than guessed decoding.
Out-of-range measurement values remain in the raw packet; GUI/MCP conversions
report null rather than presenting them as valid physiological readings.

The measurement characteristic offers **Read + Notify**. Explicit READ returns
the latest received raw packet only while connected and no more than five seconds
old; otherwise it reports unavailable. SUBSCRIBE does not replay cached data.
Device Information identifies the virtual proxy. This is a live measurement
subset: Device Control, clock setting, calibration, battery and historical-record
transfer are not exposed. No writes are sent to Moxy. If its current configuration
does not produce notifications, start/configure it through the physical device or
its existing software before testing. Adding controlled start/rate commands can
follow actual hardware validation.

## Local HTTP/MCP

`/api/status` adds `moxy` selection/reading state and `sensor_dircon.moxy` endpoint
state. `reading.live` becomes null after five seconds or disconnect; the labelled
`last_measurement` is diagnostic history. The shared `/api/sensor-events` cursor
feed adds `source=moxy`, raw bytes, parsed values, receipt times and BLE session
identity. The read-only MCP `sensor_events`, `live_readings` and `devices_list`
expose the same source. Sample timestamps are bridge receipt, not sensor timestamps.

There is no DIRCON history/replay. Use the bounded cursor feed if dashboard polling
needs backlog/gap reporting. HRM and Moxy are not added to the encrypted remote
coach schema by this change; that requires a separate schema/archive extension.

## Validation boundary

Socket tests cover discovery, full vendor UUID advertisement, raw notification
fan-out, no replay on subscribe, fresh/stale READ, blocked control writes, physical
reconnect, trainer independence, disabling and persisted GUI/API selection. Existing
HRM tests cover byte-for-byte multi-RR forwarding to independent readers.
Moxy hardware and the actual dashboard integration remain untested; the user
requested code/GUI preparation while the sensor is unavailable.

## Dashboard source review and future control/ECG support

Reviewed the live dashboard checkout on 2026-12-09:
`/home/sl/work25/trainer_dashboard/trainer_dashboard/ble/smo2.py`, `polarh10.py`
and `bledata.py`. Another session is updating that checkout; no dashboard files
were modified by this review.

- `SMO2_Data.post_init` reads D810 to show the update mode. Its new capability
  check skips that operation when the characteristic is absent. This metadata
  read is not required to decode D804 measurements.
- `SMO2_Service.ble_client` implements a requested update-rate change as D810
  writes `[4,0,0,0]` (stop), `[0,mode,0,0]` (change mode), polling D810 until the
  mode is observed, then `[3,0,0,0]` (start). This affects the shared physical
  sensor, not just the requesting reader. The workbook lists D810 as Write +
  Notify, while dashboard code also reads it: discover and verify actual hardware
  permissions before implementing its read-through behavior.
- Polar PFC is a separate configuration service:
  `6217ff4b-fb31-1140-ad5a-a45545d7ecf3`, with feature-read characteristic
  `6217ff4c-c8ec-b1fb-1380-3ad986708e2d` and write/indication control point
  `6217ff4d-91bb-91d0-7e2a-7cd3bda8a1f3`. Dashboard startup queries current settings;
  the settings path writes changes. In this implementation opcode 8 sets physical
  BLE multi-connect and opcode 9 queries it. Neither is needed for several TCP
  readers sharing the bridge's one BLE connection.
- Polar PMD is separate again: service `fb005c80-02e7-f387-1cad-8acd2d8df0c8`,
  control point `fb005c81-02e7-f387-1cad-8acd2d8df0c8`, data
  `fb005c82-02e7-f387-1cad-8acd2d8df0c8`. The source contains ECG/ACC scaffolding;
  its presence does not establish a working dashboard ECG feature. The ECG path
  queries settings (`01 00`), starts a stream (`02 00 ...`) and stops (`03 00`).
  A future ECG client needs both control replies and original PMD notifications.

The measurement-only subset is an endpoint implementation choice, not a DIRCON
transport restriction. Our BLE worker already supports generic GATT operations,
including indications delivered as DIRCON NOTIFY packets and physical write mode
selection from characteristic properties. The sensor parent currently exposes
only its explicit measurement catalog and does not route arbitrary host requests.

The next extension should retain concurrent measurement readers but assign one
control owner per physical sensor/session, serialize GATT transactions, preserve
asynchronous control-point replies, and keep an ECG client's stop/disconnect from
tearing down ordinary HR/RR collection. Starting/changing a shared PMD stream needs
an explicit policy for other readers. A successful DIRCON WRITE reply means the
BLE write completed; it is not the device's separate command-result indication.
Retain PMD packet boundaries and sensor timestamps and check sustained backpressure
with the actual ECG app. This future support is not implemented or advertised yet.

### i3nuc test preparation, 2026-12-09

Installed the updated wheel into both bridge and MCP environments after confirming
no trainer/gateway/sensor clients were connected. Previous installed packages and
before/after status are retained on i3nuc under
`~/.local/share/ftms56/deployments/20261209-moxy/`. Both dependency checks passed;
trainer readiness returned and the new GUI was served. No configuration was
changed by installation.

A real TCP client of `vPolarH10` on 36872 received six original HRS packets with
nine RR intervals. Local test capture is in
`.local/deployments/i3nuc-20261209-moxy/polar-dircon-test.json` (not committed).
Moxy's first scan timed out during startup; a subsequent scan found
`Moxy5 3250:1.5`. After selection, `vMoxy` was advertised on 36877. Physical Moxy
connection and measurement reception were still pending at this checkpoint;
advertisement alone is not a successful sensor-data test.

**Subsequent live result:** Moxy repeatedly reached the connection/service-discovery
phase but timed out on the original central adapter. `hcitool -i hci1 con` showed
five existing links (trainer, power meter, H10, left Play, right Play). An isolated
probe on the unused hci2 adapter connected immediately and received valid nine-byte
measurements. This points to adapter capacity/load or adapter-specific behavior;
a fixed five-link hardware limit was not independently established.

Persisted Moxy's adapter as `0C:EF:15:47:87:15` while leaving other device adapter
settings unchanged. After an idle bridge restart, both physical Polar and Moxy
connected, and concurrent DIRCON readers received original HR/RR and Moxy data on
36872/36877. The raw packet capture is retained locally as
`.local/deployments/i3nuc-20261209-moxy/sensors-dircon-test.json`. Trainer readiness
returned. Moxy reports its clock-unset flag; no clock write was performed.
This is a short live transport test, not dashboard or endurance validation.

## Graceful disconnect requirement

The user reports that this Moxy may require a power cycle if its host disappears
without a proper BLE disconnect. Normal disable/restart must therefore call and
await `BleakClient.disconnect()` while BlueZ is still running. Stop the bridge
before stopping BlueZ, unplugging its adapter or shutting down its BLE transport.
A process kill, kernel failure or power loss cannot guarantee a peripheral sees
that disconnect.

The previous generic helper shutdown allowed only 250 ms before SIGKILL, shorter
than its own disconnect timeout. The revised helper allows five seconds for the
BLE disconnect and seven seconds for process cleanup (ten for the trainer's
redundancy supervisor). Parent EOF also cancels pending scan/connect work so it
can reach cleanup promptly. A non-daemon cleanup thread keeps normal live sensor
shutdown off the trainer loop and is joined during normal process exit. Reconnects
on the same configured device/adapter wait for old-helper cleanup to finish.
Timeout/forced-exit fallback is logged rather than silently treated as a successful
disconnect. The systemd template allows 30 seconds for whole-bridge shutdown.

Regression tests cover a disconnect taking longer than 250 ms, shutdown during
service discovery, nonblocking parent cleanup, reconnect gating and the logged
stuck-helper fallback. Physical restart/reconnect testing remains necessary before
calling this Moxy recovery behavior proven.

Concurrent readers remain supported: up to eight clients per separate sensor
endpoint, each with independent subscriptions. One reader disconnecting does not
close the bridge's physical BLE link. A single control-owner policy discussed
above concerns future configuration/PMD control writes, not measurement readers.
