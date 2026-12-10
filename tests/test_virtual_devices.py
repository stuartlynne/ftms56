import json
import pytest
from ftms56 import virtual_devices as v
from test_bridge import Harness, http_exchange


def test_selection_persists_and_is_exclusive(tmp_path, monkeypatch):
    monkeypatch.setattr(v, 'PATH', tmp_path/'devices.json')
    assert v.read()['trainer'] is None
    state = dict(trainer='bike_pro', **{k:True for k in v.OTHERS})
    state['hrm'] = False
    v.save(state)
    assert v.allowed('bike_pro') and not v.allowed('kickr5') and not v.allowed('kickr6')
    assert not v.allowed('hrm') and v.allowed('power')
    state['trainer']='kickr5';v.save(state)
    assert v.allowed('kickr5') and not v.allowed('bike_pro')
    for bad in ({}, dict(state, trainer='other'), dict(state, hrm=1)):
        with pytest.raises(ValueError):v.save(bad)
    assert v.read()==state


def test_device_settings_api_and_active_connection_guard(tmp_path, monkeypatch):
    monkeypatch.setattr(v,'PATH',tmp_path/'devices.json')
    h=Harness()
    try:
        state=dict(trainer='bike_pro',**{k:True for k in v.OTHERS})
        def post():
            body=json.dumps(state).encode()
            return http_exchange(h,b'POST /api/virtual-devices HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body)[0]
        assert post()==200
        h.connect('kickr6')
        state['trainer']='kickr5'
        assert post()==409
        assert v.read()['trainer']=='bike_pro'
    finally:h.close()
