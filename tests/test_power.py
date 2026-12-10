"""Power parsing, truthful source routing, isolated BLE and downstream continuity."""

from dataclasses import replace
import json
import socket
import struct
import time

import pytest

from ftms56.power import (MeterConnection, PowerMux, PowerReading, POWER_FEATURE,
                         SENSOR_LOCATION, bike_with_power, cycling_power, cycling_with_power)
from ftms56.protocol import (BIKE_DATA, POWER_DATA, CYCLING_POWER, CHARACTERISTICS, READ,
                            SUBSCRIBE, NOTIFY, WRITE, Z_ASYNC, Packet, Decoder)
from ftms56.telemetry import Telemetry
from ftms56.zwift import fields
from test_bridge import Harness, http_exchange


def test_cycling_power_all_optional_fields_signed_watts_and_revolutions():
    flags=sum(1<<b for b in (0,2,4,5,6,7,8,9,10,11))
    wheel=struct.pack('<IH',12345,60000)
    crank=struct.pack('<HH',65535,65000)
    data=struct.pack('<Hh',flags,-25)+b'\x64'+b'\x20\x00'+wheel+crank+b'\0'*17
    watts,optional=cycling_power(data)
    assert watts==-25 and optional['crank']==crank and optional['wheel']==wheel
    rewritten=cycling_with_power(data,310)
    assert rewritten==struct.pack('<Hh',48,310)+wheel+crank
    for length in (0,1,3,4,5,7,13,17,len(data)-1):
        with pytest.raises(ValueError):cycling_power(data[:length])


def test_ftms_power_replacement_preserves_speed_cadence_and_heart_rate():
    flags=4|32|64|128|256|512
    data=struct.pack('<HHHhhh',flags,3200,178,34,250,240)+b'\x01\x02\x03\x04\x05'+b'\x98'
    output=bike_with_power(data,310)
    assert output==struct.pack('<HHHhhB',4|32|64|512,3200,178,34,310,152)
    telemetry=Telemetry();telemetry.receive(BIKE_DATA,output)
    assert telemetry.power==310 and telemetry.cadence==89 and telemetry.speed_mps==3200/360
    stripped=bike_with_power(data,None)
    assert not int.from_bytes(stripped[:2],'little') & (64|128|256)
    assert stripped==struct.pack('<HHHhB',4|32|512,3200,178,34,152)
    assert bike_with_power(None,0)==struct.pack('<Hh',0x41,0)
    with pytest.raises(ValueError):bike_with_power(data[:-2],200)


def test_power_mux_zero_watts_disconnect_silence_and_stable_return():
    mux=PowerMux()
    mux.trainer.observe(250,0)
    assert mux.select('meter',True,False,0)==('trainer',250)
    for n in range(3):mux.meter.observe(0,n*.6)
    assert mux.select('meter',True,True,1.2)==('meter',0)
    mux.trainer.observe(251,1.2)
    assert mux.select('meter',True,False,1.2)==('trainer',251)
    mux.meter=PowerReading()
    mux.meter.observe(310,1.3)
    assert mux.select('meter',True,True,1.3)==('trainer',251)
    mux.meter.observe(311,1.9);mux.meter.observe(312,2.5);mux.trainer.observe(252,2.5)
    assert mux.select('meter',True,True,2.5)==('meter',312)
    mux.trainer.observe(260,6)
    assert mux.select('meter',True,True,6)==('trainer',260)
    assert mux.select('meter',False,False,6)==(None,None)


def test_meter_crank_counter_and_event_clock_rollover():
    samples=[]
    meter=MeterConnection('AA:BB:CC:DD:EE:FF','hci0',lambda p,t:samples.append(p))
    meter.measurement(struct.pack('<HhHH',32,200,65535,65000),0)
    meter.measurement(struct.pack('<HhHH',32,201,0,(65000+1024)&65535),1)
    assert meter.cadence==60
    meter.measurement(struct.pack('<HhHH',32,0,0,(65000+1024)&65535),5)
    assert meter.cadence==0 and meter.reading.power==0


def test_meter_rejects_startup_and_three_sample_spikes_without_replaying_power():
    accepted, rejected = [], []
    meter = MeterConnection('AA', 'hci0', lambda p,t: accepted.append((p,t)),
                            reject=lambda p,t: rejected.append((p,t)))
    for t, watts in enumerate((30000, 100, 20000, 20100, 20200, 110)):
        meter.measurement(struct.pack('<Hh', 0, watts), t)
    assert [cycling_power(p)[0] for p,t in accepted] == [100, 110]
    assert [cycling_power(p)[0] for p,t in rejected] == [30000, 20000, 20100, 20200]
    assert meter.revision == 2 and meter.status(5)['rejected_samples'] == 4
    assert meter.status(5)['last_rejected']['raw_hex'] == struct.pack('<Hh',0,20200).hex()


def test_meter_accepts_ramp_sustained_sprint_and_drop_but_resets_after_gap():
    accepted = []
    meter = MeterConnection('AA', 'hci0', lambda p,t: accepted.append(cycling_power(p)[0]))
    for t, watts in enumerate((500, 600, 700, 800, 1000, 1200, 1200, 100)):
        meter.measurement(struct.pack('<Hh', 0, watts), t)
    assert accepted == [500, 600, 700, 800, 1000, 1200, 1200, 100]
    meter.measurement(struct.pack('<Hh',0,900),8)
    assert accepted[-1] == 100
    meter.measurement(struct.pack('<Hh',0,700),9)
    meter.measurement(struct.pack('<Hh',0,800),12)
    assert accepted[-1] == 700  # Old history cannot validate new high readings.
    meter.reset_measurement()
    meter.measurement(struct.pack('<Hh',0,800),12.1)
    assert accepted[-1] == 700
    meter.measurement(bytes.fromhex('0000ffff'),13)
    assert accepted[-1] == -1  # Preserve signed data, don't mask consumer bugs.


def test_meter_spike_filter_can_be_disabled():
    accepted = []
    meter = MeterConnection('AA','hci0',lambda p,t:accepted.append(p),spike_filter=False)
    raw = struct.pack('<HhHH',32,2000,100,1000)
    meter.measurement(raw,0)
    assert accepted == [raw] and meter.rejected_samples == 0


def test_rejected_meter_samples_are_diagnostic_only_not_live_power(monkeypatch):
    FakeMeterWorker.instances=[]
    monkeypatch.setattr('ftms56.ble.BleWorker',FakeMeterWorker)
    h=Harness()
    try:
        h.bridge.config=replace(h.bridge.config,power_meter_address='AA:BB:CC:DD:EE:FF')
        for _ in range(30):
            h.tick()
            if h.bridge.power_meter and h.bridge.power_meter.worker:h.bridge.power_meter.worker.tick()
        meter=h.bridge.power_meter
        meter.worker.power(100);h.tick()
        last_power=h.bridge.power_mux.meter.power
        meter.worker.power(25000);h.tick()
        assert h.bridge.power_mux.meter.power == last_power == 100
        row=h.bridge.sensor_events.events[-1]
        assert row['source']=='power_meter_rejected'
        assert row['values']==dict(power_w=25000,accepted=False,reason='high_power_without_ramp')
        assert row['raw_hex']==struct.pack('<Hh',0,25000).hex()
    finally:h.close()


class FakeMeterWorker:
    instances=[]
    def __init__(self,*_):
        from ftms56.ble import READY
        self.sock,self.peer=socket.socketpair();self.peer.setblocking(False)
        self.peer.sendall(Packet(0,body=READY).encode())
        self.decoder=Decoder();self.requests=[]
        self.instances.append(self)
    def tick(self):
        try:data=self.peer.recv(65536)
        except BlockingIOError:return
        for p in self.decoder.feed(data):
            self.requests.append(p)
            if p.op==CHARACTERISTICS:
                reply=p.reply(CYCLING_POWER+POWER_DATA+b'\x04'+POWER_FEATURE+b'\x01'+SENSOR_LOCATION+b'\x01')
            elif p.op==READ:
                reply=p.reply(p.uuid+(b'\x08\x00\x00\x00' if p.uuid==POWER_FEATURE else b'\x08'))
            elif p.op==SUBSCRIBE:reply=p.reply()
            else:raise AssertionError('Power meters must not receive control writes')
            self.peer.sendall(reply.encode())
    def power(self,watts):self.peer.sendall(Packet(NOTIFY,body=POWER_DATA+struct.pack('<Hh',0,watts)).encode())
    def close(self):self.sock.close();self.peer.close()


def test_meter_connection_uses_cps_without_ftms_and_recovers_on_disconnect(monkeypatch):
    FakeMeterWorker.instances=[]
    monkeypatch.setattr('ftms56.ble.BleWorker',FakeMeterWorker)
    samples=[];meter=MeterConnection('AA:BB:CC:DD:EE:FF','hci0',lambda p,t:samples.append(p))
    try:
        for _ in range(20):
            meter.tick(time.monotonic())
            if meter.worker:meter.worker.tick()
        assert meter.ready and meter.feature_hex=='08000000' and meter.location==8
        meter.worker.power(0);meter.tick(time.monotonic())
        assert meter.reading.power==0 and samples
        assert not any(p.op==WRITE for p in meter.worker.requests)
        meter.worker.peer.close();meter.tick(time.monotonic())
        assert not meter.ready and meter.worker is None and 'disconnected' in meter.error
        meter.next_connect=0;meter.tick(time.monotonic())
        assert len(FakeMeterWorker.instances)==2
    finally:meter.close()


def test_external_power_reaches_ftms_cpm_and_zwift_without_trainer_watts_leaking(monkeypatch):
    monkeypatch.setattr('ftms56.ble.BleWorker',FakeMeterWorker)
    h=Harness('circumference')
    try:
        client=h.connect('kickr6')
        h.request(client,Packet(SUBSCRIBE,1,body=BIKE_DATA+b'\x01'))
        h.request(client,Packet(SUBSCRIBE,2,body=Z_ASYNC+b'\x01'))
        # CPM subscription can exist independently of the fake trainer's service inventory.
        next(iter(h.bridge.clients)).subscriptions.add(POWER_DATA)
        h.bridge.config=replace(h.bridge.config,power_meter_address='AA:BB:CC:DD:EE:FF',power_primary='meter')
        for _ in range(20):
            h.tick()
            if h.bridge.power_meter and h.bridge.power_meter.worker:h.bridge.power_meter.worker.tick()
        assert h.bridge.power_meter.ready
        for _ in range(3):
            h.bridge.power_meter.worker.power(320);h.tick()
        h.bridge.power_mux.meter.stable_since-=2
        h.tick()
        assert h.bridge.selected_power()[0]=='meter'
        h.bridge.last_riding_data=0;h.tick()
        h.until(lambda:any(p.op==NOTIFY and p.uuid==Z_ASYNC and p.value[:1]==b'\x03' and fields(p.value[1:])[1]==320 for p in h.received(client)))
        received=h.received(client)
        cp=[p for p in received if p.op==NOTIFY and p.uuid==POWER_DATA]
        assert cp and cycling_power(cp[-1].value)[0]==320
        bikes=[p for p in received if p.op==NOTIFY and p.uuid==BIKE_DATA]
        t=Telemetry();t.receive(BIKE_DATA,bikes[-1].value)
        assert t.power==320 and t.cadence==90
        async_data=[p for p in received if p.op==NOTIFY and p.uuid==Z_ASYNC and p.value[:1]==b'\x03']
        assert fields(async_data[-1].value[1:])[1]==320
        assert h.bridge.telemetry.power==250  # Trainer reading remains available for comparison/fallback.
        h.buffers[client][1].clear()
        h.trainer.notify(BIKE_DATA,struct.pack('<HHHh',68,3000,180,260));h.tick()
        newer=h.received(client)
        assert not any(p.op==NOTIFY and p.uuid==POWER_DATA for p in newer)
        assert all(not int.from_bytes(p.value[:2],'little')&64 for p in newer if p.op==NOTIFY and p.uuid==BIKE_DATA)
        h.bridge.power_meter.worker.peer.close();h.tick()
        assert h.bridge.selected_power()==('trainer',260)
        assert len(h.bridge.clients)==1
        assert h.bridge.status()['power_sources']['fallback']
    finally:h.close()


def test_power_selection_persists_and_rejects_unknown_or_cross_origin(tmp_path):
    h=Harness()
    try:
        path=tmp_path/'config.json';path.write_text(json.dumps(dict(trainer_host='127.0.0.1',trainer_port=h.trainer.port)))
        h.bridge.config_path=path
        device=dict(id='ble:hci0:AA:BB:CC:DD:EE:FF',address='AA:BB:CC:DD:EE:FF',name='power2max',adapter='hci0',transport='ble',available=True)
        h.bridge.power_discovery.devices=[device]
        def select(identifier,origin='http://test'):
            body=json.dumps(dict(id=identifier)).encode()
            wire=f'POST /api/power/select HTTP/1.1\r\nHost: test\r\nOrigin: {origin}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n'.encode()+body
            # Avoid launching an actual BLE helper while checking the selection API.
            h.bridge._tick_power=lambda now:None
            return http_exchange(h,wire)
        assert select('unknown')[0]==400
        assert select(device['id'],'http://other')[0]==403
        assert select(device['id'])[0]==200
        saved=json.loads(path.read_text())
        assert saved['power_primary']=='meter' and saved['power_meter_name']=='power2max'
        assert select('trainer')[0]==200
        assert h.bridge.config.power_meter_address==device['address']  # Remains the standby.
    finally:h.close()


def test_trainer_primary_can_use_meter_as_standby_and_recover():
    mux=PowerMux();mux.trainer.observe(250,0);mux.meter.observe(310,0)
    assert mux.select('trainer',True,True,0)==('trainer',250)
    mux.meter.observe(311,3)
    assert mux.select('trainer',True,True,3)==('meter',311)
    mux.trainer.observe(260,3.1)
    assert mux.select('trainer',True,True,3.1)==('meter',311)
    mux.trainer.observe(261,3.5);mux.trainer.observe(262,4.2)
    assert mux.select('trainer',True,True,4.2)==('trainer',262)
