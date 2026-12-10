# ftms56

An experimental Linux bridge that adds Zwift virtual shifting to a Wahoo KICKR5. It connects to
the trainer over Bluetooth LE or Wahoo Direct Connect and presents a shifting-capable
trainer to Zwift over the local network.

An independent [coach application](docs/coach-app.md) now provides a separate
web GUI for coach registration, combined client-code copying and live connection status. Run it with
`python3 -m ftms56.coach` and open `http://localhost:36868`. Encrypted trainer telemetry, offline replay and CSV download are implemented;
FIT export and explicit workout boundaries remain planned. The bridge GUI now includes a **Remote coach
connections** section: paste one `coach_code-client_code` per coach. Install
`.[remote]` for encrypted trainer data and five-second heartbeats. A standalone test
client also runs with `python3 -m ftms56.remote_client`; see the coach setup guide.

Optional [read-only MCP services](docs/mcp.md) expose client live data and coach
recordings to agents and scripts. They run independently at `/_mcp` on loopback
ports 36869 (client) and 36870 (coach), or over stdio. Install the `mcp` extra in a
separate virtual environment.

```text
Zwift + Play/Click/Ride controllers
                 |
          Direct Connect / TCP
                 |
               ftms56
                 |
      Bluetooth LE or Direct Connect
                 |
             Wahoo KICKR5
```

Zwift sends an absolute virtual gear ratio and simulation grade. The bridge applies
gearing using Wahoo's wheel-circumference command and forwards the simulation grade
separately. Power and cadence come from the trainer. Controllers pair with Zwift.

The KICKR5 has been tested with both upstream connections. Four short races have
been completed using the Direct Connect upstream. BLE has passed a short pedalling
and shifting test; longer rides and other trainer models remain to be validated.

## Requirements and dependencies

- Linux and Python **3.11 or newer**.
- `avahi-daemon` and `avahi-utils` for trainer discovery and advertising.
- For BLE: BlueZ, a working Bluetooth adapter, and access to the system Bluetooth service.

| Use | Python runtime dependencies |
| --- | --- |
| Direct Connect upstream | Standard library only |
| BLE upstream | Optional `bleak` extra, which installs `dbus-fast` on Linux |
| Development tests | `pytest` |

The TCP server and GUI use the standard library. BLE runs in a helper process so
its asynchronous I/O is isolated from the TCP selector loop. Installing builds the
package with setuptools; setuptools is a build dependency, not an application library.

On Debian/Ubuntu:

```sh
sudo apt install python3 python3-venv avahi-daemon avahi-utils
# For Bluetooth LE:
sudo apt install bluez
```

## Install

From this checkout, run the installer as your normal user, **without sudo**:

```sh
python3 install.py
# Or include optional BLE support:
python3 install.py --ble
```

It creates an isolated virtual environment and command:

| Item | Default location |
| --- | --- |
| Application environment | `~/.local/share/ftms56/venv` |
| Command | `~/.local/bin/ftms56` |
| Configuration | `~/.config/ftms56/config.json` |
| Optional systemd user service | `~/.config/systemd/user/ftms56.service` |

The installer respects `XDG_DATA_HOME` and `XDG_CONFIG_HOME`. `--prefix`, `--bin-dir`
and `--config` allow other locations. Add `~/.local/bin` to your PATH or use the
full command path below. Installation alone does not start a trainer connection.

### Find your trainer

```sh
# Trainers advertising Direct Connect:
~/.local/bin/ftms56 discover

# BLE trainers; requires installation with --ble:
~/.local/bin/ftms56 ble-discover --timeout 8
```

Use the address from the appropriate discovery command. The BLE address can differ
from the MAC in the trainer's network advertisement.

### Configure and run

Initialize a Direct Connect configuration, replacing the trainer address:

```sh
python3 install.py --trainer 192.168.1.100 --physical-ratio 3.0588235294117645
```

Or initialize a BLE configuration, replacing the Bluetooth address:

```sh
python3 install.py --ble-trainer AA:BB:CC:DD:EE:FF --physical-ratio 3.0588235294117645
```

**The example ratio is 52/17. Set it to your actual chainring teeth divided by
rear sprocket teeth, then leave the bike in that gear.** The installer uses the
same ratio as the circumference reference, with a 2.0 m reference circumference.
Without an explicit ratio, the installer's default is 50/16 = 3.125.

Device options initialize a new configuration. **Existing configuration files are
preserved on reinstall**, including when device options are supplied again. Edit
the JSON file to change an existing installation. If no trainer was specified,
the installer writes `config.json.example` instead; configure it before running.

Validate and start:

```sh
~/.local/bin/ftms56 run --config ~/.config/ftms56/config.json --check-config
~/.local/bin/ftms56 run --config ~/.config/ftms56/config.json
```

`--check-config` validates without connecting. With `--config`, run settings come
from the file; only `--check-config` and `--log-level` may be added. Complete
examples are in [deploy/config-tcp.example.json](deploy/config-tcp.example.json)
and [deploy/config-ble.example.json](deploy/config-ble.example.json).

### Optional systemd service

After configuring the trainer:

```sh
# Install, enable and start the user service:
python3 install.py --systemd --start

systemctl --user status ftms56
journalctl --user -u ftms56 -f
```

`--systemd` alone installs the service without starting it. It runs under your
normal account, supporting the same BlueZ permissions as the interactive command.
The installer preserves custom service units and updates its own generated unit.
Stop a foreground instance before starting the service; the default ports are shared.

```sh
systemctl --user stop ftms56
systemctl --user restart ftms56   # after editing configuration or upgrading
systemctl --user disable --now ftms56
```

User services normally run with your login session. To run before login and after
logout, an administrator can enable lingering:

```sh
sudo loginctl enable-linger "$USER"
```

### Upgrade or remove

Re-run the installer from the updated checkout using the same installation paths.
It preserves your configuration and installs BLE dependencies automatically when
an existing configuration uses BLE. Restart the service to load the new version.

To remove a default installation, first disable/stop the user service, then remove
the command symlink, installation directory and generated service file. Keep or
remove `~/.config/ftms56` as desired, then run `systemctl --user daemon-reload`.

### Manual virtual environment installation

The installer is optional:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
# For BLE instead:
.venv/bin/python -m pip install '.[ble]'
.venv/bin/ftms56 --help
```

## Pair with Zwift

1. Run ftms56 and open `http://localhost:36865/`, or the host's LAN address on port 36865.
2. Wait for the upstream trainer to show **Connected** and the bridge to show **Trainer ready**.
3. Select **ftms56 vKICKR6** in Zwift for power, cadence and resistance. This is the
   bridge's default shifting-profile name, even when the physical trainer is a KICKR5.
4. Pair Play/Click/Ride controllers with Zwift and enable virtual shifting.
5. Set Trainer Difficulty in Zwift as desired. The GUI **Circumference scale** slider tunes effective gearing (50–150%, default 100%).

The physical trainer may also appear directly in Zwift. Select the bridge's entry.
A native Direct Connect connection accepts only one app at a time; the bridge owns
that connection when using TCP upstream. Discovery caching may require reselecting
the bridge or restarting Zwift after an identity/name change.

The GUI shows each connection, measured power/cadence, received and accepted grades,
requested/confirmed circumference, and an inferred gear range and shift style.
Gear labels are estimates; the actual received ratio always controls the load.
Mixed Terrain, Flat, All-Rounder and Climbing are supported by the display mapping.

### Primary and standby trainer connections

The **Trainer connection** panel lists DIRCON and BLE separately. Tick the primary
and click **Use selected connection**; DIRCON is the default. Disconnect Zwift
before changing the primary or using **Find trainers**. A saved explicit choice
survives restarts when running with `--config`.

When exactly one endpoint of the other transport is discovered, it is connected
as a hot standby. Startup with a JSON configuration performs an initial discovery;
the GUI also offers discovery. The standby must report the same Device Information
serial as the primary before it can supply data or receive control commands. If
several possible standby endpoints are found, configure the backup explicitly.
Discovery excludes this bridge's own advertisements.

Both links stay connected and subscribed. If the primary closes or stops supplying
measurements, the bridge forwards fresh backup measurements without closing the
Zwift connection. Once the primary supplies stable data again, it switches back.
The GUI shows both links, measured notification rates, data age, and the current
telemetry/control sources. A lower-rate BLE stream is forwarded at its actual
rate; the bridge does not manufacture extra power samples. The KICKR tested here
provided 10 Hz DIRCON and approximately 1 Hz BLE notifications.

Only the active control link requests FTMS control and writes trainer settings.
Handover reapplies the last confirmed circumference and load setting. Reconnecting
a standby does not reset the trainer circumference. Ambiguous non-idempotent
commands are not automatically retried. If both links fail, the bridge cannot
supply fresh power or guarantee control; normal reconnect behavior still applies.

JSON configurations retain backup addresses and the verified `trainer_serial`,
allowing startup through the backup when the primary is unavailable. The first
verification requires the primary, unless a known `trainer_serial` was configured.
With individual command-line settings, discovered backup choices last only for
that run. BLE support requires the optional BLE dependencies.

### External BLE power meters

In **Power source**, turn the cranks to wake the meter, click **Find power meters**,
then select its checkbox and **Use selected power source**. Discovery searches
for the standard [Bluetooth Cycling Power service](https://www.bluetooth.com/specifications/specs/cycling-power-service/)
(0x1818). Connection validates the Cycling Power Measurement notification
characteristic (0x2A63), so an FTMS service is not required. Supported Cycling Power
Feature and Sensor Location characteristics are read when present. Meter control
points, calibration and zero-offset writes are not used.

By default, the external-meter spike filter rejects readings of 800 W or more
unless an accepted reading within the previous 2.5 seconds is no more than
200 W lower. It adds no delay and does not repeat or interpolate readings.
The GUI reports the rejected count. Set `power_spike_filter` to `false` in the
JSON configuration to disable this heuristic. See [power filtering](docs/power-filter.md)
for limitations and raw diagnostic records.

One external meter can remain connected alongside the trainer. Choose either one
as primary; the other is hot standby. Missing, disconnected or stale primary power
causes fallback to fresh standby power, followed by return after stable primary
measurements resume. The GUI shows both watt readings, sample ages, active source
and fallback state. Source changes are logged; raw meter packets and selected
source metadata are retained in an enabled packet trace. Configuration choices
are saved with `--config`. Disconnect Zwift before scanning; applying a known power
source can be done live without re-pairing.

Meter watts replace power consistently in FTMS Indoor Bike Data, Cycling Power
Measurement and Zwift's proprietary riding-data feed. Meter updates retain their
actual rate; intermediate trainer packets carry trainer speed/cadence without
substituting trainer watts while the meter is selected. Trainer average power,
energy and force/torque fields are omitted when they cannot describe the selected
meter reading. Raw instantaneous watts are not adjusted for drivetrain loss.
Cadence, speed, resistance, simulation, gearing and ERG control remain with the
trainer. This does not add ERG power matching to the external meter.

The advertised device is still the virtual trainer. Using external watts through
the bridge does not advertise the power meter's identity or attest a race's
power-source requirements; direct meter pairing remains a separate Zwift option.

Optional JSON fields: `power_meter_address`, `power_meter_name`,
`power_meter_adapter` (otherwise the trainer's BLE adapter), and
`power_primary` (`"meter"` or `"trainer"`, default `"trainer"`). Selecting trainer
power retains the configured meter as standby. The normal BLE dependencies are
sufficient; no new runtime Python dependencies are added.

| Default TCP port | Purpose |
| --- | --- |
| 36865 | GUI, `/api/status`, `/healthz` |
| 36866 | Shifting trainer profile |
| 36867 | Optional pass-through profile |

The installer hides the pass-through advertisement. Set `hide_kickr5` to `false`
to advertise it for comparison. Only one profile can be active at a time, with up
to four clients sharing it. The listeners bind to the local network by default;
configure `bind` and the ports in JSON if needed.

## Configuration notes

- **Upstream:** set exactly one of `trainer_host` or `ble_address`. BLE optionally
  takes `ble_adapter` (default `hci0`) and `ble_connect_timeout` (default 35 seconds).
  On Linux, `ble_adapter` and `power_meter_adapter` also accept the radio's
  Bluetooth address. Prefer that address when several dongles are installed;
  the bridge resolves its current `hci` name for each scan/connection attempt.
  Keep trainer/meter connections on the physical Play central adapter, separate
  from the two adapters providing virtual Plays.
  For a TCP primary, add `backup_ble_address`; for a BLE primary, add
  `backup_trainer_host` and optionally `backup_trainer_port` (default 36866).
  These must refer to the same physical trainer; serial verification enforces it.
- **Physical drivetrain:** enter **Chainring (teeth)** and **Rear cog (teeth)** in
  the GUI and click **Apply gearing**. Use the gears actually engaged (for example,
  52/17), and update the rear count if you shift the real cassette or fit a fixed
  Cog. Changes apply live; JSON configurations save them across restarts. The
  `chainring_teeth` and `rear_cog_teeth` fields derive both `physical_ratio` and
  `shift_baseline_ratio`. Existing ratio-only configurations still work; the GUI
  leaves tooth counts blank until supplied rather than guessing them.
- **Gearing:** the installed circumference mode uses
  `circumference = shift_baseline_circumference × Zwift ratio / shift_baseline_ratio`.
  Set `physical_ratio` and `shift_baseline_ratio` to the actual drivetrain ratio.
- **Reference circumference:** `shift_baseline_circumference` is in metres. The
  installer uses 2.0. On normal stop/disconnect the bridge restores this configured
  value. It does not reliably retrieve the original trainer setting, and abrupt
  connection loss cannot guarantee restoration. Set your usual size in Wahoo's app
  when returning to a different setup.
- **Circumference scale:** the GUI multiplies the calculated circumference by 50–150%.
  At 100% the calibrated gearing is unchanged; lower values reduce effective gearing,
  higher values increase it. Changes apply live in circumference mode and reset to
  100% on service restart. Disconnect restores the unscaled baseline. If a gear
  exceeds Wahoo's circumference limit, the last valid size is retained and the GUI
  reports the error. Pass-through, ERG, grade and measured watts are unchanged.
- **Legacy slope adjustment:** `zwift_difficulty` and `trainer_difficulty` both
  default to 50, passing received grade through unchanged. Keep them equal to let
  Zwift control Trainer Difficulty directly; the GUI no longer adjusts them.
- **Alternative load method:** `shift_mode: "grade"` selects the earlier equivalent-grade
  model. It additionally uses `circumference` and `trainer_mass_kg`; see the protocol notes.
- **Names:** `shifting_name` overrides the displayed name. `shifting_id` supplies a
  fresh bridge identity for pairing experiments.
- **Diagnostics:** set `trace` to a JSONL filename to capture raw traffic. Relative
  paths resolve beside the configuration file. Traces can grow quickly; recording
  is off by default. Service messages go to the journal.

All configuration keys are the fields of `Config` in [ftms56/bridge.py](ftms56/bridge.py).
Unknown keys are rejected. Direct command-line settings remain available with
`ftms56 run --help`; these retain the original grade-mode defaults, so use the
installer's JSON configuration for the circumference setup described here.

## Development and references

```sh
python3 -m pip install pytest
python3 -m pytest -q
```

- [Protocol and source references](docs/protocol.md)
- [Validation and ride results](docs/validation.md)
- [Gear-ratio CSV](docs/zwift-gear-ratios.csv) and [preset mappings](docs/zwift-gear-mappings.csv)
- [Archived planning/working README](README-plan.md)

MIT licensed. Reference-project provenance and interoperability findings are
recorded in the protocol notes.


## Experimental Zwift Play proxy

This Linux prototype exposes separate `vPlay Left` and `vPlay Right` BLE devices
for the original Play 1.3.1 profile. Both sides have paired with Zwift, and
steering/shift swapping, repeat controls and local feedback have been exercised
in rider tests. The implementation remains experimental; see the dated
[validation notes](docs/validation.md) for tested hosts and remaining limitations.

On desktop Linux, automatic Bluetooth MIDI activity can interfere with GATT
setup and trigger unexpected pairing prompts. See the trace-backed
[Bluetooth MIDI troubleshooting note](docs/bluez-midi.md) for the targeted
BlueZ/WirePlumber workaround and rollback instructions.

For the separate USB packet-ordering failure observed on zbook5, see the
[experimental btusb module test](docs/btusb-kernel-test.md). This is a
kernel-specific diagnostic workaround, not part of the normal installer.

There are **four independent state machines**: virtual left/right and physical
left/right. Each virtual device advertises, accepts its own encrypted handshake,
and sends idle/neutral data even if its hardware is absent or disabled. Either
virtual device can be used alone. Hardware reconnects do not reset virtual keys
or connections; Zwift disconnects do not stop physical links.

On Linux, continuous Play discovery runs in a dedicated subprocess, separate
from the process owning the physical `BleakClient` connections. Following the
`trainer_dashboard` pattern, discovery renews its scan every eight seconds and
streams advertisements over a pipe. Each record retains the actual BlueZ device
path; the connection worker reconstructs a `BLEDevice` to avoid an implicit MAC
lookup scan. Trainer and power-meter workers already scan then connect in their
own processes and do not share this continuous scanner.

A failed or stalled discovery child is restarted independently, preserving
established controller sessions. The child exits when the proxy closes its input
pipe; a heartbeat and scan-cycle watchdog catch stuck workers. A removed BlueZ
device object waits for a fresh advertisement rather than repeatedly using a
stale path. The GUI shows discovery process, scan-cycle and advertisement counts.
Process isolation is intended to reduce scanner/client contention; it does not
guarantee recovery from radio or BlueZ faults affecting the entire adapter.

Install the extra dependency with `python3 -m pip install '.[play]'` (or use the
installed bridge venv's Python). Set `play_proxy_config` in the bridge JSON to a
separate configuration file shaped as follows:

```json
{
  "central_adapter": "AA:BB:CC:DD:EE:01",
  "left": {"physical": "AA:BB:CC:DD:EE:02", "adapter": "AA:BB:CC:DD:EE:03"},
  "right": {"physical": "AA:BB:CC:DD:EE:04", "adapter": "AA:BB:CC:DD:EE:05"},
  "hardware_enabled": false,
  "swap": false,
  "shift_field": 6,
  "threshold": 30,
  "release_threshold": 20
}
```

Use actual addresses: one central radio for physical links and two distinct
peripheral radios for the virtual devices. **Start virtual Plays** starts the
worker and both virtual advertisements. **Enable physical Plays** starts the two
independent hardware managers. While enabled, they keep their links open and
retry dropped or failed connections. **Disable physical Plays** disconnects only
the hardware; virtual devices remain available. The GUI toggle applies to the
current worker; restart uses `hardware_enabled` from the configuration.

There are no pairing leases, inactivity disconnects, sleep timers or pair-wide
retention rules in this diagnostic phase. Legacy `lease_seconds` and
`grace_seconds` keys are ignored. BLE connection/GATT operation failures still
have bounded attempts and immediate retries; they never expire a healthy link.
Keep the physical controllers charged during testing.

The GUI displays all four states, separate handshake status, packet counters,
physical input, mapped controls and recent transitions. **Retry left/right pairing** affects only
that virtual side and protects an active session. **Stop proxy** stops all four
links. Actual physical battery data is retained in the virtual profile; before a
real reading is available the standard battery characteristic returns 0, while
the GUI shows unknown. The additional characteristic 6 remains an opaque cached
read/forwarded write channel whose behavior needs further testing.

Keep swapping off for the initial test. Confirm shift field and steering sign
from labelled physical button presses before enabling **Swap steering and
shifting**. Changing mapping requires the virtual clients to disconnect. Without
hardware, game commands/haptics are discarded and counted, never queued for
replay. Physical loss or disable sends neutral button state, preserving Zwift's
virtual connection and session counter.

With swapping enabled, each large steering paddle operates that side's shift
button; the original small shift button steers toward that side. Braking,
navigation, logo/action buttons and unknown fields retain their original bytes.
A paddle presses at `threshold` (default 30) and releases at `release_threshold`
(default two-thirds of the press threshold, or 20). The gap prevents analog
jitter from causing repeated presses. With **Shift repeat: Off (single shift)** (the default), each paddle press sends
one immediate 50 ms shift pulse, followed by release even if the paddle remains
held. Incoming held reports cannot re-press it; release the physical paddle before
a fresh press. An earlier physical release ends the pulse immediately. Select
**5–9/sec** to repeat these pulses while a mapped paddle stays held.
**Extra delay before repeat** adds 50, 75, 100, 125, 250, 375, 425, 500 or 750 ms (default 100) to the first
repeat interval only, giving time to release for a single shift. For example,
6/sec with 500 ms extra delay gives presses at approximately 0, 667, 833, 1000 ms.
Try 500 ms extra if short taps are producing unwanted repeats; the first shift
remains immediate, and fast repeated manual taps are still accepted.
Subsequent repeats use the selected rate. Releasing the paddle stops the timer. Both paddles held together
suspend synthetic repeats and preserve held states for the SRAM front shift;
Zwift's acceptance of the pulse timing and this gesture needs ride testing.
Other button and brake fields are preserved. Release both paddles before changing
the rate or delay; both selectors can be changed while Zwift is connected. Each value applies
to the current worker; `repeat_rate` in the Play JSON sets the startup rate
(0 for Off, or an integer 5–9), and `repeat_delay_ms` sets the startup extra
delay (50, 75, 100, 125, 250, 375, 425, 500 or 750). Off sends a single pulse and ignores the extra delay. Mapping changes
reset the per-side held state. The GUI checkbox applies to the current worker;
set `swap` in the Play JSON to choose its startup default.

**Max auto-shifts** limits a held paddle to 2, 3, 4 or 5 total taps, including
the initial shift (default 5). Release and press again for a fresh allowance.
This applies to the bridge's 5–9/sec repeat mode; Off sends one shift. The
two-paddle SRAM chord retains native Zwift held-button behavior. Change it live with paddles
released; `max_auto_shifts` in the Play JSON sets the startup preference.

**Single-press window** replaces the earlier repeat-undo experiment. Choose Off,
500, 600, 700, 750, 800, 900 or 1000 ms. The first shift is immediate and committed.
Before the selected whole-press duration, automatic repeats affect the trainer
provisionally (when local shifts are enabled), but are withheld from Zwift.
Release before the boundary discards every provisional repeat, restoring the
trainer to the first shift without sending opposite taps to Zwift. Holding past
the boundary commits the accumulated repeats; later release never undoes them.
The committed queue sends 50 ms presses separated by at least 50 ms released
state, globally serialized across both virtual Plays. Other buttons and braking
continue to pass through. A disconnect/reset clears the queue; an already held
paddle must be released before it can start a fresh sequence. Native two-paddle
SRAM chords bypass classification. Off retains immediate forwarding of repeats.

The setting applies live with both paddles released and the queue empty.
`single_press_ms` sets its startup value (default 0/Off). The obsolete
`repeat_undo_ms` configuration key is accepted but ignored. The initial ride-test
setting is 750 ms; this classifies the controller-reported hold, not physical
finger timing. Queue timing and the classification boundary need ride testing.

The two large shift displays show the bridge's requested trainer gear (including provisional changes) and
Zwift's returned ratio independently. Gear labels are inferred from the detected
range/style; ambiguous estimates show `?`. Arrows last about half a second.
A compact status endpoint refreshes these displays about every 50 ms, subject to
browser/network scheduling. It does not observe Zwift's rendered screen.

**Start button test** resets response statistics and records raw received button
fields with receipt/decode timestamps, mapped inputs, outgoing shift edges,
returned ratios, trainer write queues/acknowledgements and control changes to
`~/.local/state/ftms56/shift-tests/shift-test-*.jsonl`. **Stop recording** closes
the file; it survives service restarts. Use a new recording for each A/B run.
Mean and population standard deviation use only unambiguous one-to-one matches
of outgoing shifts to returned ratios, independent of local prediction being
enabled. Coalesced, unmatched, ambiguous and expired events are counted separately.
Trainer acknowledgements do not measure physical resistance response. Button
receipt timestamps cannot measure finger-to-controller delay without an external
reference. Traces contain both original small-button states and analogue paddle
values, allowing tests of both controls without changing the mapping.

**Paddle press/release thresholds** can be applied live to both Plays. Press is
an integer 1–100; release is an integer 0 to press minus one. Fully release both
paddles before applying. These adjust magnitude detection, not repeat timing.
The current 3/1 calibration is a starting point; higher thresholds can recognise
larger release/repress dips but need testing for false shifts. Fast release
still overrides the configured release threshold with press minus one; turn it
off to compare explicit threshold pairs. GUI values last until proxy restart;
`threshold` and `release_threshold` in the Play JSON set startup values.
The trace records applied magnitude thresholds alongside every mapped sample.

**Fast release** (default off) releases the mapped shift as soon as paddle
magnitude falls below the press threshold. With the current 3/1 calibration,
off presses at 3 and releases at 1; on still presses at 3 but releases at 2.
This changes the magnitude threshold, not repeat timing or controller firmware.
Release both paddles before toggling; it applies live to both sides without
reconnecting. The GUI shows the effective thresholds. Like the repeat controls,
it applies to the current worker; set `fast_release` in the Play JSON for a
startup preference. Control requests and applied changes are journaled for A/B
comparison. A narrower threshold gap may also admit more jitter.

**Apply Play shifts locally (experimental)** is enabled by default and can be
switched off live. On each shift press actually published to the virtual Play,
the bridge predicts the next ratio and queues a KICKR circumference write without
waiting for Zwift. It uses the same press stream as the selected repeat/delay
settings, so it adds no separate repeat timer. With Off, each physical press creates just one pulse and one prediction.
A matching returned ratio confirms the prediction without another circumference
write, including the known small ratio encoding difference. A differing ratio
or confirmation timeout still restores the actual Zwift state.

Zwift's received ratio is still authoritative. The circumference calculation is
`baseline circumference × ratio / baseline drivetrain ratio × scale`.
A prediction uses a known ratio table provisionally; it never replaces Zwift's
reported gear in the GUI. Matching confirmations retire pending shifts without
rewinding newer predictions. A different ratio corrects the trainer; an
unconfirmed prediction expires after 750 ms, restores the last Zwift ratio and
briefly suspends prediction. Ambiguous ranges/styles, gear limits, simultaneous
paddle gestures, reversals with pending shifts, disconnected sessions and ERG
fall back to Zwift. Individual SRAM rear shifts can be predicted once the style
is identified; the two-paddle front-shift gesture is left to Zwift.

The GUI shows authoritative and provisional ratios, pending shifts, forwarded
presses, predictions, confirmations, corrections/timeouts, trainer writes queued
and acknowledged, and the latest trainer/Zwift confirmation delays. Forwarded
means handed to BlueZ for notification, not proof of reception by Zwift. Trainer
queued counts can exceed acknowledgements when newer targets replace unsent
writes. Timing is measured from the proxy's outgoing press, not the physical
button contact. These readings let a ride establish whether prediction actually
beats Zwift's reply and improves shift feel. The prediction switch applies to
the current bridge process and defaults on again after a bridge restart.

**Local shift buzz** sends immediate physical Play feedback when a local shift
queues a new trainer circumference. It uses a stronger waveform than the
captured Zwift shift confirmation. Only a matching recent confirmation on that
side is suppressed; the long connection buzz, gear-limit feedback and unknown
commands pass through. Provisional shifts can buzz even if later discarded.
The checkbox applies live; `local_shift_haptics` in the Play JSON sets the
startup preference (default false). This requires local shifting to be enabled.
Waveform amplitude and sample count are documented in [protocol.md](docs/protocol.md);
the physical buzz duration has not been measured.

The [controller proxy plan and evidence](docs/controller-proxy-plan.md) includes
protocol references and outstanding validation. `controllers-discover` remains a
passive diagnostic unless `--inspect` is explicitly requested.

BLE heart-rate straps can be selected in the GUI's **Heart rate monitor** section.
The bridge supplies bpm through FTMS and original bpm/RR packets through a Heart
Rate service on its DIRCON endpoint. The read-only MCP companion exposes separate
HRM and power-meter event streams for dashboards, without another BLE connection.
See [HRM setup, Zwift test and dashboard integration](docs/heart-rate.md).

Configured sensors also get independent DIRCON advertisements: `vPowerMeter`
(port 36871) and `vHRM` (36872), with configurable names. These serve original
sensor measurements alongside the combined trainer, using the same BLE links.

An experimental [native Play DIRCON transport](docs/play-dircon.md) offers separate
left/right TCP endpoints using the existing Play protocol. Zwift did not list
these native endpoints as controls in our tests. The FC82 gateway in the same
guide translates their inputs into **KICKR BIKE PRO 0056**, which Zwift accepted.
Its combined mode provides power, cadence, heart rate, resistance, virtual
shifting and Play controls through one DIRCON device. The GUI selects controls
only or combined mode when the gateway is configured. This has passed interactive
ride testing; sustained reliability remains to be tested. BLE remains the default
virtual-controller transport for existing configurations.

Moxy 5 sensors can be selected under **Moxy muscle oxygen**. The separate `vMoxy`
DIRCON endpoint (port 36877) preserves original SmO₂/tHb packets for dashboards.
See [Moxy and Polar dashboard feeds](docs/moxy.md) for UUIDs, packet layout and
validation limits. Live Moxy measurements and concurrent Polar HR/RR delivery
have been verified; extended ride reliability remains to be tested.

### Client web GUI and virtual device visibility

The light-themed GUI separates Overview, Devices, Shifting, Coaching and
Diagnostics into keyboard-accessible tabs. Under Devices, choose one trainer
advertisement (vKICKR5, vKICKR6 or composed KICKR BIKE PRO), and switch separate
power, HRM, Moxy, Sterzo and native Play DIRCON advertisements on or off.
Applications must disconnect before applying a new selection. Reopen their
pairing search afterward; cached device entries may persist in applications.

Visibility choices are shared by the bridge and gateway processes through
`~/.config/ftms56/virtual-devices.json`. Existing installations retain their
advertisements until the first selection is saved. Hiding an advertisement does
not disconnect physical sensors or remove internal TCP listeners used by the
composed device; these controls are discovery preferences, not access controls.
Native Play BLE proxy controls remain on the Shifting tab. Unconfigured or
unavailable devices cannot be made available merely by enabling an advertisement.
