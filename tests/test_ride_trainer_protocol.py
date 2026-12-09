import pytest
from ftms56.protocol import ProtocolError
from ftms56.ride_trainer_protocol import trainer_set,set_response
from ftms56.zwift import State,fields,uint_field as u,bytes_field as b


def test_live_fc82_initial_simulation_and_followup_ratio():
    mid,legacy,payload=trainer_set(bytes.fromhex('3f08011000220c40ec2750bf05588439609003'))
    state=State();assert state.receive(legacy)=='sim'
    assert (state.cw,state.bike_kg,state.rider_kg,state.crr)==(.51,7.03,73,.004)
    mid,legacy,payload=trainer_set(b'\x3f'+u(1,1)+u(2,17)+b(4,u(7,16800)))
    state.receive(legacy);assert state.ratio==1.68
    reply=fields(set_response(mid,0,payload)[1:])
    assert reply[1]==0 and reply[2]==17 and fields(reply[3])[2]==payload


def test_signed_downhill_and_erg_to_sim():
    state=State();state.receive(b'\x04'+u(3,150));assert state.mode=='ERG'
    _,legacy,_=trainer_set(b'\x3f'+b(4,u(5,1199)))
    state.receive(legacy);assert state.grade==-6 and state.mode=='SIM'
    _,legacy,_=trainer_set(bytes.fromhex('3f08011001220728b60238dcb702'))
    state.receive(legacy);assert state.grade==1.55 and state.ratio==3.99
    _,legacy,_=trainer_set(b'\x3f'+b(4,u(2,250)))
    state.receive(legacy);assert state.target_power==250 and state.mode=='ERG'


def test_unknown_fields_and_objects_do_not_get_success():
    for raw in (b'\x3f'+b(4,u(14,100)),b'\x3f'+b(5,u(3,1)),b'\x3f'+b(4,b'')):
        with pytest.raises(ProtocolError):trainer_set(raw)
    assert fields(set_response(9,5)[1:])=={1:5,2:9}


def test_brake_off_does_not_reject_initial_gear_and_grade():
    mid,legacy,payload=trainer_set(bytes.fromhex('3f08011001220928a60338d490027000'))
    state=State();assert state.receive(legacy)=='sim'
    assert state.grade==2.11 and state.ratio==3.49 and mid==1
    mid,legacy,payload=trainer_set(bytes.fromhex('3f0800100222027000'))
    assert mid==2 and legacy is None and fields(payload)=={14:0}
