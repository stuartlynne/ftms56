"""Versioned trainer snapshots and authenticated, ephemeral NaCl sessions."""
import base64
from datetime import datetime, timezone
import json
import math

from .remote_protocol import canonical

DATA_PROTOCOL = "ftms56-data-v1"


class DataSession:
    """NaCl Box supplies key agreement, authenticated encryption and random nonces.

    Public keys travel inside the existing identity-signed welcome/key messages.
    Direction, connection identity and strict counters prevent reflection/replay.
    Ephemeral private keys exist only for this WebSocket connection.
    """
    def __init__(self, session, role):
        from nacl.public import PrivateKey
        self.private = PrivateKey.generate()
        self.public = base64.b64encode(bytes(self.private.public_key)).decode()
        self.session, self.role = session, role
        self.box = None
        self.sent = self.received = 0

    def establish(self, public):
        from nacl.public import Box, PublicKey
        if self.box is not None:
            raise ValueError("Data key already established")
        self.box = Box(self.private, PublicKey(base64.b64decode(public, validate=True)))

    def encrypt(self, payload):
        self.sent += 1
        plain = canonical(dict(protocol=DATA_PROTOCOL, session=self.session, role=self.role,
                               counter=str(self.sent), payload=payload))
        if len(plain) > 5500:
            raise ValueError("Encrypted data frame too large")
        return {"type": "encrypted", "session": self.session,
                "ciphertext": base64.b64encode(self.box.encrypt(plain)).decode()}

    def decrypt(self, body):
        from nacl.exceptions import CryptoError
        try:
            if not self.box or body.get("session") != self.session:
                raise ValueError("Data session not established")
            raw = base64.b64decode(body["ciphertext"], validate=True)
            if len(raw) > 5540:
                raise ValueError("Encrypted data frame too large")
            plain = json.loads(self.box.decrypt(raw))
            if (plain.get("protocol") != DATA_PROTOCOL or plain.get("session") != self.session
                    or plain.get("role") != ("client" if self.role == "coach" else "coach")
                    or plain.get("counter") != str(self.received + 1)
                    or not isinstance(plain.get("payload"), dict)):
                raise ValueError("Invalid data session/counter")
            self.received += 1
            return plain["payload"]
        except (KeyError, TypeError, CryptoError, UnicodeError, AttributeError) as exc:
            raise ValueError("Invalid encrypted data") from exc


def trainer_snapshot(bridge, now):
    """Trainer measurements only: never substitute an external power meter."""
    telemetry = bridge.telemetry
    def fresh(value, updated):
        return value if bridge.ready and updated is not None and 0 <= now-updated <= 3 else None
    gearing = bridge.zwift.gearing.status(bridge.zwift.ratio)
    shifting = bridge.active_profile == "kickr6" and bool(bridge.clients) and bridge.zwift.ratio is not None
    return {
        "schema": 1,
        "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "devices": {
            "ftms": {"power_w": fresh(telemetry.power, telemetry.power_updated),
                     "cadence_rpm": fresh(telemetry.cadence, telemetry.cadence_updated),
                     "speed_mps": fresh(telemetry.speed_mps, telemetry.speed_updated)},
            "vshifters": {"gear": bridge.zwift.gear if shifting else None,
                          "label": gearing.get("gear_label") if shifting else None,
                          "ratio": bridge.zwift.ratio if shifting else None,
                          "gear_range": gearing.get("preset") if shifting else None}
        }
    }


def validate_snapshot(value):
    if not isinstance(value, dict) or set(value) != {"schema", "time", "devices"} or value["schema"] != 1:
        raise ValueError("Unsupported telemetry schema")
    try:
        stamp = datetime.fromisoformat(value["time"])
        if stamp.utcoffset() is None:
            raise ValueError("UTC sample time required")
        devices = value["devices"]
        if set(devices) != {"ftms", "vshifters"}:
            raise ValueError("Unsupported device")
        ftms, shift = devices["ftms"], devices["vshifters"]
        if set(ftms) != {"power_w", "cadence_rpm", "speed_mps"} or set(shift) != {"gear", "label", "ratio", "gear_range"}:
            raise ValueError("Unsupported telemetry fields")
        for name, low, high in (("power_w", -32768, 32767), ("cadence_rpm", 0, 32767), ("speed_mps", 0, 200)):
            number = ftms[name]
            if number is not None and (type(number) not in (int, float) or not math.isfinite(number) or not low <= number <= high):
                raise ValueError("Invalid trainer measurement")
        if shift["ratio"] is not None and (type(shift["ratio"]) not in (float, int) or not math.isfinite(shift["ratio"]) or not 0 < shift["ratio"] <= 100):
            raise ValueError("Invalid gear ratio")
        if shift["gear"] is not None and (type(shift["gear"]) is not int or not 1 <= shift["gear"] <= 24):
            raise ValueError("Invalid virtual gear")
        for name in ("label", "gear_range"):
            if shift[name] is not None and (not isinstance(shift[name], str) or len(shift[name]) > 50):
                raise ValueError("Invalid virtual gear label")
        if len(canonical(value)) > 1000:
            raise ValueError("Sample too large")
    except (TypeError, KeyError, AttributeError) as exc:
        raise ValueError("Invalid telemetry sample") from exc
    return value
