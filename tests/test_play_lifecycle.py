"""Four state machines: no pairing/sleep timers and no cross-link transitions."""
from ftms56.play_lifecycle import VirtualConnection,VirtualState as V,HardwareConnection,HardwareState as H


def test_four_independent_state_machines_and_single_virtual_session():
    vl,vr=VirtualConnection(),VirtualConnection()
    hl,hr=HardwareConnection(),HardwareConnection()
    vl.transition('advertise',1);vr.transition('advertise',1)
    vr.transition('connect',2);vr.transition('active',3)
    assert vl.state==V.ADVERTISING and vr.state==V.ACTIVE
    assert hl.state==hr.state==H.DISABLED
    hl.transition('connect',4);hl.transition('discover',5);hl.transition('handshake',6);hl.transition('active',7)
    hl.transition('drop',8)
    assert vr.state==V.ACTIVE and vl.state==V.ADVERTISING and hr.state==H.DISABLED
    vr.transition('disconnect',9)
    assert hl.state==H.RECONNECTING and hr.state==H.DISABLED


def test_no_automatic_timeouts_or_sleep_state():
    link=VirtualConnection();link.transition('advertise',0);link.transition('connect',1)
    # Neither machine exposes an inactivity timer/action or a sleeping state.
    assert not hasattr(link,'action') and 'sleeping' not in [s.value for s in V]
    hardware=HardwareConnection();hardware.transition('active',1)
    assert hardware.state==H.ACTIVE
    assert not hasattr(hardware,'action')


def test_healthy_virtual_is_protected_from_manual_retry():
    link=VirtualConnection();link.transition('connect',1);link.transition('active',2)
    assert not link.transition('retry',100) and link.state==V.ACTIVE
    assert not link.transition('advertise',101) and link.state==V.ACTIVE
    link.transition('disconnect',102)
    assert link.state==V.ADVERTISING
