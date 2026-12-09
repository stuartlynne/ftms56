import base64
import copy
import csv
import io
import json
import time
from types import SimpleNamespace

import pytest

from ftms56.remote_data import DataSession, trainer_snapshot, validate_snapshot
from ftms56.remote_spool import Spool
from ftms56.coach.store import Store
from ftms56.telemetry import Telemetry


def sample(watts=250):
    return {'schema':1,'time':'2026-12-08T22:00:00.000+00:00','devices':{
        'ftms':{'power_w':watts,'cadence_rpm':90,'speed_mps':10},
        'vshifters':{'gear':8,'label':'8','ratio':1.68,'gear_range':'Mixed Terrain'}}}


def pair(session='s'):
    a,b=DataSession(session,'client'),DataSession(session,'coach')
    a.establish(b.public);b.establish(a.public)
    return a,b


def test_encryption_tampering_replay_reflection_and_new_session():
    a,b=pair();cipher=a.encrypt(sample())
    assert 'power_w' not in json.dumps(cipher)
    bad=copy.deepcopy(cipher);raw=bytearray(base64.b64decode(bad['ciphertext']));raw[-1]^=1
    bad['ciphertext']=base64.b64encode(raw).decode()
    with pytest.raises(ValueError):b.decrypt(bad)
    assert b.decrypt(cipher)==sample()
    with pytest.raises(ValueError):b.decrypt(cipher)
    with pytest.raises(ValueError):a.decrypt(cipher)
    other_a,other_b=pair('other')
    with pytest.raises(ValueError):other_b.decrypt(cipher)
    assert a.decrypt(b.encrypt({'type':'ack'}))=={'type':'ack'}
    with pytest.raises(ValueError):a.establish(b.public)


def test_spool_restart_lost_ack_and_destination_isolation(tmp_path):
    spool=Spool(tmp_path/'spool.sqlite3');store=Store(tmp_path/'coach');client=store.add_client('test')
    try:
        spool.append(['A','B'],sample())
        spool.append(['A'],sample(300))
        a,b=spool.next('A'),spool.next('B')
        assert a['stream']!=b['stream'] and len(a['events'])==2 and len(b['events'])==1
        store.begin_stream(client,a['stream'],a['stream'],a['first_seq'])
        assert store.receive(client,a['stream'],a['events'])=='2'
        spool.close()
        spool=Spool(tmp_path/'spool.sqlite3')
        retry=spool.next('A');assert retry['events']==a['events']
        recovered=store.begin_stream(client,a['stream'],a['stream'],a['first_seq'])
        spool.ack('A',a['stream'],recovered,a['last_seq'])
        assert spool.next('A') is None and spool.next('B')['events']==b['events']
        with pytest.raises(ValueError):spool.ack('B',b['stream'],'2','1')
        with pytest.raises(ValueError):spool.ack('A',a['stream'],'0','2')
    finally:spool.close()


def test_spool_capacity_does_not_evict_unacknowledged_samples(tmp_path):
    spool=Spool(tmp_path/'spool.sqlite3');spool.MAX_SAMPLES=1
    try:
        spool.append(['A'],sample())
        with pytest.raises(ValueError):spool.append(['A'],sample(300))
        assert spool.next('A')['events'][0]['payload']==sample()
    finally:spool.close()


def test_capture_uses_trainer_measurements_and_masks_stale_fields():
    telemetry=Telemetry(power=200,cadence=85,speed_mps=8,power_updated=10,cadence_updated=9,speed_updated=5)
    bridge=SimpleNamespace(telemetry=telemetry,ready=True,active_profile='kickr6',clients=[1],
        zwift=SimpleNamespace(gear=8,ratio=1.68,gearing=SimpleNamespace(status=lambda r:{'gear_label':'8','preset':'Mixed Terrain'})))
    snapshot=trainer_snapshot(bridge,11)
    assert snapshot['devices']['ftms']=={'power_w':200,'cadence_rpm':85,'speed_mps':None}
    assert snapshot['devices']['vshifters']['ratio']==1.68
    validate_snapshot(snapshot)
    bridge.clients=[];bridge.ready=False
    snapshot=trainer_snapshot(bridge,11)
    assert all(v is None for v in snapshot['devices']['ftms'].values())
    assert all(v is None for v in snapshot['devices']['vshifters'].values())


def test_csv_preserves_samples_and_escapes_untrusted_text(tmp_path):
    import uuid
    store=Store(tmp_path);code=store.add_client('test');stream=str(uuid.uuid4())
    store.begin_stream(code,stream,stream)
    payload=sample();payload['devices']['vshifters']['label']='=1+1'
    store.receive(code,stream,[{'seq':'1','payload':payload}])
    rows=list(csv.DictReader(io.StringIO(b''.join(store.csv_rows(code,stream)).decode())))
    assert rows[0]['power_w']=='250' and rows[0]['gear_ratio']=='1.68'
    assert rows[0]['gear_label']=="'=1+1"


@pytest.mark.parametrize('value',[float('nan'),float('inf'),True,'250',40000])
def test_invalid_telemetry_not_recorded(value):
    payload=sample();payload['devices']['ftms']['power_w']=value
    with pytest.raises(ValueError):validate_snapshot(payload)
