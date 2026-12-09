import json
import time
import pytest

from ftms56 import remote_protocol as protocol
from ftms56.remote_client import RemoteClients, ClientLink


@pytest.mark.parametrize('code',['12345678','12345678/12345678','1234567-12345678','abcdefgh-12345678',None,1])
def test_combined_code_requires_both_numeric_halves(code):
    with pytest.raises(ValueError):protocol.split_code(code)


def test_combined_code_preserves_leading_zeros():
    assert protocol.split_code(' 00000001-00000002 ')==('00000001','00000002')


def test_signed_heartbeat_rejects_wrong_key_session_or_changed_body():
    a,b=protocol.new_identity(),protocol.new_identity()
    message=protocol.signed(a['private_key'],{'type':'ping','session':'s','nonce':'n'})
    assert protocol.verified(a['public_key'],message,'s')['nonce']=='n'
    for key,session in ((b['public_key'],'s'),(a['public_key'],'other')):
        with pytest.raises(ValueError):protocol.verified(key,message,session)
    message['body']['nonce']='changed'
    with pytest.raises(ValueError):protocol.verified(a['public_key'],message,'s')


def test_destinations_persist_keys_and_selection_without_exposing_secrets(tmp_path,monkeypatch):
    monkeypatch.setattr(RemoteClients,'_start',lambda self,entry:None)
    path=tmp_path/'coaches.json';manager=RemoteClients(path)
    for code in ('11111111-00000001','22222222-00000001'):
        manager.action({'action':'add','code':code})
    before=json.loads(path.read_text())
    manager.action({'action':'enable','code':'11111111-00000001','enabled':False})
    restored=RemoteClients(path)
    assert restored.entries[0]['private_key']==before[0]['private_key']
    assert not restored.entries[0]['enabled'] and restored.entries[1]['enabled']
    assert 'private_key' not in json.dumps(restored.snapshot())
    restored.pin(restored.entries[0],'first-key')
    with pytest.raises(ValueError,match='identity changed'):restored.pin(restored.entries[0],'changed-key')
    with pytest.raises(ValueError,match='already saved'):restored.action({'action':'add','code':'22222222-00000001'})


def test_status_needs_recent_peer_pong():
    link=ClientLink(None,{})
    link.status='OK';assert not link.snapshot()['ok']
    link.last_pong=time.monotonic();assert link.snapshot()['ok']
    link.last_pong-=protocol.STALE+1;assert not link.snapshot()['ok']


@pytest.mark.parametrize('saved',[None,{},[None],[{'code':'12345678-12345678'}]])
def test_invalid_saved_state_starts_no_connections(tmp_path,monkeypatch,saved):
    started=[]
    monkeypatch.setattr(RemoteClients,'_start',lambda *args:started.append(True))
    path=tmp_path/'coaches.json';path.write_text(json.dumps(saved))
    with pytest.raises(ValueError,match='Invalid saved'):
        RemoteClients(path)
    assert not started


def test_malformed_signed_heartbeat_is_rejected():
    identity=protocol.new_identity()
    for nonce in ([],{},None,'x'*65):
        message=protocol.signed(identity['private_key'],{'type':'ping','session':'s','nonce':nonce})
        with pytest.raises(ValueError,match='nonce'):
            protocol.verified(identity['public_key'],message,'s')
