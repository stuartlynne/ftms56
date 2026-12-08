import json
import pytest
from ftms56.gears import GearEstimate
from ftms56.shift_diagnostics import ShiftDiagnostics


def setup():
    e=GearEstimate();e.update(1.68);d=ShiftDiagnostics();d.observe(1.68,e,0)
    return d,e


def send(d,e,i,t,direction=1):
    d.press(dict(id=i,time=t,direction=direction,side='right'),e,t+.001)


def observe(d,e,r,t):
    e.update(r);d.observe(r,e,t)


def test_displays_and_mean_population_stddev_for_unambiguous_returns():
    d,e=setup()
    send(d,e,1,1);assert d.sent['gear']=='9' and d.returned['gear']=='8'
    observe(d,e,1.86,1.1)
    send(d,e,2,2);observe(d,e,2.04,2.2)
    assert d.statistics()['count']==2
    assert d.statistics()['mean_ms']==150
    assert d.statistics()['stddev_ms']==50
    assert d.returned['gear']=='10' and d.returned['direction']==1
    assert not d.pending
    # Unchanged periodic ratios don't flash or contribute another measurement.
    previous=d.returned.copy();observe(d,e,2.04,2.3)
    assert d.returned==previous and d.n==2


def test_coalesced_unmatched_reversal_and_expired_are_excluded():
    d,e=setup();send(d,e,1,1);send(d,e,2,1.1)
    observe(d,e,2.04,1.2)
    assert d.n==0 and d.excluded['coalesced']==2
    send(d,e,3,2);observe(d,e,2.82,2.1)
    assert d.n==0 and d.excluded['unmatched']==1
    send(d,e,4,3);send(d,e,5,3.1,-1)
    assert not d.pending and d.sent['gear'] is None
    observe(d,e,2.61,3.2)
    send(d,e,6,4);d.status(8)
    assert not d.pending and d.excluded['expired']==1


def test_unknown_gearing_has_no_invented_label_or_latency():
    d,e=setup();observe(d,e,2.1234,1)
    send(d,e,1,2)
    assert d.sent['gear'] is None and not d.pending


def test_recording_preserves_monotonic_input_output_and_settings(tmp_path):
    d,e=setup();d.start(tmp_path,{'fast_release':True})
    path=d.path
    d.note('controller-input',event={'time':1,'fields':{'8':4}})
    send(d,e,1,1);observe(d,e,1.86,1.1);d.stop()
    rows=[json.loads(x) for x in open(path)]
    assert rows[0]['settings']['fast_release'] is True
    assert rows[1]['event']['time']==1
    assert rows[-1]['statistics']['count']==1
    assert not d.status()['recording']
    d.start(tmp_path,{});assert d.path!=path and d.n==0
    d.reset_session();assert d.sent is None and d.actual is None;d.stop()


def test_reply_arriving_before_ipc_is_excluded_not_mislabelled():
    d,e=setup();observe(d,e,1.86,1.1)
    send(d,e,1,1)
    assert d.sent['gear'] is None and d.n==0 and not d.pending


@pytest.mark.parametrize('write_fails,close_fails', [(True,False),(False,True),(True,True)])
def test_recording_io_failure_does_not_interrupt_bridge_shutdown(write_fails,close_fails):
    class FailedRecording:
        close_calls=0

        def write(self,value):
            if write_fails:raise OSError('recording disk full')

        def close(self):
            self.close_calls+=1
            if close_fails:raise OSError('recording flush failed')

    d=ShiftDiagnostics();recording=FailedRecording();d.file=recording
    d.stop()
    assert not d.status()['recording']
    assert d.error==('recording disk full' if write_fails else 'recording flush failed')
    assert recording.close_calls==1
    d.stop()  # Cleanup remains safe after an earlier recording failure.
