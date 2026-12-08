import pytest
from ftms56.play_commit import HeldShift, ShiftQueue, ProvisionalShifts, valid_single_window
from ftms56.gears import GearEstimate


def test_721ms_single_discards_both_provisional_repeats():
    h=HeldShift('right')
    def step(held,t):return h.step(held,t,5,250,3,750)
    assert step(True,0)==[('preview','right:1:1'),('send','right:1:1')]
    assert step(True,.461)==[('preview','right:1:2')]
    assert step(True,.670)==[('preview','right:1:3')]
    assert step(False,.721)==[('discard',['right:1:2','right:1:3'])]
    assert step(False,1)==[]


@pytest.mark.parametrize('released',[False,True])
def test_hold_commits_entire_burst_and_release_never_undoes(released):
    h=HeldShift('left')
    def step(held,t):return h.step(held,t,5,250,3,750)
    step(True,0);step(True,.451);step(True,.655)
    assert step(not released,.751)==[('send','left:1:2'),('send','left:1:3')]
    assert step(False,.782)==[]


def test_hold_future_repeats_commit_at_rate_with_cap_and_new_press_resets():
    h=HeldShift('right')
    def step(held,t):return h.step(held,t,5,250,5,750)
    step(True,0);step(True,.451);step(True,.655);step(True,.751)
    assert step(True,.86)==[('preview','right:1:4'),('send','right:1:4')]
    assert step(True,1.07)==[('preview','right:1:5'),('send','right:1:5')]
    assert step(True,10)==[]
    assert step(False,11)==[]
    assert step(True,12)==[('preview','right:2:1'),('send','right:2:1')]


def test_global_queue_keeps_50ms_press_and_50ms_release_across_sides():
    q=ShiftQueue();q.append('right','right:1:2');q.append('left','left:1:1')
    q.tick(0);assert q.active['side']=='right'
    q.tick(.049);assert q.active['side']=='right'
    q.tick(.05);assert q.active is None
    q.tick(.099);assert q.active is None
    q.tick(.101);assert q.active['side']=='left'
    q.tick(.152);assert q.active is None
    assert not q.busy


def test_stall_does_not_burst_or_skip_release_and_reset_clears_queue():
    q=ShiftQueue();q.append('right','right:1:2');q.append('right','right:1:3');q.tick(0)
    q.tick(5);assert q.active is None and len(q.pending)==1
    q.tick(5.01);assert q.active is None
    q.reset();q.tick(6);assert not q.busy


def test_overlay_rolls_back_whole_press_and_dispatch_does_not_double_apply():
    e=GearEstimate();e.update(1.68);p=ProvisionalShifts()
    for n in (2,3):p.add(dict(token=str(n),direction=1,time=.1*n))
    assert p.ratio(1.86,e)==2.22
    p.sent('2');assert p.ratio(2.04,e)==2.22
    p.discard(['2','3']);assert p.ratio(1.86,e)==1.86
    p.add(dict(token='4',direction=-1,time=0));p.expire(4)
    assert not p.steps


def test_window_validation():
    assert all(valid_single_window(v) for v in (0,500,600,700,750,800,900,1000))
    assert not any(valid_single_window(v) for v in (True,False,500.,'750',150,None))


def test_cancel_does_not_rearm_a_paddle_still_physically_held():
    h=HeldShift('left');h.step(True,0,5,250,3,750);h.cancel(True)
    assert h.step(True,2,5,250,3,750)==[]
    assert h.step(False,3,5,250,3,750)==[]
    assert h.step(True,4,5,250,3,750)==[('preview','left:2:1'),('send','left:2:1')]
