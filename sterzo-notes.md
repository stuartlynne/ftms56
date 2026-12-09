# ftms56 — Elite Sterzo Smart over DIRCON

## Goal

Expose the physical Sterzo Smart as an independent `vSterzo` endpoint. Zwift already receives live data from separate `vPower2Max` and `vPolarH10` endpoints with no BLE or ANT+ dongles on the Zwift host. **Sterzo over DIRCON remains unverified.** This test exercises a proprietary 128-bit service and a bidirectional handshake.

## BLE interface

The following UUIDs come from PyCycling and QZ. Short labels below refer to the last four digits of the first UUID group.

| Role | UUID | Operation |
|---|---|---|
| Steering service | `347b0001-7635-408b-8918-8ff3949ce592` | Discover |
| Steering angle | `347b0030-7635-408b-8918-8ff3949ce592` | Notify |
| Control point | `347b0031-7635-408b-8918-8ff3949ce592` | Write |
| Challenge | `347b0032-7635-408b-8918-8ff3949ce592` | Indicate |

Decode a four-byte angle in degrees with `angle, = struct.unpack("<f", data)`. Preserve the original bytes when forwarding.

## Handshake observed in PyCycling

1. Subscribe to `0032`, then `0030`. Write `03 10` to `0031`.
2. On the `0032` indication, read `i = int.from_bytes(data[2:4], "big")`.
3. Read two bytes at offset `2 * i` in `sterzo-challenge-codes.dat`. Write `03 11` followed by those bytes in file order to `0031`.
4. Wait one second, then write `02 02` to `0031`.

QZ appears to subscribe directly to the angle. Check whether this alone produces live measurements on the available firmware.

## First integration test

- Reuse the existing standalone DIRCON server. Give `vSterzo` a distinct identity and free TCP port. Try the full service UUID in `ble-service-uuids` and return it in service discovery.
- Let Zwift drive initialization. Relay control writes to BLE and forward challenge indications and angle notifications as DIRCON notifications. Keep the local handshake disabled during this test.
- Log discovery, subscriptions, writes and payloads by connection. With direct pairing disabled, verify that turning left, centring and turning right steer the avatar. Repeat after reconnecting. If pairing stalls, compare the last successful step with a direct BLE trace.

## References

- [PyCycling client](https://github.com/zacharyedwardbull/pycycling/blob/master/pycycling/sterzo.py) · [Bleak example](https://github.com/zacharyedwardbull/pycycling/blob/master/examples/sterzo_example.py)
- [QZ Sterzo implementation](https://github.com/cagnulein/qdomyos-zwift/blob/master/src/devices/elitesterzosmart/elitesterzosmart.cpp)
- [Zwift-Steer ESP32 emulator](https://github.com/matandoocorpo/Zwift-Steer) · [Keith Wakeham’s reverse engineering](https://titanlab.co/zwift-steering-sterzo-pwned/)
- [Unofficial DIRCON protocol specification](https://github.com/elfrances/wahoo-fitness-tnp)

## Initial implementation — December 9, 2026

`ftms56.sterzo_dircon` is a separate experimental relay, running on i3nuc as
`ftms56-sterzo.service` (started for this test, not enabled at boot). It advertises
`vSterzo` at TCP port 36876, with the full steering service UUID in its mDNS TXT.
The distinct virtual MAC is `02-56-00-00-00-58`.

The physical device was discovered as `STERZO`, `E8:24:DB:2F:77:15`, RSSI -58.
Its BLE connection uses adapter `3C:78:95:84:CC:B7` (currently hci0). Live service
discovery confirmed the three documented characteristics plus additional vendor,
battery, GAP/GATT and device-information characteristics. The relay exposes the
actual discovered catalog and forwards reads, writes, subscriptions and original
notification bytes via the existing isolated BLE helper. It sends no local
Sterzo activation commands and includes no challenge-code table.

One TCP session owns subscriptions/writes; read-only probes cannot take that
ownership. The physical BLE session and subscriptions survive owner TCP disconnects.
BLE loss closes TCP clients; subscriptions are restored on BLE recovery.
No prior angles or challenge responses are replayed. Requests, replies, challenge
indications and angles are logged with connection identity in the user journal.

- Status: `~/.local/state/ftms56/sterzo-status.json`
- Trace: `journalctl --user -u ftms56-sterzo.service`
- Stop: `systemctl --user stop ftms56-sterzo.service`
- Unit: `deploy/ftms56-sterzo.service` contains the current lab addresses.

Validation: 510 tests passed, one optional module skipped. The new test carries
subscriptions, a bidirectional mock handshake and angle notifications over real
TCP/helper framing, including notification-before-write-reply, original request
sequence preservation, ownership and disconnect cleanup. Physical BLE discovery
and network mDNS advertisement were verified. Zwift discovery, handshake and
actual in-game steering remain to be tested. This is an isolated experimental
service, not yet part of the main GUI or installer.

### First Zwift discovery result

Zwift listed `vSterzo` under Power Source, not Controls. Its log explicitly
recognized `347B0001-7635-408B-8918-8FF3949CE592` and populated the expected
steering/control/challenge characteristics before opening any TCP connection.
It assigned component type 6; no Sterzo TCP connection or handshake followed.
This establishes service recognition but not selection as a steering controller.
The next isolated test changes only the advertised name to exact physical
`STERZO`, retaining virtual MAC/serial and the same GATT catalog.

Separately, KICKR BIKE PRO disappeared in that Zwift run despite a healthy
publisher visible from Whiskey. Zwift logged `CreateWFTNPDevice called with no
TXT attributes` for it (also for vPolarH10). Only the Ride mDNS publisher was
refreshed, without restarting the Ride server, trainer or physical Plays.

The Ride advertisement refresh restored FC82 recognition in Zwift's log at
13:34:02 (Zwift clock). On the Sterzo restart, BlueZ retained Connected=true and
ServicesResolved=true while the replacement helper scanned unsuccessfully. The
relay now allows three seconds for helper exit after IPC EOF, permitting its BLE
disconnect before the generic forced-close fallback. The stuck Sterzo connection
was explicitly disconnected through BlueZ; other device connections were left
running. Five focused relay/BLE tests passed after this lifecycle correction.


### Subscription recovery correction

Zwift subsequently selected the endpoint for Steering, still using its cached
`vSterzo` identity. The physical battery read was 100%. Initial discovery and
subscriptions succeeded, and angle notifications contained `ffffffff` (NaN,
not a usable angle). Zwift disconnected/reclassified and resumed with control
writes `03 12 ...` but no new subscriptions. Resetting BLE on TCP disconnect
therefore lost the challenge subscription and left the handshake without replies.

The relay now retains physical BLE and subscriptions across TCP sessions. It
subscribes to angle and challenge at physical connection, including after relay
restart, so cached Zwift sessions can resume. This is subscription setup only:
Zwift still supplies all control/handshake writes. Nonfinite angle status is
reported as null while original notification bytes are forwarded unchanged.
The TCP regression now explicitly tests resumed writes without resubscription.
Five focused tests passed; live handshake recovery is the next check.

### Confirmed live result — both controllers working

After restarting Zwift, the user confirmed Sterzo steering over DIRCON, then
confirmed both Sterzo and the Play/Ride gateway working together. Live status
showed a finite steering angle (1.37 degrees), one Sterzo TCP client, and a
simultaneous Ride session with both native Play sources connected.

Zwift's assignment log explains the pairing-screen behavior precisely:

- 13:41:15: selecting KICKR BIKE PRO assigned it both Steering and ZP User Input.
- 13:41:17: reselecting vSterzo assigned Steering to vSterzo while preserving
  KICKR BIKE PRO as ZP User Input.
- Later assignment snapshots retained that combination.

For this experimental configuration, select KICKR BIKE PRO first, then select
Sterzo for steering. Selecting the Ride gateway can replace the current Steering
assignment; this was not a physical BLE disconnect. The advertised exact name
was STERZO, but Zwift continued displaying its cached vSterzo identity, so this
run does not isolate whether the name change was necessary. Saved evidence:
`.local/deployments/i3nuc-20261209-sterzo/zwift-both-working.txt`.
