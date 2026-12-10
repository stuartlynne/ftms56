"""Moxy 5 live data, from the supplied 2018-09-10 profile (Rev B, rows 74-83).

Raw nine-byte notifications are retained. Decoding is for status only; there is
no smoothing, interpolation, clock setting or device-control write.
"""

import struct
from uuid import UUID

from .protocol import ProtocolError
from .sensor import SensorConnection

MOXY_SERVICE = UUID("6404d801-4cb9-11e8-b566-0800200c9a66").bytes
MOXY_DATA = UUID("6404d804-4cb9-11e8-b566-0800200c9a66").bytes


def moxy_data(data):
    if len(data) != 9:
        raise ProtocolError("Moxy Sensor Data must contain nine bytes")
    count, current, previous, total, clock = struct.unpack("<HHHHB", data)
    # Preserve out-of-range/sentinel values in raw_hex, but do not present
    # them as valid physiological measurements.
    return dict(sensor_count=count,
                smo2_percent=current / 10 if current <= 1000 else None,
                previous_smo2_percent=previous / 10 if previous <= 1000 else None,
                total_hemoglobin_g_dl=total / 100 if total <= 4000 else None,
                request_time_set=bool(clock) if clock in (0, 1) else None)


class MoxyConnection(SensorConnection):
    service = MOXY_SERVICE
    measurement_uuid = MOXY_DATA
    label = "Moxy"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.value = self.raw = self.updated = None
        self.samples = 0

    def reset_measurement(self):
        self.value = self.raw = self.updated = None

    def measurement(self, data, now):
        self.value = moxy_data(data)
        self.raw, self.updated = bytes(data), now
        self.samples += 1
        self.emit(data, now)

    def latest_raw(self, now):
        return self.raw if self.ready and self.updated is not None and now - self.updated <= 5 else None

    def status(self, now):
        return dict(address=self.address, adapter=self.adapter, connected=self.ready,
                    error=self.error, session=self.session, samples=self.samples,
                    age_s=None if self.updated is None else round(now - self.updated, 3),
                    live=self.value if self.latest_raw(now) is not None else None,
                    last_measurement=self.value)
