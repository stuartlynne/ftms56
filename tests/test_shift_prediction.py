import pytest
from ftms56.gears import GearEstimate
from ftms56.shift_prediction import ShiftPrediction,next_ratio


def model(ratio=1.68):
    e=GearEstimate();e.update(ratio)
    p=ShiftPrediction();p.observe(ratio,0)
    return p,e


def press(p,e,number,at,direction=1):
    return p.press(dict(id=number,time=at,direction=direction),e,at+.001)


def test_multiple_pending_confirmations_do_not_roll_back_newer_shifts():
    p,e=model()
    assert press(p,e,1,.1) and p.ratio==1.86
    assert press(p,e,2,.2) and p.ratio==2.04
    p.observe(1.8599,.22)
    assert p.authoritative==1.8599 and p.ratio==2.04 and len(p.pending)==1
    p.observe(2.04,.24)
    assert not p.pending and p.counts['confirmed']==2
    assert p.last_confirmation_ms==40


def test_coalesced_confirmation_and_mismatch_reconcile_to_actual_ratio():
    p,e=model();press(p,e,1,.1);press(p,e,2,.2)
    p.observe(2.04,.3)
    assert p.counts['confirmed']==2 and not p.pending
    assert press(p,e,3,.4)
    p.observe(2.61,.45)
    assert p.ratio==2.61 and not p.pending and p.counts['corrections']==1
    assert not press(p,e,4,.5)  # Cooldown prevents a correction/prediction fight.


def test_unchanged_report_does_not_extend_confirmation_deadline():
    p,e=model();press(p,e,1,.1)
    p.observe(1.68,.7)
    assert p.pending
    assert p.expire(.851)
    assert p.ratio==1.68 and p.counts['timeouts']==1
    assert not p.pending


def test_stale_and_already_confirmed_events_do_not_double_shift():
    p,e=model()
    event=dict(id=1,time=.1,direction=1)
    p.observe(1.86,.15)
    assert not p.press(event,e,.16)
    assert not p.press(dict(id=2,time=.3,direction=1),e,.6)
    assert p.ratio==1.86 and not p.pending


def test_reversal_chord_disabled_and_session_reset():
    p,e=model();press(p,e,1,.1)
    assert not press(p,e,2,.2,-1)
    assert not p.pending and p.ratio==1.68
    assert press(p,e,3,2)
    p.cancel('Both paddles held',2.01)
    assert not p.pending
    p.enabled=False
    assert not press(p,e,4,3)
    p.enabled=True
    assert press(p,e,5,4)
    p.reset(4.01)
    assert not p.pending and p.ratio is None


def test_ambiguous_preset_or_style_waits_for_zwift_and_sram_uses_rear_position():
    e=GearEstimate();e.update(3)
    assert next_ratio(e,3,1) is None
    e=GearEstimate();e.update(48/17)
    assert len(e.candidates)==1
    assert next_ratio(e,48/17,1) is None
    e.style='SRAM-style';e.style_evidence=True
    assert next_ratio(e,48/17,1)==48/15
    e.style='Sequential'
    assert next_ratio(e,48/17,1)==35/12


def test_limits_unknown_ratios_and_not_ready():
    p,e=model(5.49)
    assert not press(p,e,1,.1) and not p.pending
    e.update(2.1234)
    assert next_ratio(e,2.1234,1) is None
    p,e=model()
    assert not p.press(dict(id=1,time=.1,direction=1),e,.1,ready=False)


def test_matching_wire_rounding_keeps_applied_target_until_actual_gear_differs():
    p,e=model();press(p,e,1,.1)
    p.observe(1.8599,.2)
    assert p.authoritative==1.8599 and p.ratio==1.86 and not p.pending
    p.observe(1.8599,.3)
    assert p.ratio==1.86
    p.observe(2.04,.4)
    assert p.ratio==2.04 and p.confirmed_target is None


def test_serialized_committed_reversals_match_in_order_even_with_repeated_ratios():
    p,e=model()
    for n,direction in [(1,1),(2,-1),(3,1)]:
        assert p.press(dict(id=n,time=n*.01,direction=direction,token=str(n)),e,n*.01+.001)
    assert p.ratio==1.86 and len(p.pending)==3
    p.observe(1.8599,.1);assert len(p.pending)==2 and p.ratio==1.86
    p.observe(1.68,.2);assert len(p.pending)==1 and p.ratio==1.86
    p.observe(1.8599,.3);assert not p.pending and p.counts['confirmed']==3
