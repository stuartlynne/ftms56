# Bluetooth MIDI interference during Play connection setup

On the Kubuntu test hosts, paired `btmon` captures showed automatic BLE MIDI
traffic during virtual Play service discovery. An unrelated MIDI read returned
`Insufficient Encryption`, followed by SMP pairing and a user-confirmation
request. The unattended test timed out before the Play key exchange.

There are two MIDI components to consider: BlueZ's MIDI client plugin and the
PipeWire MIDI monitor loaded by WirePlumber. Disabling either one alone on our
bridge host left MIDI probing in the trace. Disabling both allowed the same
Linux client to complete the Play handshake. This is a targeted workaround for
the observed interference, not a claim that every connection failure has this
cause. Capture evidence before applying it to another host.

## Applied workaround on zbook5

The systemd drop-in `/etc/systemd/system/bluetooth.service.d/90-ftms56-no-midi.conf`
contains:

```ini
[Service]
ExecStart=
ExecStart=/usr/libexec/bluetooth/bluetoothd --noplugin=midi
```

Use the executable and existing options from `systemctl cat bluetooth.service`
on the target distribution; this exact path was verified on zbook5.

The user configuration
`~/.config/wireplumber/wireplumber.conf.d/90-ftms56-no-midi.conf` contains:

```ini
wireplumber.profiles = {
  main = {
    monitor.bluez-midi = disabled
  }
}
```

Apply during a break in trainer/controller use: restart the user's WirePlumber
service, reload systemd, restart Bluetooth, then restart ftms56. Bluetooth
restart disconnects existing Bluetooth links. The workaround disables Bluetooth
MIDI on the bridge host; the separate Bluetooth audio monitor remains enabled.
No changes were applied to zbook2's MIDI configuration.

## Rollback

Remove only the two files above, run `sudo systemctl daemon-reload`, restart
`wireplumber` with `systemctl --user restart wireplumber`, and restart Bluetooth
and ftms56 during a break in use. Both files were newly created for this test;
no existing custom configuration was overwritten.

The installer does not apply this workaround automatically. Detailed results
and validation limits are recorded in [validation.md](validation.md).

References:

- [WirePlumber Bluetooth and MIDI configuration](https://pipewire.pages.freedesktop.org/wireplumber/daemon/configuration/bluetooth.html)
- [BlueZ 5.79 MIDI client implementation](https://github.com/bluez/bluez/blob/5.79/profiles/midi/midi.c)
