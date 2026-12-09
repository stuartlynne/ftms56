"""Bluetooth Heart Rate Measurement decoding and FTMS bpm insertion.

RR ticks are preserved in arrival order, in the HRS unit of 1/1024 second.
Arrival time is not a beat timestamp. No correction/interpolation is performed.
"""

import struct

from .protocol import HEART_RATE, HEART_DATA, ProtocolError
from .sensor import SensorConnection


def heart_rate(data):
    if len(data) < 2:
        raise ProtocolError("short Heart Rate Measurement")
    flags = data[0]
    size = 2 if flags & 1 else 1
    if len(data) < 1 + size:
        raise ProtocolError("truncated heart rate")
    bpm = int.from_bytes(data[1 : 1 + size], "little")
    offset = 1 + size
    energy = None
    if flags & 8:
        if len(data) < offset + 2:
            raise ProtocolError("truncated heart rate energy")
        energy = int.from_bytes(data[offset : offset + 2], "little")
        offset += 2
    rr = []
    if flags & 16:
        if len(data) == offset or (len(data) - offset) % 2:
            raise ProtocolError("truncated RR intervals")
        rr = list(struct.unpack("<" + "H" * ((len(data) - offset) // 2), data[offset:]))
    elif len(data) != offset:
        raise ProtocolError("unexpected Heart Rate Measurement trailing data")
    return dict(
        bpm=bpm,
        contact=bool(flags & 2) if flags & 4 else None,
        energy_kj=energy,
        rr_ticks=rr,
        rr_ms=[v * 1000 / 1024 for v in rr],
    )


def bike_with_heart_rate(data, bpm):
    """Replace/remove only bit 9 and its byte; never carry RR into FTMS."""
    if data is None:
        return struct.pack("<HB", 0x201, bpm) if bpm is not None else None
    if len(data) < 2:
        raise ProtocolError("short Indoor Bike Data")
    (flags,) = struct.unpack_from("<H", data)
    offset, before, after = 2, bytearray(), bytearray()
    for bit, size in (
        (None, 2),
        (1, 2),
        (2, 2),
        (3, 2),
        (4, 3),
        (5, 2),
        (6, 2),
        (7, 2),
        (8, 5),
        (9, 1),
        (10, 1),
        (11, 2),
        (12, 2),
    ):
        present = not flags & 1 if bit is None else flags & (1 << bit)
        if present:
            if offset + size > len(data):
                raise ProtocolError("truncated Indoor Bike Data field")
            if bit != 9:
                (before if bit is None or bit < 9 else after).extend(
                    data[offset : offset + size]
                )
            offset += size
    # Keep extensions verbatim, consistent with unchanged flags.
    after.extend(data[offset:])
    flags = (flags & ~512) | (512 if bpm is not None else 0)
    return (
        struct.pack("<H", flags)
        + before
        + (bytes([bpm]) if bpm is not None else b"")
        + after
    )


class HeartConnection(SensorConnection):
    service = HEART_RATE
    measurement_uuid = HEART_DATA
    label = "heart rate monitor"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.value = None
        self.updated = None
        self.samples = 0

    def reset_measurement(self):
        self.value = self.updated = None

    def measurement(self, data, now):
        self.value = heart_rate(data)
        self.updated = now
        self.samples += 1
        self.emit(data, now)

    def bpm(self, now):
        if not self.ready or self.updated is None or now - self.updated > 5:
            return None
        if self.value["contact"] is False:
            return None
        bpm = self.value["bpm"]
        return bpm if 0 < bpm <= 255 else None

    def status(self, now):
        return dict(
            address=self.address,
            adapter=self.adapter,
            connected=self.ready,
            error=self.error,
            pair_requested=self.pair,
            session=self.session,
            bpm=self.bpm(now),
            age_s=None if self.updated is None else round(now - self.updated, 3),
            samples=self.samples,
            last_measurement=self.value,
        )
