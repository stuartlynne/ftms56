"""Read-only sensor profiles for independent DIRCON identities.

Measurement payloads are original sensor packets, never trainer fallback values.
No sensor control, calibration or historical-data operations are forwarded.
"""

import time

from .protocol import (
    CHARACTERISTICS,
    DISCOVER,
    READ,
    SUBSCRIBE,
    NOTIFY,
    UNSUPPORTED,
    NO_SERVICE,
    NO_CHARACTERISTIC,
    UNEXPECTED,
    Packet,
    ProtocolError,
    CYCLING_POWER,
    POWER_DATA,
    HEART_RATE,
    HEART_DATA,
    bluetooth_uuid,
)
from .power import POWER_FEATURE, SENSOR_LOCATION
from .moxy import MOXY_SERVICE, MOXY_DATA

DEVICE_INFO = bluetooth_uuid(0x180A)
MODEL = bluetooth_uuid(0x2A24)
SERIAL = bluetooth_uuid(0x2A25)
MANUFACTURER = bluetooth_uuid(0x2A29)


class SensorProfile:
    def __init__(self, kind, name, serial):
        self.kind, self.name, self.serial = kind, name, serial
        self.service, self.measurement = {
            "power": (CYCLING_POWER, POWER_DATA),
            "hrm": (HEART_RATE, HEART_DATA),
            "moxy": (MOXY_SERVICE, MOXY_DATA),
        }[kind]
        self.chars = {self.measurement: 4}
        if kind == "moxy":
            self.chars[self.measurement] = 5  # Read + Notify, as in the profile.
        if kind == "power":
            self.chars.update({POWER_FEATURE: 1, SENSOR_LOCATION: 1})
        self.info = {
            MODEL: name.encode(),
            SERIAL: serial.encode(),
            MANUFACTURER: b"ftms56",
        }

    def request(self, packet, subscriptions, sensor):
        if packet.code or packet.op not in range(1, 6):
            return packet.reply(b"", code=UNSUPPORTED)
        if packet.op == DISCOVER:
            if packet.body:
                raise ProtocolError("discovery request must have no body")
            return packet.reply(self.service + DEVICE_INFO)
        uuid = packet.uuid
        if packet.op in (CHARACTERISTICS, READ) and len(packet.body) != 16:
            raise ProtocolError("invalid sensor discovery/read request length")
        if packet.op == CHARACTERISTICS:
            chars = (
                self.chars
                if uuid == self.service
                else {u: 1 for u in self.info} if uuid == DEVICE_INFO else None
            )
            if chars is None:
                return packet.reply(code=NO_SERVICE)
            return packet.reply(
                uuid + b"".join(u + bytes([flags]) for u, flags in chars.items())
            )
        if uuid not in self.chars and uuid not in self.info:
            return packet.reply(code=NO_CHARACTERISTIC)
        if packet.op == READ:
            value = self.info.get(uuid)
            if self.kind == "moxy" and uuid == self.measurement:
                value = sensor.latest_raw(time.monotonic()) if sensor else None
                if value is None:
                    return packet.reply(code=UNEXPECTED)
            if self.kind == "power" and uuid == POWER_FEATURE:
                feature = sensor.feature_hex if sensor else None
                # Preserve measurement capabilities and force/torque context;
                # omit control-point features which this read-only proxy lacks.
                if feature is not None:
                    value = (
                        int.from_bytes(bytes.fromhex(feature), "little") & 0x101FF
                    ).to_bytes(4, "little")
                else:
                    return packet.reply(code=UNEXPECTED)
            if self.kind == "power" and uuid == SENSOR_LOCATION:
                location = sensor.location if sensor else None
                if location is None:
                    return packet.reply(code=UNEXPECTED)
                value = bytes([location])
            return (
                packet.reply(uuid + value)
                if value is not None
                else packet.reply(code=UNSUPPORTED)
            )
        if packet.op == SUBSCRIBE and uuid == self.measurement:
            if packet.value not in (b"\x00", b"\x01"):
                raise ProtocolError("invalid sensor subscription")
            if packet.value == b"\x01":
                subscriptions.add(uuid)
            else:
                subscriptions.discard(uuid)
            return packet.reply()  # No cached measurement replay, especially RR.
        return packet.reply(code=UNSUPPORTED)
