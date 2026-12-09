# Zwift Play steering/shifting swap

Research and prototype implementation: 2026-11-03. An opt-in proxy now exists;
its real controller/game handshake and button mapping are not yet validated.

## Current design: four independent links (2026-11-03)

The user superseded the coupled lifecycle below. Virtual left/right and physical
left/right each have their own state machine, task, encrypted session and counter.
Virtual profiles register without physical inspection and answer Zwift handshakes
locally, with idle/neutral notifications while no physical input is available.
The two devices are independent to Zwift; one active device is a valid ready
state, not an incomplete pair. Physical transport/session failures do not restart
a virtual session, and a game disconnect does not restart physical sessions.

The GUI now explicitly enables/disables the physical side. Enabled means keep
connecting/reconnecting indefinitely; disabled means disconnect only physical
links. No sleep decisions, pairing deadlines, reconnect grace or pair-wide
retention rules remain. The older lifecycle descriptions and test history below
are historical, not current requirements. Revisit battery management only after
reliable connection behavior is understood.

## Requested behavior

Connect the user's physical Play controllers and expose two separate virtual
Play devices to Zwift: one left and one right. This is the user's selected design
(2026-11-03); a merged Ride-style controller is outside the requested scope. Exchange steering and shifting on each side, preserving the
other buttons, braking, press/release behavior, battery reporting and feedback.
Zwift continues to decide virtual ratios, gear range, shift style and hold-repeat.
The bridge must not independently change trainer ratios in response to these
buttons: that would duplicate shifting when Zwift processes the virtual button.

## Confirmed on the user's hardware

A bounded BLE identification scan on zbook2 found both controllers. Standard
Device Information and Battery reads returned firmware **1.3.1**, hardware **B.0**
and **14% battery** on both. Manufacturer company is `0x094A`, with device IDs
`0x02` for right and `0x03` for left. Addresses and detailed evidence remain in
`~/.local/state/ftms56/play-inspection-2026-11-03.json` on zbook2.

The proprietary service is `00000001-19ca-4651-86e5-fa29dcdd09d1`. These properties
were read from the physical devices, rather than inferred from trainer support:

| Characteristic prefix, same UUID suffix | Observed properties | Role |
| --- | --- | --- |
| `00000002` | Notify | Asynchronous controller traffic |
| `00000003` | Write without response | Host commands / handshake |
| `00000004` | Read, Indicate | Synchronous responses / handshake |
| `00000006` | Read, Write, Write without response, Indicate | Additional channel; preserve until identified |

Both also expose Device Information `0x180A`, Battery `0x180F` / level `0x2A19`,
and the standard GATT service. No button initialization, writes, notifications,
firmware updates or advertising were performed during identification. The right
controller's disconnect exceeded the original two-second wait; a subsequent
BlueZ `Connected` property read confirmed **false for both devices**.

The running trainer service was left active. Its current HTTP status showed
ready with zero Zwift clients when checked. The laptop has one hci0 controller;
BlueZ reports support for peripheral advertising and five advertising instances.
That does not establish two independent peripheral identities or successful
central/peripheral concurrency with all existing sensor links.

## Protocol evidence and firmware distinctions

[MAKINOLO's Play protocol write-up](https://www.makinolo.com/blog/2023/10/08/connecting-to-zwift-play-controllers/)
describes the original application-level encryption and decoded button layout.
[ajchellew/zwiftplay](https://github.com/ajchellew/zwiftplay) has controller and
peripheral-emulator examples. The local QZ checkout supplies another reference
schema at `src/devices/zwifthubbike/Zwift hub.proto`. These are protocol references;
do not copy unlicensed or GPL implementation code into this MIT project.

Original encrypted sessions use a RideOn-prefixed P-256 ECDH exchange, HKDF-SHA256
and AES-CCM with a message counter. A modifying encrypted proxy needs independent
sessions on its physical and virtual sides. Relaying an encrypted frame and
flipping a byte will fail its authentication tag. Some current reference clients
also attempt alternative initialization; plaintext operation on this hardware
has not been tested and must not be presumed.

The decoded button message starts with `0x07` and protobuf fields:
side (1), navigation/action buttons (2–5), shift (6 on our tested Plays),
logo/power (7), and signed steering/braking (8). Field 9 remains unknown.
The December 9, 2026 brake capture corrected the earlier assumption that field 9
carried braking: field 8 is zigzag encoded, with left braking +100 (wire 200)
and right braking -100 (wire 199). Steering has the opposite sign on each side.
Buttons are active-low. Preserve braking through the swap mapper; only the
steering direction should generate a shift. Check actual field meanings on
BOTH physical sides with labelled captures rather than relying on all historic
decoders agreeing about fields 6 and 7 or the analog interpretation.

This target is **not Click V2**. Its daily unlock behavior should not be imported
as a requirement for these controllers. Newer Play 2.0.1 firmware links both halves
through one connection, according to [Zwift's release notes](https://forums.zwift.com/t/zwift-play-firmware-release-notes/607977).
The current [BikeControl constants](https://github.com/OpenBikeControl/bikecontrol/blob/main/lib/bluetooth/devices/zwift/constants.dart)
identify a linked Play advertisement as `0x0E`, and its
[firmware-2 handler](https://github.com/OpenBikeControl/bikecontrol/blob/main/lib/bluetooth/devices/zwift/zwift_play_fw2.dart)
uses its Ride-family parser. That is a separate codec, not an excuse to update the
user's firmware or apply `0x07` assumptions to every controller.

## Virtual transport decision

Keep the current trainer/control and external power paths independent. Add a
separate controller worker with BLE clients for the physical pair, a button-state
mapper, and a game-facing transport. [Bleak](https://bleak.readthedocs.io/en/latest/)
provides the client side, not a peripheral server. Linux peripheral emulation
requires [BlueZ GATT](https://bluez.readthedocs.io/en/latest/gatt-api/) and
[advertising](https://bluez.readthedocs.io/en/latest/advertising-api/) support, or an
appropriate peripheral library. Put that asynchronous work outside the trainer's
selector loop, following the existing helper-process architecture.

The selected game-facing transport is **two independent emulated BLE Play
controllers**, preserving the original 1.3.1 profile. This avoids translation to
Ride button layouts or dropping functionality while merging two state streams.

Each virtual side exports its own complete observed service layout, manufacturer
side identifier, stable BLE identity, battery state, subscriptions and handshake.
Keep the left/right manufacturer distinction (`0x03` / `0x02`) and test virtual
names such as `vPlay Left` / `vPlay Right` with Zwift before finalizing discovery.

```text
physical left  → BLE client → left remapper  → virtual left BLE server  → Zwift
physical right → BLE client → right remapper → virtual right BLE server → Zwift
```

Prefer forwarding each authenticated plaintext packet unchanged, modifying only
the steering/shift state fields. Retain unknown protobuf fields byte-for-byte
rather than rebuilding a reduced packet that discards them. Relay game commands
and haptic feedback to the matching physical side. Reproduce reads, notifications,
indications and properties of the additional characteristic 6, as observed and
validated, instead of silently excluding it. Battery values must be the actual
per-side values. Never claim an unknown channel works until exercised.

There are four independently keyed application sessions: physical-left,
virtual-left, physical-right and virtual-right. Counters/keys are not shared
between sides or reused after a fresh handshake. A modification must be
re-authenticated under the relevant virtual session; raw encrypted passthrough
cannot implement this swap.

### BLE identity and adapter assignment

The laptop was rechecked after the user's two-device decision: it currently has
one adapter, hci0. Its five supported advertising instances do **not** establish
five independent GATT devices. BlueZ's normal advertising API is registered
against an adapter and does not provide a per-advertisement address selector.
Use two separate adapters as the initial implementation path, one virtual identity
per adapter, rather than relying on two names advertised from one address.

The existing whiskey USB adapter also reports advertising support. If moved to
the laptop and exposed as a second BlueZ controller, it is a candidate for the
second virtual side; peripheral operation still needs an actual connection test.
No adapter address changes, radio resets or peripheral advertisements were
performed in these read-only checks.

Initial mixed-role topology was tested on 2026-11-03. The built-in hci0 adapter
rejected the connectable test advertisement with Invalid Parameters (0x0d) during
the existing workload; this is not proof that it cannot advertise in every
configuration. The added TP-Link UB500 (USB 2357:0604, RTL8761BU firmware) registered
and broadcast the test identity on hci1. A characteristic read has not yet been
verified. Temporary applications and advertisements were released afterward.

Updated topology to test, using the user's spare dongles:

- Built-in laptop adapter: physical controller and existing sensor connections.
- First USB BLE adapter: virtual left.
- Second USB BLE adapter: virtual right, with an address distinct from the first.
- Existing trainer/power connection adapter bindings remain explicit and unchanged.

The second newer UB500 was subsequently detected by the kernel as hci2, but it
reported the **same factory Bluetooth address** as the first UB500. BlueZ logged
`Bluetooth address for index 2 match index 1` and did not expose it as an adapter.
It cannot be assigned as the other virtual side through the current BlueZ path.
The user was asked to replace only that second dongle with the KINIVO or older
TP-Link, retaining the first UB500. This is an observed identity collision, not a
failure to plug in the device. No address override or firmware patch was applied.

Concurrent central/peripheral operation and capacity with the trainer/power meter
must be verified. If mixed roles are unreliable, dedicate a central adapter and
two peripheral adapters. Persist adapter assignments by hardware identity where
possible so USB enumeration does not silently exchange left and right.

Combined Play/Ride emulation and controller-over-DIRCON are deferred alternatives,
not automatic fallbacks that would change the selected two-device behavior.

For encrypted Play emulation, use a maintained cryptographic library in an
optional controller extra; do not implement AES/ECDH primitives in Python.

## Button remapping

Decode the steering/shift states on each physical side, apply the swap, and
patch those fields in that side's original Play message. Preserve the remaining
packet and its routing to the corresponding virtual side:

| Physical input | Virtual control presented to Zwift |
| --- | --- |
| Left steering paddle | Original left shifting button |
| Right steering paddle | Original right shifting button |
| Left small shifting button | Left steering |
| Right small shifting button | Right steering |
| Braking, logo and remaining buttons | Original function |

Use a measured steering threshold with a lower release threshold to prevent
analog drift from creating shifts. Forward held/released states; do not turn
every repeated controller frame into another synthetic press. Let Zwift own
repeat behavior and simultaneous-button/front-shift semantics. Keep each side's
state independent. On a physical-side drop, neutralize only that side immediately so no steering or shifting remains held; the other virtual side can
continue operating. Clear old state on reconnect; never replay a stale held shift.

## Connection and sleep sequencing

Track each virtual controller's actual connection, subscriptions and handshake
independently to identify that side's game session. Each physical side has its own
pairing lease and reconnect grace, so connecting left does not retain an unused
right controller indefinitely, or vice versa. A trainer TCP connection, HTTP GUI
visit, advertisement or button silence is not evidence that Zwift is using the controller.

1. **Waiting for wake:** scan for the configured pair. A new wake/discovery event
   permits an attempt to connect, identify and initialize the physical device(s).
   Do not reconnect every nearby controller merely because its name matches.
2. **Waiting for Zwift:** establish the virtual advertisement after initialization.
   Hold physical links for a bounded pairing window (initial experiment: 120 s,
   configurable). An uncompleted virtual handshake cannot renew that lease forever.
3. **Active:** while Zwift is genuinely connected, subscribed and handshaken, keep
   physical links alive even if no buttons are pressed. Handle protocol keepalives
   independently from button activity. Forward feedback/auxiliary messages where
   understood; do not silently convert commands on unknown channels.
4. **Reconnect grace:** on virtual disconnect or loss of subscriptions, emit a
   neutral state where possible and allow a short reconnect interval (initial
   experiment: 15 s). A normal game reconnect can reclaim the pair during it.
5. **Released:** if pairing/grace expires, stop virtual advertising and physical
   keepalives and disconnect the physical controllers. They can then follow their
   own sleep timer; we do not send an undocumented power-off/reset command.
6. **Re-arm:** suppress reacquisition of the same remaining advertisements until
   there is a genuine absent-then-present wake cycle or the user explicitly arms
   another pairing attempt. Absence needs actual scan coverage; a gap caused by
   our own scanner duty cycle does not prove that a controller powered off.

The last rule prevents a connect → idle timeout → immediate reconnect loop that
would drain batteries forever. The times above are proposed test values, not
measurements of controller firmware behavior. Show each physical link, virtual
link, pairing/grace deadline and re-arm status in the GUI. Offer Disable/Release
and explicit Re-arm actions; default the experimental feature off until verified.

## Read-only identification command

From this checkout (with the BLE extra installed):

```sh
python -m ftms56 controllers-discover --timeout 8
python -m ftms56 controllers-discover --timeout 8 --inspect --output .local/play-inventory.json
```

Discovery records manufacturer bytes and distinguishes right/left/linked Play
from trainers and Click/Ride devices. Inspection only reads standard identity
and battery values, releases its connections, and skips a controller already
connected to this host. If more than two Play advertisers are found, use
`--address` to choose the one to inspect. The new command is staged in the laptop
source checkout; it does not require restarting its running trainer service:

```sh
PYTHONPATH=/home/sl/work26/ftms56/ftms56 \
  /home/sl/.local/share/ftms56/venv/bin/python -m ftms56 controllers-discover --inspect
```

The read-only `controllers-adapters` command also lists BlueZ capabilities and
kernel radios that BlueZ has not exposed. Optional `--left-adapter` and
`--right-adapter` arguments validate two powered, GATT/advertising-capable adapters
with distinct hardware addresses and free advertising slots. Passing that check
does not prove actual GATT connection/notification operation; the result states
that a connection test is still required.

## Implementation and validation order

1. Identification: completed on both physical 1.3.1 units. Eight diagnostic tests
   passed, covering generation filtering, standard-only reads, cleanup,
   existing-connection avoidance and CLI output.
2. Capture authenticated button states for both controllers, labelling neutral,
   shift press/hold/release, steering each way, braking and simultaneous actions.
   Validate mapping and release/hysteresis with recorded fixtures.
3. Establish TWO virtual Play controllers in Zwift with unmodified behavior first,
   using distinct BLE adapters/identities. Prove independent discovery, handshake,
   every button, braking, continuous idle operation, characteristic 6 behavior and
   per-side battery/feedback handling before enabling any remapping.
4. Enable only the steering/shifting swap. Check normal and SRAM-style shifting,
   sustained holds, repeated clicks, braking and both-side combinations in a ride.
5. Verify the user's newly connected charging cables during tests, and repeat the
   eventual sleep test unplugged: charging can change LED/sleep behavior. Exercise
   startup before/after Zwift, pairing cancellation, return to pairing,
   game exit, physical power loss, radio loss and bridge restart. Verify that
   released controllers sleep and stay asleep without automatic reacquisition.

Research and live GATT identification do not establish a working game-facing
proxy. Transport pairing, button mapping and the sleep timing remain hardware
validation gates.

### Replacement adapter verified (2026-11-03)

The replacement is a Broadcom BCM20702A0 (USB 0a5c:21e8), address
5C:F3:70:A5:AB:1F. BlueZ exposes all three adapters. Planned assignments are
built-in Intel A4:C4:94:C6:64:79 for physical devices, UB500
E8:48:B8:C8:20:00 for virtual left, and Broadcom 5C:F3:70:A5:AB:1F for virtual
right. Persist assignments by address rather than hci enumeration.

Both USB adapters simultaneously registered temporary non-Zwift GATT applications
and connectable advertisements, ftms56L and ftms56R. Whiskey observed both over
the air, with weak signals around -94 dBm. Local and external characteristic
reads timed out. Direct privileged D-Bus calls returned the expected left/right
values, validating the application callbacks but not Bluetooth transport. Actual
GATT reads, notifications and Play handshakes remain unverified. No further
adapter replacement is requested. Temporary applications were removed; all three
adapters reported zero active advertisements and the trainer remained ready.

Follow-up from vulcan (Windows 11, in the same room) completed individual
Bluetooth characteristic reads on both USB radios, with much stronger signals
than whiskey. Connection/discovery retries remain inconsistent. A final scan
found only Broadcom and completed five reads from it; simultaneous two-radio
connections, notifications, indications and Play handshake remain unverified.
See docs/validation.md for the Windows setup and observed errors.

## Prototype implementation (2026-11-03)

`play_protocol.py` independently implements P-256 ECDH, HKDF-SHA256 (legacy empty
info, device-public-key then host-public-key salt), AES-256-CCM with four-byte
authentication tags and the public-key substitution needed for separate sessions.
Counter bytes remain opaque and are preserved per forwarded frame. No keys are
persisted or logged. New host handshakes create fresh ephemeral keys. Unknown
plaintext messages pass unchanged; only the explicitly enabled button mapper
changes fields 7/8 (field 6 is configurable pending actual identification).
Unknown protobuf fields retain their original bytes, ordering and multiplicity.
The display parser cannot interrupt unmodified forwarding on unknown wire types.

`play_proxy.py` is an independent asyncio worker. It binds by adapter address,
uses the central radio for physical links, reproduces the observed proprietary,
DIS and Battery services on distinct USB radios, subscribes to physical traffic,
forwards host writes and battery updates, and relays characteristic 6 without
interpreting its contents. Its additional channel behavior, all feedback and
indications still require exercise in Zwift. Firmware other than the identified
1.3.1 is refused. The adapter/device configuration lives outside the repository.

Startup pairing leases, disconnect grace, new-wake/re-arm gating, per-side
cleanup and explicit release are implemented. Physical loss disconnects the
matching virtual client and discards the session and last pressed state. Swapping
is off in the laptop configuration, cannot be changed with a virtual client
connected, and is not persisted by the GUI. `play_process.py` supervises the
worker without BLE work in the trainer selector loop; dead/stale worker state
cannot appear ready. Controller setup failures leave trainer operation intact.

GUI controls and status are deployed on zbook2. The source/install now includes
optional `[play]` dependencies. The worker initially reports both sides waiting
for physical advertisements; no claim of successful real Play handshakes,
button capture, game pairing or ride validation is made from unit tests.

## First Zwift test and connection recovery (2026-11-03)

The user successfully paired the virtual right, rode, and verified a button.
Live status confirmed the physical link, virtual link, handshake and subscription;
68 button packets had passed with zero authentication errors at inspection. Left
had expired its independent initial lease and stopped advertising. That explains
its absence at inspection, but does not establish every earlier discovery failure.
The TP-Link's kernel advertising errors remain a separate observation.

`play_lifecycle.py` now defines a per-side virtual state machine: offline,
advertising, pairing, active, recovering, sleeping. Repeated host traffic does not
reset its 45-second handshake/subscription deadline. A failed pairing resets only
that side's virtual session and advertisement; its physical link/GATT application
and the other side remain in place. Active sessions reject advertisement/retry
resets. Late disconnect events cannot undo a deliberate sleep transition.

Physical connection/profile setup is serialized across Play halves on the central
radio. Both sides receive a fresh full initial window when the second becomes
available. Any active, subscribed game connection keeps the missing partner
available and re-arms an expired half. When no active game session remains, the
finite reconnect grace applies, preserving the original sleep behavior.

The GUI adds Retry left/right pairing, explicit virtual state/age and recent
per-side transitions. Re-arm operates on missing halves; it does not reset an
active session. Transition/error messages also go to the service journal without
session keys. A clean explicit stop no longer appears as a worker error.

## Independent endpoint implementation

`Endpoint` provides independently generated P-256 keys and a local transmit
counter for each of the four links. Physical managers initiate their own RideOn
exchange on connection; virtual managers answer Zwift without waiting for
hardware. Authenticated plaintext is forwarded/re-encrypted only when its target
session is available. No host commands/haptics are stored for replay. A physical
loss/disable emits neutral state to its virtual device without resetting the
virtual key or counter. Late physical callbacks carry a generation identifier so
old notifications cannot contaminate a new hardware session.

Virtual GATT profiles use the verified 1.3.1 characteristic layout with an explicit
virtual identity. Standard reads use local values and actual battery data when
known. The unknown characteristic 6 is a cached raw channel; full behavior remains
unverified. Separate virtual tasks contain individual registration/radio faults;
the scanner is another task so its failure cannot remove either virtual device.
Hardware state machines are disabled/connecting/discovering/handshaking/active/
reconnecting. BLE connection starts share a central-radio lock, without tying the
lifetimes of the two devices together.

### TP-Link manufacturer confirmation of duplicate addresses

[TP-Link's MAC-address knowledge base](https://community.tp-link.com/en/home/forum/topic/713450)
confirms UB500/UB5A V1 units can share an address; their generic MAC changer is
not applicable and support assistance is advised. UB500/UB5A V2 and UB500 Plus V1
are listed as using unique addresses. Our earlier same-address pair and BlueZ
rejection match this documented behavior. The exact printed hardware revisions
still need physical inspection. Identical models are not inherently incompatible
with Linux; independent adapter identities are required. Peripheral operation
under Linux remains a separate validation question for any replacement pair.

### Steering/shift mapper prepared after two-sided Zwift test

The user confirmed both virtual Plays paired in Zwift and their controls worked
in-game with passthrough mapping. The subsequent mapper update adds independent
paddle hysteresis per side: press at 30, release at 20 by default, configurable
through `threshold` and `release_threshold`. The original small shift input maps
to full steering toward its own side. Unknown protobuf fields, braking and other
buttons retain their original byte slices. Held state remains held across input
frames, leaving repetition and SRAM front-shift behavior to Zwift. Physical link
loss/disable, virtual handshake neutralization and mapping changes reset the
mapper; a mapping change remains blocked while a virtual client is connected.

The GUI now shows physical input and mapped controls separately. The switch is
still opt-in, with `swap` defining the worker's startup default. Actual labelled
button testing, a swap-enabled game test and ride validation remain outstanding;
unit tests cannot establish the physical identity of field 7 or paddle feel.

### Labelled hardware correction

The 2026-11-03 left-controller capture establishes that the small shoulder/shift
button is field **6**, while field 7 remained released. This agrees with QZ's
`controllerNotification.h` decoder and contradicts the older `.proto`/write-up
labels quoted above. Use field 6 for this tested Play 1.3.1 configuration; field
7 remains configurable for explicit legacy layouts, not the default. Measured
light left-paddle presses decoded to -4 through -16, so zbook5 now uses press 3,
release 1. Previous field-7 and 30/20 game-test failure must not be treated as a
successful remap. Corrected in-game behavior still requires the next user test.
