# Remote coaching bridge: design notes

Discussion through 2026-12-08. This is a proposed extension, not implemented
functionality or a claim of compatibility with particular coaching software.

## Purpose

Collect an athlete's trainer, power meter, HRM, Moxy and VO2 Master measurements
once, upload them automatically, and make them available to a coach for both
archive review and live sessions alongside video calls. Avoid the manual
Garmin/Strava export and download workflow.

The coach's receiver is a long-running service. Archiving is always available;
live display and output to third-party coaching software are optional consumers
of the same stream. The coaching software and its platform are not yet known;
Windows is the working assumption.

## Components

- Client collector: timestamp and identify each sensor stream, record locally,
  and upload with sequence numbers and acknowledged retry after outages.
- Coach receiver: authorize clients, assemble workouts, retain original samples,
  and export per-athlete/session FIT and CSV files.
- Live outputs: a basic dashboard plus adapters for supported software APIs or
  BLE protocols. Preserve source identity, units and freshness; delayed archive
  backfill must not be presented as a current measurement.

Keep trainer watts and external-meter watts separately even when one is selected
for presentation. Preserve multiple sensor identities and placement information.
Define workout start/stop separately from sensor connection; automatic detection
can be optional. FIT developer fields can retain measurements without suitable
standard fields, but importing applications may not display them.

## Network and authorization

Initial candidate: authenticated WSS through a named Cloudflare Tunnel to the
coach's Linux receiver. The receiver performs authentication; a cloud-hosted
Worker or separate cloud database is not required for this arrangement.

The coach creates an athlete and a short-lived, random 10-digit enrollment code.
The client enters the coach's hostname and code once. Redemption issues a strong
random per-bridge credential; the code is single-use, expires, and has bounded
attempts. Authenticate before the WebSocket upgrade and bind uploads to the
server-side athlete identity. The coach can revoke credentials and re-enroll
devices. Support reconnect, heartbeat, deduplication and local buffering.

## BLE integration choices

1. Test read-only collection alongside the training app through Windows' existing
   adapter. Shared subscriptions and application behavior require actual tests;
   leave trainer control with the training application.
2. Where a proxy is needed, test a programmable Nordic USB radio running its own
   firmware, communicating with the bridge over USB. Windows apps receive normal
   BLE services through their existing adapter. A single combined peripheral
   with multiple services may suffice; otherwise investigate multiple identities.
3. Software-only virtual BLE is acceptable only without a custom Windows kernel
   driver. The examined Windows VHCI project requires one and is therefore not
   a deployment candidate under the agreed constraint.

A Windows service is desirable, but BLE permissions and session behavior must be
tested. An automatically started per-user background process is an alternative.
Linux/Pi appliances are also possible at either end. Do not require customers to
enable test signing or disable Windows security features.

The nRF52840 Dongle (PCA10059) is a prototype candidate, not yet validated for our
multi-identity workload. Start with a virtual HRM and cycling-power sensor,
simultaneous Windows reception, and independent reconnect testing. Nordic's
multi-identity example demonstrates the mechanism on listed development kits;
it is not proof of this dongle's complete sensor-emulation implementation.

## Protocol boundaries and open questions

- FTMS can carry heart rate, but not the full Moxy/respiratory streams. Use Heart
  Rate, Cycling Power and the applicable vendor protocols as separate inputs.
- Request the VO2 Master SDK and confirm the exact device generations. A public
  Moxy BLE decoder provides a starting reference, not validated support here.
- Normal Windows/BlueZ GATT APIs communicate through Bluetooth. Client/server
  terminology does not provide an IP address/port or transparent GATT-over-TCP.
- Linux Bumble plus the existing `hci_vhci` driver can expose software devices
  locally. That does not inject devices into Windows across a network.
- DIRCON already provides a network route for compatible applications such as
  Zwift. Other software must explicitly support that or another network API.
- Determine whether the coaching software accepts multiple services under one
  identity, multiple same-type sensors, and several athletes simultaneously.
  Initially selecting one athlete for BLE output avoids assuming such support.

## References

- [Cloudflare WebSockets](https://developers.cloudflare.com/network/websockets/)
- [Cloudflare Tunnel](https://developers.cloudflare.com/tunnel/)
- [FIT developer fields](https://developer.garmin.com/fit/cookbook/developer-data)
- [VO2 Master manual, SDK contact on page 87](https://vo2master.com/wp-content/uploads/20250819_ManualV1.0.9.pdf)
- [Moxy decoder reference](https://github.com/dvmarinoff/Auuki/blob/master/src/ble/moxy/moxy.js)
- [Nordic multiple identities example](https://nrfconnectdocs.nordicsemi.com/ncs/latest/nrf/samples/bluetooth/peripheral_with_multiple_identities/README.html)
- [Windows GATT client](https://learn.microsoft.com/en-us/windows/apps/develop/devices-sensors/gatt-client)
- [Windows VHCI research](https://github.com/dlech/windows-vhci-driver)
- [Bumble Linux virtual controllers](https://google.github.io/bumble/platforms/linux.html#using-vhci)
