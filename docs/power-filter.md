# External-meter spikes and signed power

## Signed decoding correction, 2026-12-09

The retained Power2Max stream contained `0000ffff`: zero flags followed by signed
int16 power of **-1 W**. The bridge decoded this correctly, but dashboard's
`ble/power.py` used an unsigned two-byte read and plotted **65535 W**. This
explains the approximately 60000 W graph scale observed during the test.
No positive readings above 800 W occurred in the 881 retained power packets
examined at that point. The evidence is saved locally in
`.local/mdns-20261209/power-spike-events.json`.

The dashboard checkout at
`/home/sl/work25/trainer_dashboard/trainer_dashboard` has a narrow signed-int16
correction in `ble/power.py`, plus `tests/test_power_signed.py`. Its existing
DIRCON edits were preserved. The signed regression and all 16 DIRCON tests
passed. A running dashboard process needs restarting to load the correction;
already plotted/archived bogus values are not rewritten.

## Optional spike heuristic

`power_spike_filter` is a boolean JSON bridge setting, default `true`. It applies
to the external Cycling Power meter, not trainer power:

* Values below 800 W pass immediately, including valid signed negatives.
* Values at or above 800 W need an accepted sample within 2.5 seconds and may
  rise by at most 200 W from that sample. This is a per-sample step, not W/s.
* Rejected values do not update the baseline or keep the power source fresh.
  A sequence of bad high values cannot validate itself.
* Reconnection clears the baseline. After a gap or a rejected high plateau,
  a below-800 W sample is needed to establish a new baseline.
* Accepted packets remain byte-for-byte original, including optional fields.
  Rejected packets are omitted from vPowerMeter DIRCON, meter selection and
  normal `power_meter` events. Nothing is interpolated or delayed.
* Normal stale-source handling may temporarily select trainer fallback.
  The separate vPowerMeter endpoint never substitutes trainer watts.

This user-requested heuristic can reject a genuine abrupt sprint or initial
pairing while already above 800 W. Disable it for unfiltered measurements or
when evaluating such efforts. It is not an assertion about physiological limits.

Status adds `spike_filter`, `rejected_samples` and `last_rejected` to the meter.
Raw rejected packets remain in the local MCP sensor event ring as
`source=power_meter_rejected`, with `values.accepted=false` and
`values.reason=high_power_without_ramp`. These are diagnostic events, not live
power samples. Enabled packet tracing also records `power-meter-rejected`.
The signed dashboard decoding fix is necessary independently of this filter;
negative power values are deliberately not concealed to compensate for an
unsigned consumer.
