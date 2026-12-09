import json
import socket
import struct
import time
from dataclasses import replace

import pytest

from ftms56.heart_rate import HeartConnection, heart_rate, bike_with_heart_rate
from ftms56.protocol import (
    HEART_RATE,
    HEART_DATA,
    BIKE_DATA,
    FEATURES,
    CHARACTERISTICS,
    DISCOVER,
    READ,
    WRITE,
    SUBSCRIBE,
    NOTIFY,
    Decoder,
    Packet,
    ProtocolError,
    service_uuids,
    characteristics,
)
from ftms56.sensor_events import SensorEvents
from test_bridge import Harness, http_exchange


def test_hrm_all_fields_and_original_rr_units():
    raw = bytes([31]) + struct.pack("<HHHHH", 260, 12, 1024, 513, 712)
    assert heart_rate(raw) == dict(
        bpm=260,
        contact=True,
        energy_kj=12,
        rr_ticks=[1024, 513, 712],
        rr_ms=[1000, 500.9765625, 695.3125],
    )
    assert heart_rate(b"\x00\x80")["contact"] is None
    assert heart_rate(b"\x04\x80")["contact"] is False
    assert heart_rate(b"\x06\x80")["contact"] is True


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\x00",
        b"\x01\x10",
        b"\x08\x80\x01",
        b"\x10\x80",
        b"\x10\x80\x01",
        b"\x00\x80\x00",
    ],
)
def test_hrm_truncation_never_invents_rr(raw):
    with pytest.raises(ProtocolError):
        heart_rate(raw)


def test_ftms_hr_field_order_and_removal_preserve_other_fields():
    # Every defined field, including data before AND after HR.
    flags = 0x1FFE
    before = bytes(range(22))
    after = b"\x01\x02\x03\x04\x05"
    raw = struct.pack("<H", flags) + before + b"\x80" + after
    assert bike_with_heart_rate(raw, 150) == raw[:24] + b"\x96" + after
    removed = bike_with_heart_rate(raw, None)
    assert removed == struct.pack("<H", flags & ~512) + before + after
    assert bike_with_heart_rate(removed, 150) == raw[:24] + b"\x96" + after
    assert bike_with_heart_rate(None, 150) == b"\x01\x02\x96"
    assert bike_with_heart_rate(None, None) is None
    with pytest.raises(ProtocolError):
        bike_with_heart_rate(raw[:5], 150)


def test_heart_freshness_contact_and_uint16_not_clamped():
    c = HeartConnection("AA", "hci0", lambda *_: None)
    c.ready = True
    c.measurement(b"\x06\x80", 10)
    assert c.bpm(10) == 128
    assert c.bpm(15.01) is None
    c.measurement(b"\x04\x80", 16)
    assert c.bpm(16) is None
    c.measurement(b"\x01\x04\x01", 17)
    assert c.value["bpm"] == 260 and c.bpm(17) is None
    c.fail("gone", 18)
    assert not c.ready and c.value is None and c.bpm(18) is None


class FakeHeartWorker:
    instances = []

    def __init__(self, address, adapter, timeout, **kwargs):
        self.sock, self.peer = socket.socketpair()
        self.peer.setblocking(False)
        self.decoder = Decoder()
        self.requests = []
        self.kwargs = kwargs
        self.peer.sendall(Packet(0, body=b"BLE ready").encode())
        self.instances.append(self)

    def tick(self):
        try:
            data = self.peer.recv(65536)
        except BlockingIOError:
            return
        for p in self.decoder.feed(data):
            self.requests.append(p)
            if p.op == CHARACTERISTICS:
                self.peer.sendall(p.reply(HEART_RATE + HEART_DATA + b"\x04").encode())
            else:
                self.peer.sendall(p.reply().encode())

    def measurement(self, raw):
        self.peer.sendall(Packet(NOTIFY, body=HEART_DATA + raw).encode())

    def close(self):
        self.sock.close()
        self.peer.close()


def test_hrm_end_to_end_dircon_ftms_independent_readers_and_disconnect(monkeypatch):
    monkeypatch.setattr("ftms56.ble.BleWorker", FakeHeartWorker)
    h = Harness()
    try:
        h.bridge.config = replace(
            h.bridge.config, hrm_address="AA:BB:CC:DD:EE:FF", hrm_pair=True
        )
        for _ in range(20):
            h.tick()
            h.bridge.hrm.worker.tick()
        c = h.bridge.hrm
        assert c.ready and c.worker.kwargs == dict(pair=True)
        a, b = h.connect("kickr6"), h.connect("kickr6")
        assert HEART_RATE in service_uuids(h.request(a, Packet(DISCOVER, 1)).body)
        assert characteristics(
            h.request(a, Packet(CHARACTERISTICS, 2, body=HEART_RATE)).body
        ) == {HEART_DATA: 4}
        features = h.request(a, Packet(READ, 3, body=FEATURES)).value
        assert int.from_bytes(features[:4], "little") & (1 << 10)
        assert features[4:] == h.trainer.features[4:]
        assert h.request(a, Packet(READ, 4, body=HEART_DATA)).code != 0
        assert h.request(a, Packet(WRITE, 5, body=HEART_DATA + b"\x00")).code != 0
        for client in (a, b):
            assert (
                h.request(client, Packet(SUBSCRIBE, 6, body=HEART_DATA + b"\x01")).code
                == 0
            )
        h.request(a, Packet(SUBSCRIBE, 7, body=BIKE_DATA + b"\x01"))
        raw = b"\x16\x96" + struct.pack("<HH", 1001, 1023)
        c.worker.measurement(raw)
        h.until(
            lambda: any(p.op == NOTIFY and p.uuid == HEART_DATA for p in h.received(a))
        )
        h.until(
            lambda: any(p.op == NOTIFY and p.uuid == HEART_DATA for p in h.received(b))
        )
        assert [
            p.value for p in h.received(a) if p.op == NOTIFY and p.uuid == HEART_DATA
        ] == [raw]
        assert any(
            p.op == NOTIFY and p.uuid == BIKE_DATA and p.value == b"\x01\x02\x96"
            for p in h.received(a)
        )
        assert not any(
            p.uuid == HEART_DATA for p in h.trainer.requests if p.op != DISCOVER
        )
        event = h.bridge.sensor_events.read()["events"][0]
        assert (
            event["values"]["rr_ticks"] == [1001, 1023]
            and event["raw_hex"] == raw.hex()
        )
        # Subsequent trainer frames include bpm, but never duplicate the RR event.
        h.trainer.notify(BIKE_DATA, struct.pack("<HHHh", 68, 3000, 180, 250))
        for _ in range(5):
            h.tick()
        assert len(h.bridge.sensor_events.read()["events"]) == 1
        # A new subscriber gets future packets, not cached RR.
        h.buffers[b][1].clear()
        h.request(b, Packet(SUBSCRIBE, 8, body=HEART_DATA + b"\x01"))
        assert not any(p.op == NOTIFY and p.uuid == HEART_DATA for p in h.received(b))
        c.worker.peer.close()
        h.tick()
        assert not c.ready and h.bridge.ready and len(h.bridge.clients) == 2
        assert c.bpm(time.monotonic()) is None
        h.request(a, Packet(READ, 9, body=FEATURES))  # drain earlier queued frames
        h.buffers[a][1].clear()
        h.trainer.notify(BIKE_DATA, struct.pack("<HHHh", 68, 3000, 180, 250))
        for _ in range(5):
            h.tick()
        assert all(
            not int.from_bytes(p.value[:2], "little") & 512
            for p in h.received(a)
            if p.op == NOTIFY and p.uuid == BIKE_DATA
        )
    finally:
        h.close()


def test_sensor_history_batched_rr_and_gap_and_epoch():
    events = SensorEvents(3)
    for n in range(5):
        events.append(
            "hrm",
            "strap",
            "connection1",
            HEART_DATA,
            b"\x00\x80",
            {"rr_ticks": [n, n + 1]},
            n,
        )
    first = events.read(limit=2)
    assert first["dropped"] == 2 and first["more"] and first["last_seq"] == "4"
    second = events.read(first["epoch"], first["last_seq"])
    assert second["events"][0]["values"]["rr_ticks"] == [4, 5]
    assert not second["more"] and not second["reset"] and second["dropped"] == 0
    assert events.read(first["epoch"], second["last_seq"])["events"] == []
    replacement = SensorEvents()
    reset = replacement.read(first["epoch"], second["last_seq"])
    assert reset["reset"] and reset["last_seq"] == "0"
    assert events.read()["events"] == events.read()["events"]  # independent readers
    for bad in ("-1", str(1 << 63), "4&limit=10000"):
        with pytest.raises(ValueError):
            events.read(after=bad)


def test_hrm_selection_http_persists_and_event_endpoint(tmp_path):
    h = Harness()
    try:
        h.bridge._tick_hrm = lambda now: None
        path = tmp_path / "config.json"
        path.write_text("{}")
        h.bridge.config_path = path
        device = dict(
            id="ble:hci0:AA:BB:CC:DD:EE:FF",
            address="AA:BB:CC:DD:EE:FF",
            name="H10",
            adapter="hci0",
        )
        h.bridge.hrm_discovery.devices = [device]

        def post(value, origin="http://test"):
            body = json.dumps(value).encode()
            return http_exchange(
                h,
                f"POST /api/hrm/select HTTP/1.1\r\nHost: test\r\nOrigin: {origin}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                + body,
            )[0]

        assert post(dict(id=device["id"], pair=True), "http://other") == 403
        assert post(dict(id="wrong", pair=False)) == 400
        assert post(dict(id=device["id"], pair=True)) == 200
        assert json.loads(path.read_text())["hrm_pair"] is True
        assert h.bridge.config.hrm_address == device["address"]
        assert post(dict(id=None, pair=False)) == 200
        assert json.loads(path.read_text())["hrm_address"] is None
        assert (
            http_exchange(
                h,
                b"GET /api/sensor-events?after=0&limit=2 HTTP/1.1\r\nHost: test\r\n\r\n",
            )[0]
            == 200
        )
        assert (
            http_exchange(
                h, b"GET /api/sensor-events?limit=9999 HTTP/1.1\r\nHost: test\r\n\r\n"
            )[0]
            == 400
        )
    finally:
        h.close()


def test_hrm_service_in_mdns_and_removed_when_disabled(monkeypatch):
    class Advertisement:
        def __init__(self, name, service, port, txt):
            self.txt = txt
        def close(self):
            pass
    monkeypatch.setattr('ftms56.bridge.Publisher', Advertisement)
    h = Harness()
    try:
        h.bridge.config = replace(h.bridge.config, mdns=True, hrm_address='AA:BB:CC:DD:EE:FF')
        h.bridge._publish()
        assert all(any('0x180d' in txt for txt in p.txt) for p in h.bridge.publishers[:-1])
        h.bridge.config = replace(h.bridge.config, hrm_address=None)
        h.bridge._publish()
        assert not any('0x180d' in txt for p in h.bridge.publishers for txt in p.txt)
    finally:
        h.close()
