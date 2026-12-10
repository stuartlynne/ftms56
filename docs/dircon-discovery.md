# DIRCON discovery with several virtual devices

## BIKE PRO delay observed on 2026-12-09

Zwift on Vulcan discovered vKICKR5_54BD and STERZO, but repeatedly omitted
KICKR BIKE PRO 0056. The BIKE PRO server and its Avahi publisher were running;
local Avahi browsing returned its complete TXT records. Zwift logged
`CreateWFTNPDevice called with no TXT attributes` for BIKE PRO, vPolarH10 and
vPower2Max during this scan.

A bounded tcpdump capture on i3nuc's eno1 showed:

* Vulcan queried `_wahoo-fitness-tnp._tcp.local` roughly once per second.
* Avahi combined eight virtual device advertisements into a large response.
  One response carried 1,391 DNS payload bytes, including BIKE PRO's PTR name
  at the end, but not its SRV/TXT records.
* The BIKE PRO SRV/TXT followed about 40 ms later in a separate 197-byte DNS
  payload. The records were being transmitted, not absent from Avahi.
* Terminating **only the BIKE PRO avahi-publish-service child** let the existing
  gateway supervisor republish it. Neither the gateway nor the main bridge or
  physical BLE workers were restarted.
* A fresh 320-byte DNS announcement contained BIKE PRO's TXT, PTR, SRV and host
  addresses together. At the corresponding second, Zwift logged all four
  recognized services (1818, 1826, 180D and FC82) and advertised BIKE PRO to its
  device manager.

The capture clock was 16:36:16 and the corresponding Zwift log clock 15:36:16.
Raw diagnostic captures are retained locally under `.local/mdns-20261209/`.

This supports a Zwift discovery parsing/cache problem with aggregated or split
mDNS replies. It does **not** establish a particular receive-buffer limit or
prove where records are lost. vPolarH10 and vPower2Max details were already in
the large first packet, so the split alone does not explain every omission.
Sender-side checksum-offload annotations in tcpdump are not evidence of bad
packets on the wire.

Refreshing the advertisement recovered BIKE PRO in this run; it is not a
permanent fix. A robust compatibility change should deliver a complete, small
record set per device, while retaining Avahi's name conflict handling and
normal service lifecycle. Avoid periodic withdrawals of live devices and avoid
restarting BlueZ or the bridge to refresh discovery, especially with Moxy
connected. Verify any fix with a fresh Zwift scan while all sensor endpoints
remain advertised, including vPolarH10 and vPower2Max.

## Separate-packet trial

`experiments/mdns_single_device.py` is a bounded diagnostic sender, not a
replacement mDNS service. It reads Avahi's current IPv4 DIRCON records for one
explicit address/interface before each round, and sends each device's PTR,
SRV, TXT and A records in its own packet. Avahi continues its normal replies.
The supplemental packets do not set cache-flush bits or withdraw services.

On i3nuc the eight payloads were 335–396 bytes. An independent dnspython decoder
validated the encoded records; an eno1 capture confirmed separate packets with
the correct source address/port, TTL 255, and approximately 50 ms spacing.
Zwift logged vPolarH10 as recognized at 15:48:17 after the trial began. The rider
reported that discovery seemed much better during the live test. Repeat cold
starts are still needed before calling the discovery issue permanently fixed.
Trainer, Power2Max and Polar links remained connected during this change.

The live trial was started at about 16:48 on 2026-12-09 as the transient user
unit `ftms56-mdns-trial`, with a 600-second duration and no persistent enablement:

```sh
python3 experiments/mdns_single_device.py \
  --address 192.168.40.207 --interface eno1 --duration 600
```

It uses only the standard library and `avahi-browse`. The packet capture is
`.local/mdns-20261209/single-device-capture.txt`. This experiment covers IPv4
only; it does not implement query handling, IPv6, or a production publishing
lifecycle. It stops sending if discovery fails rather than repeating an old
snapshot indefinitely.
