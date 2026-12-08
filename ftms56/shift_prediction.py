"""Provisional Play shifts; Zwift's absolute ratio remains authoritative."""
from collections import deque
import math

from .gears import TABLES, COMBINATIONS, TOLERANCE


def next_ratio(estimate, ratio, direction):
    """Return a ratio only when every plausible shift style agrees."""
    status=estimate.status(ratio)
    if not status['ratio_matches'] or len(status['candidates'])!=1:return None
    name=status['candidates'][0];table=TABLES[name]
    indices=[i for i,r in enumerate(table) if abs(r-ratio)<TOLERANCE]
    if len(indices)!=1:return None
    i=indices[0]
    sequential=table[max(0,min(len(table)-1,i+direction))]
    if name not in COMBINATIONS:return sequential
    rows=COMBINATIONS[name];_,ring,rear,_,_=rows[i]
    target=max(1,min(12,rear+direction))
    sram=next(r for r,front,pos,_,_ in rows if front==ring and pos==target)
    if status['style_confidence']=='inferred':
        return sram if status['style']=='SRAM-style' else sequential
    return sequential if abs(sequential-sram)<TOLERANCE else None


class ShiftPrediction:
    timeout=.75

    def __init__(self):
        self.enabled=True
        self.pending=[]
        self.authoritative=None
        self.confirmed_target=None
        self.ratio_time=float('-inf')
        self.cooldown_until=0
        self.reason='Waiting for Zwift ratio'
        self.counts=dict(forwarded=0,predicted=0,confirmed=0,corrections=0,timeouts=0,skipped=0,trainer_queued=0,trainer_acked=0)
        self.last_confirmation_ms=None
        self.last_dispatch_ms=None
        self.last_trainer_ack_ms=None
        self.history=deque(maxlen=20)

    @property
    def ratio(self):
        return self.pending[-1]['ratio'] if self.pending else (
            self.confirmed_target if self.confirmed_target is not None else self.authoritative)

    def note(self,kind,**values):
        self.history.append(dict(kind=kind,**values))

    def cancel(self,reason,now,cooldown=0):
        if self.pending:
            self.counts['corrections']+=1
            self.note('restore',ratio=self.authoritative,reason=reason)
        self.pending.clear();self.reason=reason;self.confirmed_target=None
        self.cooldown_until=max(self.cooldown_until,now+cooldown)

    def reset(self,now):
        self.cancel('Session reset',now)
        self.authoritative=None;self.ratio_time=now

    def observe(self,ratio,now):
        previous=self.authoritative
        self.authoritative=ratio;self.ratio_time=now
        if ratio is None or (self.confirmed_target is not None and abs(self.confirmed_target-ratio)>=TOLERANCE):
            self.confirmed_target=None
        if ratio is None:
            self.cancel('Zwift cleared ratio',now);return
        if not self.pending:
            self.reason='Following Zwift';return
        matches=[i for i,p in enumerate(self.pending) if abs(p['ratio']-ratio)<TOLERANCE]
        if matches:
            i=matches[0] if all(p.get('token') for p in self.pending) else matches[-1];p=self.pending[i]
            self.confirmed_target=p['ratio']
            self.last_confirmation_ms=round((now-p['time'])*1000,1)
            self.counts['confirmed']+=i+1
            self.note('confirmed',id=p['id'],ratio=ratio,latency_ms=self.last_confirmation_ms)
            del self.pending[:i+1]
            self.reason='Awaiting Zwift confirmation' if self.pending else 'Confirmed by Zwift'
        elif previous is None or abs(previous-ratio)>=TOLERANCE:
            self.cancel('Zwift ratio differs from prediction',now,cooldown=1)
        # An unchanged ratio may be a periodic report. It cannot confirm a shift;
        # the oldest pending command still expires on its original deadline.

    def expire(self,now):
        if self.pending and now-self.pending[0]['time']>=self.timeout:
            self.counts['timeouts']+=1
            self.cancel('Confirmation timed out; following Zwift',now,cooldown=1)
            return True
        return False

    def press(self,event,estimate,now,ready=True):
        self.counts['forwarded']+=1
        self.last_dispatch_ms=round(max(0,now-event['time'])*1000,1)
        if not self.enabled or not ready or self.authoritative is None:
            self.reason='Prediction disabled or trainer not ready'
        elif not math.isfinite(event['time']) or now-event['time']>.2 or event['time']>now+.01:
            self.reason='Stale controller event'
        elif event['time']<=self.ratio_time:
            self.reason='Zwift reply already arrived'
        elif now<self.cooldown_until:
            self.reason='Resynchronizing with Zwift'
        elif self.pending and self.pending[-1]['direction']!=event['direction'] and not event.get('token'):
            self.cancel('Direction reversal with unconfirmed shifts',now,cooldown=self.timeout)
        else:
            ratio=next_ratio(estimate,self.ratio,event['direction'])
            if ratio is None:self.reason='Gear range or shift style is ambiguous'
            elif abs(ratio-self.ratio)<TOLERANCE:self.reason='At gear limit'
            elif len(self.pending)>=12:self.cancel('Too many unconfirmed shifts',now,cooldown=1)
            else:
                p=dict(id=event['id'],time=event['time'],ratio=ratio,direction=event['direction'],token=event.get('token'))
                self.pending.append(p);self.counts['predicted']+=1
                self.reason='Awaiting Zwift confirmation';self.note('predicted',**p)
                return True
        self.counts['skipped']+=1
        return False

    def status(self):
        return dict(enabled=self.enabled,state=self.reason,authoritative_ratio=self.authoritative,
                    applied_ratio=self.ratio,pending=len(self.pending),counters=dict(self.counts),
                    last_confirmation_ms=self.last_confirmation_ms,last_dispatch_ms=self.last_dispatch_ms,
                    last_trainer_ack_ms=self.last_trainer_ack_ms,
                    history=list(self.history))
