"""Moxy profile decoding and BLE-helper -> independent DIRCON fan-out."""
from dataclasses import replace
import json
import socket
import struct
import time
from uuid import UUID

import pytest

from ftms56.moxy import MOXY_SERVICE, MOXY_DATA, MoxyConnection, moxy_data
from ftms56.protocol import (Packet, Decoder, ProtocolError, CHARACTERISTICS,
                            DISCOVER, SUBSCRIBE, NOTIFY, READ, WRITE, characteristics,
                            service_uuids)
from ftms56.sensor_dircon import DEVICE_INFO
from test_bridge import Harness, free_port, http_exchange
from test_sensor_dircon import connect

RAW = struct.pack('<HHHHB', 32767, 654, 643, 1234, 1)


def test_profile_units_counter_and_invalid_values():
    assert moxy_data(RAW) == dict(sensor_count=32767, smo2_percent=65.4,
        previous_smo2_percent=64.3, total_hemoglobin_g_dl=12.34, request_time_set=True)
    assert moxy_data(bytes(9))['smo2_percent'] == 0
    value = moxy_data(b'\xff' * 9)
    assert value['sensor_count'] == 65535
    assert all(value[k] is None for k in value if k != 'sensor_count')
    for raw in (b'', RAW[:-1], RAW+b'\x00'):
        with pytest.raises(ProtocolError):
            moxy_data(raw)


class FakeMoxyWorker:
    def __init__(self, *args, **kwargs):
        self.sock, self.peer = socket.socketpair()
        self.peer.setblocking(False)
        self.decoder, self.requests = Decoder(), []
        self.peer.sendall(Packet(0, body=b'BLE ready').encode())

    def tick(self):
        try:
            data = self.peer.recv(65536)
        except BlockingIOError:
            return
        for p in self.decoder.feed(data):
            self.requests.append(p)
            body = MOXY_SERVICE + MOXY_DATA + b'\x05' if p.op == CHARACTERISTICS else None
            self.peer.sendall((p.reply(body) if body is not None else p.reply()).encode())

    def measurement(self, raw):
        self.peer.sendall(Packet(NOTIFY, body=MOXY_DATA + raw).encode())

    def close(self):
        self.sock.close()
        self.peer.close()


def setup(h, monkeypatch):
    monkeypatch.setattr('ftms56.ble.BleWorker', FakeMoxyWorker)
    h.bridge.config = replace(h.bridge.config, moxy_address='AA:BB:CC:DD:EE:FF',
                              moxy_dircon_port=free_port())
    for _ in range(20):
        h.tick()
        h.bridge.moxy.worker.tick()
    assert h.bridge.moxy.ready


def test_raw_fanout_read_freshness_reconnect_and_trainer_isolation(monkeypatch):
    h = Harness()
    try:
        setup(h, monkeypatch)
        trainer = h.connect('kickr6')
        a, b = connect(h, 'moxy'), connect(h, 'moxy')
        assert service_uuids(h.request(a, Packet(DISCOVER, 1)).body) == [MOXY_SERVICE, DEVICE_INFO]
        assert characteristics(h.request(a, Packet(CHARACTERISTICS, 2, body=MOXY_SERVICE)).body) == {MOXY_DATA: 5}
        assert h.request(a, Packet(READ, 3, body=MOXY_DATA)).code != 0
        for c in (a, b):
            assert h.request(c, Packet(SUBSCRIBE, 4, body=MOXY_DATA+b'\x01')).code == 0
        worker = h.bridge.moxy.worker
        worker.measurement(RAW)
        h.until(lambda: any(p.op == NOTIFY for p in h.received(a)))
        h.until(lambda: any(p.op == NOTIFY for p in h.received(b)))
        for c in (a, b):
            assert [p.value for p in h.received(c) if p.op == NOTIFY] == [RAW]
        assert h.request(a, Packet(READ, 5, body=MOXY_DATA)).value == RAW
        event = h.bridge.sensor_events.read()['events'][-1]
        assert event['source'] == 'moxy' and bytes.fromhex(event['raw_hex']) == RAW
        assert event['values']['previous_smo2_percent'] == 64.3
        # Explicit READ may use a fresh cache; subscribing never replays it.
        h.request(a, Packet(SUBSCRIBE, 6, body=MOXY_DATA+b'\x00'))
        h.buffers[a][1].clear()
        h.request(a, Packet(SUBSCRIBE, 7, body=MOXY_DATA+b'\x01'))
        assert not any(p.op == NOTIFY for p in h.received(a))
        commands = len(h.trainer.commands)
        control = UUID('6404d810-4cb9-11e8-b566-0800200c9a66').bytes
        assert h.request(a, Packet(WRITE, 8, body=control+b'\x03\x00\x00\x00')).code != 0
        assert not any(p.op == WRITE for p in worker.requests)
        assert len(h.trainer.commands) == commands
        # Stale data is unavailable on explicit read and on the GUI/MCP snapshot.
        h.bridge.moxy.updated = time.monotonic() - 6
        assert h.request(a, Packet(READ, 9, body=MOXY_DATA)).code != 0
        assert h.bridge.moxy.status(time.monotonic())['live'] is None
        old_session = h.bridge.moxy.session
        worker.peer.close()
        h.tick()
        assert not h.bridge.moxy.ready and h.bridge.ready
        assert len(h.bridge.clients) == 1 and len(h.bridge.sensor_clients) == 2
        h.bridge.moxy.next_connect = 0
        for _ in range(20):
            h.tick()
            h.bridge.moxy.worker.tick()
        assert h.bridge.moxy.ready and h.bridge.moxy.session != old_session
        h.buffers[b][1].clear()
        h.bridge._lost('trainer outage')
        h.bridge.moxy.worker.measurement(RAW)
        h.until(lambda: any(p.op == NOTIFY for p in h.received(b)))
        assert [p.value for p in h.received(b) if p.op == NOTIFY] == [RAW]
        # Disabling closes only Moxy readers and the physical worker.
        h.bridge.select_moxy(None)
        h.tick()
        assert h.bridge.moxy is None and not h.bridge.sensor_clients
        assert not h.bridge.sensor_dircon_status()['moxy']['enabled']
    finally:
        h.close()


def test_selection_persistence_scan_guards_and_vendor_uuid_advertisement(tmp_path, monkeypatch):
    class Ad:
        established = True
        def __init__(self, name, service, port, txt): self.txt = txt
        def tick(self, now): pass
        def close(self): pass
    h = Harness()
    try:
        setup(h, monkeypatch)
        monkeypatch.setattr('ftms56.bridge.Publisher', Ad)
        h.bridge.config = replace(h.bridge.config, mdns=True)
        h.tick()
        assert 'ble-service-uuids=6404d801-4cb9-11e8-b566-0800200c9a66' in h.bridge.sensor_endpoints['moxy']['publisher'].txt
        path = tmp_path / 'config.json'
        path.write_text('{}')
        h.bridge.config_path = path
        d = dict(id='ble:hci0:AA:BB:CC:DD:EE:FF', name='Moxy5 test', adapter='hci0', address='AA:BB:CC:DD:EE:FF')
        h.bridge.moxy_discovery.devices = [d]
        h.bridge._tick_moxy = lambda now: None
        def post(path, value, origin='http://test'):
            body = json.dumps(value).encode()
            return http_exchange(h, f'POST /api/moxy/{path} HTTP/1.1\r\nHost: test\r\nOrigin: {origin}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n'.encode()+body)[0]
        assert post('select', {'id':d['id']}, 'http://other') == 403
        assert post('select', {'id':'wrong'}) == 400
        assert post('select', {'id':d['id']}) == 200
        assert json.loads(path.read_text())['moxy_address'] == d['address']
        h.connect('kickr6')
        assert post('scan', {}) == 409
        assert post('select', {'id':None}) == 200
        assert json.loads(path.read_text())['moxy_address'] is None
        with pytest.raises(ValueError): replace(h.bridge.config, moxy_dircon_port=h.bridge.config.hrm_dircon_port)
        with pytest.raises(ValueError): replace(h.bridge.config, moxy_address='bad')
    finally:
        h.close()


def test_discovery_filters_vendor_service(monkeypatch):
    from ftms56.discovery import collect
    import ftms56.ble
    import importlib.metadata
    seen = []
    async def discover(timeout, adapter, **options):
        seen.append((adapter, options))
        return [dict(address='aa:bb:cc:dd:ee:ff', name='Moxy5', rssi=-40,
                     services=[str(UUID(bytes=MOXY_SERVICE))])]
    monkeypatch.setattr(ftms56.ble, 'discover', discover)
    monkeypatch.setattr(importlib.metadata, 'version', lambda _: '3.0.2')
    result = collect('hci2', kind='moxy')
    assert seen == [('hci2', {'moxy_only':True})]
    assert not result['errors']
    assert result['devices'][0]['address'] == 'AA:BB:CC:DD:EE:FF'
    assert result['devices'][0]['trainer_candidate'] is False


def test_local_mcp_moxy_live_and_stale(monkeypatch):
    from ftms56.mcp_service import Backend
    backend = Backend('client', 'http://127.0.0.1:36865')
    c = MoxyConnection('AA', 'hci0', lambda *_: None)
    c.ready = True
    c.measurement(RAW, 10)
    state = dict(ready=False, telemetry={}, power_sources={'devices':[]},
                 moxy={'reading':c.status(10)})
    monkeypatch.setattr(backend, 'get', lambda _: state)
    assert backend.live()['devices']['moxy']['total_hemoglobin_g_dl'] == 12.34
    state['moxy']['reading'] = c.status(16)
    assert backend.live()['devices']['moxy']['smo2_percent'] is None
    assert backend.devices()['moxy']['reading']['live'] is None
