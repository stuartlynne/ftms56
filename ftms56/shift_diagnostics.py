"""Observational shift timing; never controls trainer resistance or prediction."""
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time

from .gears import TOLERANCE
from .shift_prediction import next_ratio


class ShiftDiagnostics:
    def __init__(self):
        self.file=None;self.path=None;self.error=None
        self.actual=None;self.expected=None;self.pending=[];self.ratio_time=float('-inf')
        self.sequence=0;self.sent=None;self.returned=None
        self.clear_stats()

    def clear_stats(self):
        self.n=0;self.mean=0.;self.m2=0.;self.last=None
        self.excluded=dict(coalesced=0,unmatched=0,ambiguous=0,expired=0)

    def note(self,kind,**values):
        if self.file:
            try:
                self.file.write(json.dumps(dict(kind=kind,recorded_at=time.monotonic(),**values))+'\n')
            except OSError as exc:
                self.error=str(exc)
                self._close_recording()

    def _close_recording(self):
        recording,self.file=self.file,None
        if recording:
            try:recording.close()
            except OSError as exc:self.error=self.error or str(exc)

    def start(self,directory,settings):
        self.stop();self.clear_stats();self.pending.clear();self.expected=self.actual
        root=Path(directory);root.mkdir(parents=True,exist_ok=True)
        path=root/('shift-test-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')+'.jsonl')
        self.file=path.open('x',buffering=1);self.path=str(path);self.error=None
        self.note('start',utc=datetime.now(timezone.utc).isoformat(),settings=settings)

    def stop(self):
        if self.file:
            self.note('stop',statistics=self.statistics())
            self._close_recording()

    def reset_session(self):
        self.pending.clear();self.actual=self.expected=None;self.ratio_time=float('-inf')
        self.sent=self.returned=None
        self.note('session-reset')

    def display(self,ratio,estimate,direction,now):
        self.sequence+=1
        status=estimate.status(ratio)
        return dict(id=self.sequence,time=now,direction=direction,ratio=ratio,
                    gear=status['gear_label'] if status['ratio_matches'] else None,
                    inferred=True)

    def press(self,event,estimate,now):
        self.expire(now)
        direction=event['direction']
        if event['time']<=self.ratio_time:
            self.excluded['ambiguous']+=1
            self.sent=self.display(None,estimate,direction,event['time'])
            self.note('shift-sent-late-ipc',event=event)
            return
        if self.pending and self.pending[-1]['direction']!=direction and not event.get('token'):
            self.excluded['ambiguous']+=len(self.pending);self.pending.clear();self.expected=None
        ratio=next_ratio(estimate,self.expected,direction) if self.expected is not None else None
        self.sent=self.display(ratio,estimate,direction,event['time'])
        self.note('shift-sent',event=event,display=self.sent)
        if ratio is not None and self.expected is not None and abs(ratio-self.expected)>=TOLERANCE:
            self.pending.append(dict(id=event['id'],time=event['time'],ratio=ratio,direction=direction,token=event.get('token')))
        else:self.excluded['ambiguous']+=1
        self.expected=ratio

    def observe(self,ratio,estimate,now):
        self.expire(now)
        previous=self.actual;self.actual=ratio;self.ratio_time=now
        changed=ratio is not None and (previous is None or abs(ratio-previous)>=TOLERANCE)
        if changed:
            direction=0 if previous is None else (1 if ratio>previous else -1)
            self.returned=self.display(ratio,estimate,direction,now)
        matches=[i for i,p in enumerate(self.pending) if ratio is not None and abs(p['ratio']-ratio)<TOLERANCE]
        if changed and (len(matches)==1 or (matches and all(p.get('token') for p in self.pending))):
            i=matches[0];p=self.pending[i];latency=(now-p['time'])*1000
            # Coalesced responses have no individual arrival times for the skipped shifts.
            if i==0 and latency>=0:
                self.n+=1;delta=latency-self.mean;self.mean+=delta/self.n
                self.m2+=delta*(latency-self.mean);self.last=latency
                self.note('shift-matched',id=p['id'],latency_ms=latency,ratio=ratio)
            else:
                self.excluded['coalesced']+=i+1
                self.note('shift-coalesced',ids=[p['id'] for p in self.pending[:i+1]],ratio=ratio)
            del self.pending[:i+1]
        elif changed and previous is not None:
            self.excluded['unmatched']+=1;self.pending.clear()
        if not self.pending:self.expected=ratio
        self.note('zwift-ratio',time=now,ratio=ratio,changed=changed)

    def expire(self,now):
        if self.pending and now-self.pending[0]['time']>3:
            self.excluded['expired']+=len(self.pending);self.pending.clear();self.expected=self.actual

    def statistics(self):
        return dict(count=self.n,mean_ms=round(self.mean,2) if self.n else None,
                    stddev_ms=round(math.sqrt(self.m2/self.n),2) if self.n else None,
                    last_ms=round(self.last,2) if self.last is not None else None,
                    excluded=dict(self.excluded))

    def status(self,now=None):
        now=time.monotonic() if now is None else now
        self.expire(now)
        return dict(now=now,sent=self.sent,returned=self.returned,statistics=self.statistics(),
                    recording=self.file is not None,path=self.path,error=self.error,pending=len(self.pending))
