"""Independent key derivation, authenticated forwarding and byte preservation."""
import asyncio
import hashlib
import hmac
from types import SimpleNamespace

import pytest
pytest.importorskip('cryptography')
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

from ftms56.play_protocol import ButtonMapper, Session, Endpoint, swap_buttons
from ftms56.protocol import ProtocolError
from ftms56.zwift import fields, uint_field, bytes_field


def test_key_material_matches_independent_rfc5869_and_counter_bytes():
    from cryptography.hazmat.primitives.asymmetric import ec
    host,device=Session(),Session()
    secret=host.private.exchange(ec.ECDH(),device.private.public_key())
    salt=device.public+host.public
    prk=hmac.digest(salt,secret,'sha256')
    block=hmac.digest(prk,b'\x01','sha256')
    material=block+hmac.digest(prk,block+b'\x02','sha256')[:4]
    host.establish(device.public,peripheral=False)
    counter=b'\x04\x03\x02\x01'
    wire=host.encrypt(counter,b'\x15')
    assert wire[:4]==counter
    assert AESCCM(material[:32],tag_length=4).decrypt(material[32:]+counter,wire[4:],None)==b'\x15'


def test_independent_endpoints_forward_both_directions_without_sharing_sessions():
    app,virtual,hardware,physical=Endpoint(),Endpoint(),Endpoint(),Endpoint()
    app.accept_device(virtual.accept_host(app.hello()))
    hardware.accept_device(physical.accept_host(hardware.hello()))
    value=virtual.decrypt(app.encrypt(b'\x12haptic'))
    assert physical.decrypt(hardware.encrypt(value))==b'\x12haptic'
    value=hardware.decrypt(physical.encrypt(b'\x15'))
    assert app.decrypt(virtual.encrypt(value))==b'\x15'
    broken=bytearray(physical.encrypt(b'\x15'));broken[-1]^=1
    with pytest.raises(InvalidTag):hardware.decrypt(bytes(broken))
    old_virtual=virtual.session
    hardware=Endpoint()  # Hardware reconnect cannot alter the virtual key or counter.
    hardware.accept_device(physical.accept_host(hardware.hello()))
    assert virtual.session is old_virtual
    assert app.decrypt(virtual.encrypt(b'\x15'))==b'\x15'


def test_swap_preserves_unknown_fields_navigation_and_release():
    extra=bytes_field(40,b'opaque\x00\xff')
    message=b'\x07'+uint_field(1,1)+extra+uint_field(2,0)+uint_field(7,1)+uint_field(8,119)+uint_field(9,155)
    mapped=swap_buttons(message,'left',shift_field=7)
    decoded=fields(mapped[1:])
    assert decoded[7]==0 and decoded[8]==0
    assert decoded[9]==155 and decoded[2]==0 and extra in mapped
    release=swap_buttons(b'\x07'+uint_field(7,1)+uint_field(8,0),'left',shift_field=7)
    assert fields(release[1:])=={7:1,8:0}
    for side,expected in [('left',199),('right',200)]:
        pressed=swap_buttons(b'\x07'+uint_field(7,0)+uint_field(8,0),side,shift_field=7)
        assert fields(pressed[1:])=={7:1,8:expected}
    assert swap_buttons(b'\x15','left')==b'\x15'
    with pytest.raises(ProtocolError):swap_buttons(b'\x07'+uint_field(8,0),'left',shift_field=7)


@pytest.mark.parametrize('side,steering,braking', [('left',199,200), ('right',200,199)])
def test_recorded_brake_direction_is_preserved_and_never_generates_shift(side,steering,braking):
    mapper=ButtonMapper(side,threshold=50,release_threshold=30)
    extra=uint_field(7,0)+uint_field(9,0)+bytes_field(40,b'opaque')
    def sample(paddle,shoulder=1):
        result=mapper.map(b'\x07'+uint_field(6,shoulder)+uint_field(8,paddle)+extra)
        assert result.endswith(extra)
        return fields(result[1:])
    assert sample(steering)[6]==0
    brake=sample(braking)
    assert brake[6]==1 and brake[8]==braking and not mapper.pressed
    # Even a small opposite-direction movement releases a held virtual shift.
    sample(steering)
    assert sample(2 if side=='left' else 1)[6]==1
    # Brake takes priority over the opposing synthetic steering on this paddle.
    both=sample(braking,shoulder=0)
    assert both[6]==1 and both[8]==braking
    assert sample(0)[8]==0


@pytest.mark.parametrize('side,direction', [('left',-1), ('right',1)])
def test_paddle_hysteresis_hold_release_and_simultaneous_small_button(side,direction):
    mapper=ButtonMapper(side,shift_field=7)
    other=uint_field(6,0)+uint_field(9,77)+bytes_field(40,b'unchanged')
    def sample(amount,shift=1):
        steer=direction*amount
        encoded=(steer<<1)^(steer>>31)
        result=mapper.map(b'\x07'+uint_field(7,shift)+uint_field(8,encoded)+other)
        assert result.endswith(other)
        return fields(result[1:])
    # Jitter below the press threshold cannot press; once held, crossing the
    # press threshold again cannot generate releases and extra rising edges.
    for amount,expected in [(0,1),(29,1),(30,0),(29,0),(31,0),(21,0),(20,1),(29,1)]:
        assert sample(amount)[7]==expected
    both=sample(70,shift=0)
    assert both[7]==0 and both[8]==(199 if side=='left' else 200)
    assert mapper.map(b'\x15')==b'\x15' and mapper.pressed
    assert sample(0,shift=0)[7]==1  # Paddle release does not release small-button steering.
    assert sample(0)[8]==0
    sample(70)
    mapper.reset()
    assert sample(25)[7]==1  # No held shift survives a physical reconnect.


def test_mapper_sides_are_independent_and_thresholds_are_validated():
    left,right=ButtonMapper('left',shift_field=7),ButtonMapper('right',shift_field=7)
    left.map(b'\x07'+uint_field(7,1)+uint_field(8,119))
    assert left.pressed and not right.pressed
    for settings in ({'threshold':True},{'threshold':101},{'release_threshold':30},
                     {'release_threshold':-1},{'release_threshold':False}):
        with pytest.raises(ValueError):ButtonMapper('left',**settings)


@pytest.mark.parametrize('side,steering', [('left',199), ('right',200)])
def test_field6_shoulder_mapping_preserves_field7_power(side,steering):
    mapper=ButtonMapper(side)
    def sample(shoulder,paddle,power=1):
        message=b'\x07'+uint_field(6,shoulder)+uint_field(7,power)+uint_field(8,paddle)+uint_field(9,0)
        return fields(mapper.map(message)[1:])
    assert sample(1,steering)=={6:0,7:1,8:0,9:0}
    assert sample(1,0)=={6:1,7:1,8:0,9:0}
    assert sample(0,0)=={6:1,7:1,8:steering,9:0}
    assert sample(1,0,power=0)=={6:1,7:0,8:0,9:0}


def test_labelled_left_capture_with_light_paddle_calibration():
    # User-labelled capture, 2026-11-03: shoulder is field 6; light paddle
    # presses produced field-8 wire values 7, 11, 23, 31 (-4,-6,-12,-16).
    mapper=ButtonMapper('left',threshold=3,release_threshold=1)
    def sample(shoulder,steer):
        return fields(mapper.map(b'\x07'+uint_field(6,shoulder)+uint_field(7,1)+
                                 uint_field(8,steer)+uint_field(9,0))[1:])
    assert sample(0,0)=={6:1,7:1,8:199,9:0}
    assert sample(1,0)=={6:1,7:1,8:0,9:0}
    for steer in (7,11,23,31):
        assert sample(1,steer)=={6:0,7:1,8:0,9:0}
        assert sample(1,0)=={6:1,7:1,8:0,9:0}



@pytest.mark.parametrize('side,direction',[('left',-1),('right',1)])
@pytest.mark.parametrize('fast',[False,True])
def test_fast_release_preserves_press_threshold_and_other_fields(side,direction,fast):
    mapper=ButtonMapper(side,threshold=3,release_threshold=1,fast_release=fast)
    extra=uint_field(7,0)+uint_field(9,77)+bytes_field(40,b'opaque')
    def sample(magnitude):
        value=direction*magnitude
        result=mapper.map(b'\x07'+uint_field(6,1)+uint_field(8,(value<<1)^(value>>31))+extra)
        assert result.endswith(extra)
        return fields(result[1:])[6]
    assert sample(2)==1  # Neither mode presses below 3.
    assert sample(3)==0
    assert sample(4)==0
    assert sample(2)==(1 if fast else 0)
    assert sample(2)==(1 if fast else 0)
    assert sample(1)==1
    assert sample(3)==0  # New intentional press remains immediate.
    assert sample(0)==1
    mapper.fast_release=False
    assert mapper.effective_release_threshold==1


@pytest.mark.parametrize('value',[0,1,'true',None])
def test_fast_release_requires_boolean(value):
    with pytest.raises(ValueError,match='boolean'):
        ButtonMapper('left',fast_release=value)


def test_higher_thresholds_recognize_recorded_nonzero_release_dip():
    def count(press,release):
        mapper=ButtonMapper('right',threshold=press,release_threshold=release)
        states=[]
        for magnitude in (0,100,100,24,100,100,0):
            states.append(fields(mapper.map(b'\x07'+uint_field(6,1)+uint_field(8,magnitude*2))[1:])[6]==0)
        return sum(pressed and (i==0 or not states[i-1]) for i,pressed in enumerate(states))
    assert count(3,1)==1
    assert count(50,30)==2
