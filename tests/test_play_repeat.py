import pytest

from ftms56.play_repeat import ShiftRepeat


@pytest.mark.parametrize('delay_ms',[50,75,100,125,250,375,425,500,750])
@pytest.mark.parametrize('rate',[5,6,7,8,9])
def test_repeat_rate_hold_reports_release_and_no_catchup(rate,delay_ms):
    r=ShiftRepeat();period=1/rate;first=period+delay_ms/1000
    def step(held,rate,now):return r.step(held,rate,now,delay_ms)
    assert step(True,rate,0)
    assert step(True,rate,.02)  # Another held report must not restart timing.
    assert not step(True,rate,.051)
    assert not step(True,rate,first-.001)
    assert step(True,rate,first)
    assert not step(True,rate,first+.051)
    assert step(True,rate,first+period)  # Subsequent repeats have no extra delay.
    assert not step(False,rate,first+period+.06)
    assert not step(False,rate,10)
    assert step(True,rate,11)
    assert not step(True,rate,20)  # Late wake-up emits one release, no burst.
    assert not step(True,rate,20.01)
    assert step(True,rate,20.051)
    r.reset()
    assert not step(False,rate,30)


def test_off_sends_one_pulse_until_release_and_short_tap_releases_immediately():
    r=ShiftRepeat()
    assert r.step(True,0,0)
    assert not r.step(True,0,.051)
    assert not r.step(True,0,100)
    assert r.count==1
    assert not r.step(False,0,101)
    assert r.step(True,5,102)
    assert not r.step(False,5,102.01)
    assert not r.step(False,5,103)


@pytest.mark.parametrize('rate',[-1,1,2,3,4,10,True,2.5,'5',None])
def test_invalid_rates(rate):
    with pytest.raises(ValueError):ShiftRepeat().step(True,rate,0)


@pytest.mark.parametrize('delay_ms',[50,75,100,125,250,375,425,500,750])
def test_release_during_initial_delay_prevents_repeat(delay_ms):
    r=ShiftRepeat();first=1/9+delay_ms/1000
    assert r.step(True,9,0,delay_ms)
    assert not r.step(True,9,.051,delay_ms)
    assert not r.step(False,9,first-.01,delay_ms)
    assert not r.step(False,9,first+1,delay_ms)
    assert r.deadline is None
    assert r.step(True,9,2,delay_ms)  # A fresh tap always responds immediately.
    assert r.next_press==pytest.approx(2+first)


@pytest.mark.parametrize('delay_ms',[0,49,126,True,75.0,'100',None])
def test_invalid_delay(delay_ms):
    with pytest.raises(ValueError):ShiftRepeat().step(True,9,0,delay_ms)


@pytest.mark.parametrize('rate',[5,6,7,8,9])
def test_half_second_tap_and_rapid_manual_taps_with_long_delay(rate):
    r=ShiftRepeat()
    # A half-second press is still one shift with 500 ms extra delay.
    assert r.step(True,rate,0,500)
    for tick in range(1,50):
        output=r.step(True,rate,tick/100,500)
        assert output == (tick < 5)
    assert not r.step(False,rate,.5,500)
    assert not r.step(False,rate,1,500)
    # This is a hold delay, not a cooldown between manual taps.
    for press in (1.1,1.2,1.3):
        assert r.step(True,rate,press,500)
        assert not r.step(False,rate,press+.03,500)


@pytest.mark.parametrize('cap',[2,3,4,5])
@pytest.mark.parametrize('rate',[5,6,7,8,9])
def test_max_auto_shifts_counts_first_press_and_requires_release(cap,rate):
    r=ShiftRepeat();edges=[];previous=False
    for tick in range(3001):
        now=tick/1000
        output=r.step(True,rate,now,425,cap)
        if output and not previous:edges.append(now)
        previous=output
    assert len(edges)==cap and edges[0]==0
    assert not r.output and r.deadline is None
    assert not r.step(False,rate,4,425,cap)
    assert r.step(True,rate,4.01,425,cap)  # Fresh tap has a fresh budget.
    assert r.count==1


@pytest.mark.parametrize('cap',[0,1,6,True,'3',None])
def test_invalid_max_auto_shifts(cap):
    with pytest.raises(ValueError):ShiftRepeat().step(True,6,0,425,cap)


@pytest.mark.parametrize('duration',[.331,.360,.420,.481,.509,.689,.691,5])
def test_recorded_native_hold_durations_become_one_short_pulse(duration):
    r=ShiftRepeat();edges=[];previous=False
    for tick in range(int(duration*1000)+1):
        output=r.step(True,0,tick/1000)
        if output!=previous:edges.append((tick,output))
        previous=output
    assert edges==[(0,True),(50,False)]
    assert not r.step(False,0,duration+.001)
    assert r.step(True,0,duration+.1)


def test_native_chord_can_exit_to_single_pulse_without_stuck_press():
    r=ShiftRepeat()
    assert r.step(True,0,0)
    assert not r.step(True,0,.06)
    assert r.step(True,0,.1,native=True)
    assert r.step(True,0,10,native=True)
    assert r.step(True,0,10.1)
    assert not r.step(True,0,10.16)
    assert not r.step(True,0,11)
