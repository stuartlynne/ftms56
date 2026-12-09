"""Real TCP fan-out and independent identities; no radio or trainer control."""

from dataclasses import replace
import socket
import struct
from types import SimpleNamespace

import pytest

from ftms56.sensor_dircon import SensorProfile, DEVICE_INFO, MODEL
from ftms56.protocol import (
    Packet,
    Decoder,
    DISCOVER,
    CHARACTERISTICS,
    READ,
    SUBSCRIBE,
    WRITE,
    NOTIFY,
    FTMS,
    CYCLING_POWER,
    POWER_DATA,
    HEART_RATE,
    HEART_DATA,
    CONTROL,
    service_uuids,
    characteristics,
    ProtocolError,
)
from ftms56.power import POWER_FEATURE, SENSOR_LOCATION
from test_bridge import Harness, free_port


def connect(h, kind):
    sock = socket.create_connection(
        ("127.0.0.1", getattr(h.bridge.config, kind + "_dircon_port"))
    )
    sock.setblocking(False)
    h.sockets.append(sock)
    h.buffers[sock] = (Decoder(), [])
    h.tick()
    return sock


def setup(h):
    h.bridge.config = replace(
        h.bridge.config,
        power_meter_address="AA:BB:CC:DD:EE:FF",
        hrm_address="11:22:33:44:55:66",
        power_dircon_port=free_port(),
        hrm_dircon_port=free_port(),
        power_dircon_name="vPower2Max",
        hrm_dircon_name="vPolarH10",
    )
    h.bridge._tick_power = h.bridge._tick_hrm = lambda now: None
    h.tick()


def test_three_endpoints_raw_packets_and_trainer_session_isolation():
    h = Harness()
    try:
        setup(h)
        trainer = h.connect("kickr6")
        power, hr1, hr2 = connect(h, "power"), connect(h, "hrm"), connect(h, "hrm")
        assert h.bridge.active_profile == "kickr6" and len(h.bridge.clients) == 1
        assert len(h.bridge.sensor_clients) == 3
        assert service_uuids(h.request(power, Packet(DISCOVER, 1)).body) == [
            CYCLING_POWER,
            DEVICE_INFO,
        ]
        assert service_uuids(h.request(hr1, Packet(DISCOVER, 1)).body) == [
            HEART_RATE,
            DEVICE_INFO,
        ]
        assert h.request(power, Packet(READ, 2, body=MODEL)).value == b"vPower2Max"
        assert (
            h.request(hr1, Packet(CHARACTERISTICS, 2, body=HEART_RATE)).body
            == HEART_RATE + HEART_DATA + b"\x04"
        )
        assert h.request(power, Packet(CHARACTERISTICS, 3, body=FTMS)).code != 0
        commands = len(h.trainer.commands)
        assert h.request(power, Packet(WRITE, 4, body=CONTROL + b"\x00")).code != 0
        assert len(h.trainer.commands) == commands
        for client, uuid in ((power, POWER_DATA), (hr1, HEART_DATA), (hr2, HEART_DATA)):
            assert not h.request(client, Packet(SUBSCRIBE, 5, body=uuid + b"\x01")).code
        raw_power = struct.pack("<HhBHH", 0x21, 321, 80, 123, 789)
        raw_hr = b"\x10\x80\xff\x03\x01\x04"
        h.bridge._meter_measurement(raw_power, 1)
        h.bridge._hrm_measurement(raw_hr, 1)
        for client, uuid, raw in (
            (power, POWER_DATA, raw_power),
            (hr1, HEART_DATA, raw_hr),
            (hr2, HEART_DATA, raw_hr),
        ):
            h.until(lambda: any(p.op == NOTIFY for p in h.received(client)))
            assert [p.value for p in h.received(client) if p.op == NOTIFY] == [raw]
        # Unsubscribe one observer; the other retains its own subscription.
        h.request(hr1, Packet(SUBSCRIBE, 6, body=HEART_DATA + b"\x00"))
        h.buffers[hr1][1].clear()
        h.buffers[hr2][1].clear()
        h.bridge._hrm_measurement(raw_hr, 2)
        h.until(lambda: any(p.op == NOTIFY for p in h.received(hr2)))
        assert not h.received(hr1)
        # Sensor reader disconnect does not alter trainer control/session.
        power.close()
        h.until(lambda: len(h.bridge.sensor_clients) == 2)
        assert h.bridge.active_profile == "kickr6" and h.bridge.ready
        # Trainer disconnect does not interrupt either HR reader or sensor services.
        h.bridge._lost("test trainer outage")
        assert len(h.bridge.sensor_clients) == 2
        assert not h.request(hr2, Packet(DISCOVER, 7)).code
        assert h.bridge.sensor_dircon_status()["hrm"]["listening"]
        # Stop configured sensor output, close its consumers and listener only.
        h.bridge.config = replace(h.bridge.config, hrm_address=None)
        h.tick()
        assert not h.bridge.sensor_clients
        assert not h.bridge.sensor_dircon_status()["hrm"]["listening"]
    finally:
        h.close()


def test_power_metadata_and_no_cached_rr_or_control_support():
    p = SensorProfile("power", "vPower2Max", "test")
    sensor = SimpleNamespace(feature_hex="ffffffff", location=15)
    value = p.request(Packet(READ, body=POWER_FEATURE), set(), sensor).value
    assert int.from_bytes(value, "little") == 0x101FF
    assert p.request(Packet(READ, body=SENSOR_LOCATION), set(), sensor).value == b"\x0f"
    assert p.request(Packet(READ, body=POWER_FEATURE), set(), None).code != 0
    assert p.request(Packet(READ, body=POWER_DATA), set(), sensor).code != 0
    with pytest.raises(ProtocolError):
        p.request(Packet(SUBSCRIBE, body=POWER_DATA + b"\x01\x00"), set(), sensor)
    with pytest.raises(ProtocolError):
        p.request(Packet(DISCOVER, body=b"x"), set(), sensor)


def test_sensor_advertisements_distinct_and_survive_trainer_loss(monkeypatch):
    class Ad:
        established = True

        def __init__(self, name, service, port, txt):
            self.command = [name, service, port, *txt]
            self.closed = False

        def tick(self, now):
            pass

        def close(self):
            self.closed = True

    monkeypatch.setattr("ftms56.bridge.Publisher", Ad)
    h = Harness()
    try:
        setup(h)
        h.bridge.config = replace(h.bridge.config, mdns=True)
        h.tick()
        endpoints = h.bridge.sensor_endpoints
        ads = [endpoints[k]["publisher"] for k in ("power", "hrm")]
        assert ads[0].command[:3] == [
            "vPower2Max",
            "_wahoo-fitness-tnp._tcp",
            h.bridge.config.power_dircon_port,
        ]
        assert ads[1].command[0] == "vPolarH10"
        assert "ble-service-uuids=0x1818" in ads[0].command
        assert "ble-service-uuids=0x180d" in ads[1].command
        assert ads[0].command[3] != ads[1].command[3]  # serials
        assert ads[0].command[4] != ads[1].command[4]  # virtual MACs
        h.bridge._lost("test")
        assert not any(a.closed for a in ads)
        assert h.bridge.sensor_dircon_status()["power"]["advertised"]
    finally:
        h.close()


def test_sensor_port_conflict_does_not_disconnect_trainer():
    h = Harness()
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    try:
        setup(h)
        h.bridge.config = replace(
            h.bridge.config, hrm_dircon_port=blocker.getsockname()[1]
        )
        h.tick()
        status = h.bridge.sensor_dircon_status()
        assert status["hrm"]["error"] and not status["hrm"]["listening"]
        assert status["power"]["listening"] and h.bridge.ready
    finally:
        blocker.close()
        h.close()
