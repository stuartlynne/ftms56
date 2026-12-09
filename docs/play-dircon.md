# Native Zwift Play over DIRCON — experimental

## Current result

Zwift did not offer the separate native Play endpoints in its Controls picker.
The FC82 gateway, advertised as **KICKR BIKE PRO 0056**, did work. Its combined
mode now supplies trainer measurements/control and both Play controllers through
one DIRCON endpoint, with user-confirmed virtual shifting and no unsupported
trainer warning. Physical sensors and Plays still connect to the bridge over BLE.
See the combined gateway setup and final validation below. The intervening
sections retain the experiment sequence; pending results there are historical.
Sustained reliability, nonzero trainer EBrake and graceful active-session shutdown
remain open.

## Native transport experiment

The original experiment changes only the virtual transport. Physical left/right Plays
still connect to ftms56 over BLE. The existing native Play 1.3.1 GATT layout,
independent encrypted handshake, button remapping/repeat logic and haptic handling
are reused through a TCP implementation of the same application interface.
It does not emulate a Zwift Ride or add a fake power/trainer service.

Set these fields in the configured Play proxy JSON (not the main bridge JSON):

```json
{
  "virtual_transport": "dircon",
  "dircon_bind": "0.0.0.0",
  "dircon_left_port": 36873,
  "dircon_right_port": 36874
}
```

Existing physical addresses and adapter fields remain in that file. The adapter
addresses are retained as stable native GATT serial identities in DIRCON mode;
virtual BLE advertisements and GATT servers are not started. Physical BLE still
uses `central_adapter`; DIRCON mode does not require separate peripheral adapters.
The default transport is `ble`. Returning to `ble` restores the previous virtual
GATT transport on the next proxy restart.

There are two `_wahoo-fitness-tnp._tcp` mDNS advertisements:

- **Zwift Play-L 0056**, TCP 36873
- **Zwift Play-R 0057**, TCP 36874

These names are a name-only identification experiment following the first test
with `vPlay Left` / `vPlay Right`. All service UUIDs, TXT identities, GATT values
and native protocol behavior are unchanged.

Each announces the native Zwift service UUID and a unique serial/virtual MAC.
GATT discovery returns the same Device Information, Battery and Zwift services as
the BLE proxy. The native GATT serial carries the existing left/right prefix.
BLE manufacturer advertisement data has no established mapping in our DIRCON
implementation; whether Zwift can identify native Plays without it is a specific
uncertainty in this experiment. No unsupported TXT convention is assumed to work.

The application permits read-only discovery probes alongside one subscribed/write
owner per side. Sessions, subscriptions and keys are independent between left
and right. Disconnect releases pressed state and clears the virtual key without
reconnecting the physical Play or the other virtual side. Partial frames and slow
readers have bounded time/queue limits. No cached button press is replayed to a
new session. Existing physical disconnect handling sends a neutral state while
retaining the virtual link.

The GUI's controller details show virtual transport, port, TCP client count and
request count. Last-request metadata (opcode, UUID, length) is available in
`controllers.sides.<side>.dircon` in `/api/status`. No handshake keys or encrypted
frame bodies are included in this diagnostic status.

## Test

Wake both Plays and keep i3nuc's BLE adapters attached. With the Zwift PC's BLE
adapter unplugged, open **Controls → Search** and look for the two virtual Plays.
Check each independently, then test navigation, swapped shift/steer buttons and
haptics. Discovery, TCP connection, native handshake and in-game button use are
separate milestones; success at one does not establish the next.

If Controls does not list them, inspect the TCP counters. Zero requests suggests
Zwift did not initiate the GATT discovery path. Requests followed by a failed or
absent native handshake point to identification/protocol negotiation. This test
keeps the native profiles unchanged to distinguish transport support from the
separate Ride-emulation fallback.

## FC82 discovery probe

After neither original nor Play-style names resulted in a Controls entry, the
standalone `examples/dircon_fc82_probe.py` tests the alternative FC82 identity:

- Instance: `KICKR BIKE PRO 0056._wahoo-fitness-tnp._tcp`
- Port: 36875 (36867 is already the main bridge's passthrough listener)
- TXT: `ble-service-uuids=FC82`, `mac-address=50-50-25-6C-66-9C`,
  `serial-number=244700181`
- GATT: FC82 with the existing Zwift RX/ASYNC/TX characteristic UUIDs, plus
  Device Information and Battery services.

This is only a discovery/handshake identification probe. It accepts discovery,
reads and subscriptions but explicitly rejects writes, including handshakes. It
does not forward buttons, emit measurements or control the trainer. A controller
appearing in the picker is the first milestone; a subsequent pairing failure is
expected until the relevant protocol is implemented. Request logs contain only
metadata and the first eight bytes of RideOn headers, never trailing keys.

On i3nuc it runs as a temporary user unit `ftms56-fc82-probe.service`, independently
of the bridge and native Play proxy. Inspect with
`journalctl --user -u ftms56-fc82-probe`; stop with
`systemctl --user stop ftms56-fc82-probe`. It is not installed for startup at boot.
The deployed script is retained in
`~/.local/share/ftms56/deployments/20261209-fc82-probe/`.

## FC82 gateway (experimental)

`python -m ftms56.ride_dircon` replaces the discovery-only probe on port 36875.
It advertises the same KICKR BIKE PRO 0056/FC82 identity, replies to the observed
`RideOn 02 04` with `RideOn 02 00`, answers device-information/configuration/battery
requests, and emits Ride `0x23` keypad frames. The synthetic device information
claims only user-input capabilities, not trainer power. Protocol facts are from
[GameControllerForZwift's protocol documentation](https://github.com/VoltageSolutions/GameControllerForZwift/blob/main/docs/how-it-works/zwift-protocol.md)
and its button-reference document; implementation is independent.

When Zwift completes the handshake and subscribes, the gateway connects locally
to both native Play endpoints on 36873/36874, completing their separate encrypted
sessions. It consumes the processed Play states, so existing swapping, shift
pulse/repeat timing, speculative local shifts and local shift buzz remain in the
Play worker. Disconnecting Zwift closes both local sessions. Dropping one native
link releases only that side's inputs, while the other continues and the dropped
link retries. No old button state is replayed on reconnection. Read-only discovery
probes cannot take ownership from the subscribed controller client.

Native fields 2–5 map to left navigation/right action buttons, field 6 to LS1/RS1,
field 7 to the corresponding power button, and field 8 to the left/right analog
paddle (steering and braking). This first gateway targets the tested field-6 Play
layout. Unknown native fields have no asserted Ride equivalent. Local shift
haptics are retained; Zwift-originated Ride haptic commands are not yet translated,
so the connection buzz and other host feedback are not promised. Battery reporting
currently represents the virtual endpoint at 100%, not an aggregate of both Plays.

`deploy/ftms56-ride.service` runs the optional gateway with a status file at
`~/.local/state/ftms56/ride-status.json`. The existing GUI's virtual Play links
represent the gateway's local sessions when using this mode. For actual Zwift
TCP/handshake state use this file or `journalctl --user -u ftms56-ride`. A GUI
integration is still pending. Stop the old discovery probe before starting this
service; they use the same port and advertisement. The trainer and sensor streams
remain separate endpoints.


Brake capture and mapper correction (December 9, 2026): the tutorial exposed
that the old swap mapper interpreted the absolute field-8 magnitude as steering.
Holding brakes produced left wire 200 (+100) and right wire 199 (-100), with
field 9 unchanged at zero. The mapper now uses the side-specific steering sign
and preserves the opposite, braking direction. Brake also releases a latched
shift and takes precedence over synthetic steering from the small button.
Regression tests cover both directions, release, and the resulting FC82 analog
frame. Real Zwift tutorial braking remains to be confirmed after deployment.

## Combined trainer and controls experiment (December 9, 2026)

The gateway now has two selectable modes in the web GUI's **KICKR BIKE PRO**
card: controls only, or trainer/power/heart rate/Play controls together. The mode
is stored in `~/.config/ftms56/ride-gateway.json`; the gateway polls that file and
applies changes only with no connected host. The GUI uses the fresh gateway
status file and blocks changes during an active connection.

Combined mode adds Cycling Power, FTMS and Heart Rate to the FC82 endpoint on
port 36875. A local DIRCON backend connects to the existing trainer bridge, so
power-source selection, HR/RR bytes, trainer failover, ERG, grade translation and
circumference shifting retain their existing implementations. Standard service
reads, subscriptions and writes are forwarded. The legacy Zwift service is not
listed again: its characteristic UUIDs overlap FC82. Trainer SET opcode 0x04 and
trainer GET objects are routed to the trainer backend; controller identity and
configuration requests remain local. Backend loss closes the corresponding host
connection instead of leaving a falsely healthy trainer connection.

The combined identity is experimental: it uses the existing trainer protocol
version 512 with trainer and input capability entries. Controller-only mode
retains the previously tested version 515 identity. Whether Zwift accepts both
roles under the combined identity still requires the user's pairing and ride
check; the backend and unit tests cannot establish this.

Installed on i3nuc with combined mode selected. Live TCP discovery returned
FC82, Device Information, Battery, Cycling Power, FTMS and Heart Rate, and a
handshake/read probe received real Cycling Power, Indoor Bike Data and H10
measurements. Evidence is retained under
`.local/deployments/i3nuc-20261209-combined/`. The GUI HTML and settings API were
verified live; browser attachment failed because the desktop integration requires
a network policy, so rendered layout was not verified.

For the Zwift trial, select KICKR BIKE PRO 0056 for power, cadence, resistance,
heart rate and controls. Select Sterzo afterward for steering if desired: the
previous controller-only test showed BIKE PRO selecting itself for steering and
Sterzo needing reselection. Existing trainer/sensor advertisements remain available
as fallbacks. The earlier controller-only tutorial test was subsequently confirmed
by the user, including braking after the sign correction.

First combined test: the user confirmed power, cadence and heart rate, with all
roles selected under BIKE PRO. Neither Play's buttons worked. Gateway status
showed both native Play sources connected and input frames emitted, while Zwift
logged `Failed to decode Zp_DevInfo message` / `DO 0 failed to decode` immediately
after the successful RideOn handshake. The combined branch incorrectly used the
legacy trainer's flat DevInfo response. FC82 requires the additional field-1
DeviceInformation wrapper, as in the working controls-only implementation.
Corrected that wrapper while retaining version 512 and both capability entries;
six gateway tests pass. Actual decoder acceptance and button operation still
need the subsequent live test. Failure logs retained in the combined deployment
folder (`zwift-no-buttons.txt`, `identity-failure-gateway.txt`).

Further live checks: merely nesting the original combined DevInfo, then restoring
its metadata sizes and version 515, still produced a decoder failure. Restoring
the *exact* working controller identity (name, version and input-only capability)
allowed DevInfo decoding and input/battery configuration. The individual cause
of the combined identity rejection has not been isolated. That diagnostic mode
therefore had the known controller identity plus the additional standard trainer
and sensor services. Re-pairing Controls can be necessary after Zwift changes the
component classification; automatic reconnection did not restore ZP User Input.

The accepted 2.3 identity makes Zwift send SET opcode 0x3f. Added an independent
translation using wire definitions from
`doudar/swiftcontrol/prop_public/lib/protocol/zp.pb.dart`: envelope field 2 is the
message ID, field 4 holds simulation parameters (power 2, signed wind/grade 4/5,
ratio 7, CW 8, bike/rider mass 10/11, CRR 12). Supported values are translated into
legacy 0x04 and validated by the existing bridge. Reply 0x40 carries status and
message ID; success is sent only after the backend accepts the translated write.
Unknown objects/parameters receive NOT_SUPPORTED rather than fabricated success.
Protocol acceptance does not imply a physical trainer write has finished.

Nine focused tests pass, including the captured initial SET, preserving signed zigzag grade values
across both protocol versions, ERG/SIM transition, correlated acknowledgements and
unsupported-object rejection over real TCP. Live combined buttons and virtual
shifting remain under test. Gateway restarts also exposed a shutdown timeout with
active sessions; systemd recovered it, but graceful shutdown needs follow-up.

Latest installed combined identity: protocol 515, the accepted short `Zwift Ride`
name and identity fields, with trainer capability (1,209) and input capability
(2,1). Zwift decoded both successfully. The earlier failure cannot yet be
attributed solely to capability bits versus the longer device name. The input-only
diagnostic identity allowed buttons after Controls reselection but caused Zwift's
trainer-does-not-support-virtual-shifting warning; the dual-capability correction
is installed for the next user check.

User confirmed buttons now work. After modern SET translation, live logs show
Zwift receiving successful replies and successive virtual ratios 3.99, 4.2399,
4.54, 4.84, 5.14. The latest bridge snapshot held gear 24 / ratio 5.4899 and a
trainer-acknowledged circumference 2956.1 mm. Grade 1.58% matched the bridge's
trainer grade after correcting the initial mistaken int32 interpretation: both
new and old grade/wind fields are zigzag signed values and must pass unchanged.
Captured 0x136 represents +155 (1.55%), covered by regression test. Trainer
EBrake parameter 14 remains explicitly unsupported (Zwift sent a zero reset);
no claim of physical brake resistance is made. 516 tests passed, one optional
MCP module skipped. Final confirmation that the virtual-shifting warning stays
away is still pending.

Per-shift warning follow-up: user still saw the unsupported-trainer popup after
re-pairing, despite ratios being applied. Changed only trainer capability 209 to
20 (the working vKICKR value); with the accepted short identity, DevInfo still
decodes. This narrows the earlier decoder failure away from capability 20 alone.
No claim yet that this capability change resolves the popup.

A subsequent initial SET bundled grade, ratio and EBrake=0. Our strict parameter
filter rejected the entire update. Neutral EBrake=0 is now accepted as already
satisfied (this bridge never engages a trainer brake); nonzero brake still gets
NOT_SUPPORTED. Bundled grade and ratio reach the trainer, and a brake-off-only
SET gets a successful correlated reply without a spurious backend write.
Ten focused tests pass, including both captured brake-off forms. Live popup
confirmation remains necessary; this was a real rejected request, but not yet
proved to be the cause of the popup.

Fresh Zwift restart with only BIKE PRO selected still produced the per-shift
warning. This rules out treating it solely as stale pairing state. Corrected
combined RideOn negotiation from 2.0 to 2.3, matching its DevInfo and supported
modern SET handling; controller-only retains its tested 2.0 handshake. Ten
focused tests pass. Zwift reconnects and accepts the matching-version session;
warning outcome still pending.

Reference evidence: MattW2/KickrShiftKey's public DIRCON capture (retained locally)
contains a physical KICKR BIKE SHIFT GET(0): nested DevInfo, four firmware bytes,
12-byte name `KICKR BIKE S`, 15-byte serial, protocol 514, capabilities (1,36) and
(2,0), with no manufacturer/product/UID fields. Handshake response is 02 02.
This reinforces using bounded identity fields and consistent trainer versions;
it does not establish the capability mask required for host-driven shifting.
Reference serial remains only in the original capture, never in emitted identity.

Another fresh Zwift restart retained the per-shift warning after version matching.
Latest identity experiment removes Zwift Ride manufacturer/product/UID fields
from combined mode and changes only its internal device name to `vKICKR BIKE`
(11 bytes). It keeps protocol 2.3, trainer capability 20 and input capability 1;
controller-only identity is unchanged. Rationale: declaring the combined bridge
to be the specific Zwift Ride controller may select a controller-specific support
check, whereas the physical BIKE capture omits these optional product fields.
This remains a hypothesis, not an established cause.

Ten focused tests pass. Zwift accepted the new bridge identity, requested input
configuration and battery, and exchanged grade/ratio SETs successfully. The user
then unpaired/exited; whether the popup is removed needs the next UI check.
Evidence: combined deployment `zwift-bridge-identity.txt`.

**User-confirmed working combined configuration:** after the internal identity
became `vKICKR BIKE` and the Zwift Ride manufacturer/product/UID fields were
removed, the user reported "works". This followed explicit tests of the recurring
unsupported-virtual-shifting warning. Pairing name remains KICKR BIKE PRO 0056;
power, cadence, HR, trainer control and Play inputs share its DIRCON endpoint.
Keep the accepted short bridge identity, protocol 2.3 handshake/DevInfo, trainer
capability 20 and input capability 1. The specific effect of name versus optional
product fields was not isolated, so do not attribute the warning to one field
alone. Retained live snapshot: `confirmed-working-status.json` in the combined
deployment evidence directory. This is interactive validation, not an endurance
test; nonzero trainer EBrake and graceful active-session shutdown remain open.
