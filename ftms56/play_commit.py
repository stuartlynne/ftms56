"""Whole-press classification and serialized 50 ms Zwift taps."""
from collections import deque


def valid_single_window(value):
    return type(value) is int and value in (0,500,600,700,750,800,900,1000)


class HeldShift:
    def __init__(self, side):
        self.side=side;self.generation=0;self.reset()

    def reset(self):
        self.held=False;self.started=None;self.count=0;self.next_repeat=None
        self.committed=False;self.provisional=[];self.blocked=False

    def cancel(self, held):
        self.reset();self.blocked=held

    def step(self, held, now, rate, delay_ms, maximum, window_ms):
        if self.blocked:
            if not held:self.reset()
            return []
        actions=[]
        if not held:
            if self.held and self.provisional:
                if now-self.started>=window_ms/1000:
                    actions.extend(('send',token) for token in self.provisional)
                else:actions.append(('discard',list(self.provisional)))
            self.reset()
            return actions
        if not self.held:
            self.generation+=1;self.held=True;self.started=now;self.count=1
            self.next_repeat=now+1/rate+delay_ms/1000
            token=f'{self.side}:{self.generation}:1'
            return [('preview',token),('send',token)]
        if not self.committed and now-self.started>=window_ms/1000:
            self.committed=True
            actions.extend(('send',token) for token in self.provisional)
            self.provisional=[]
        if self.count<maximum and now>=self.next_repeat:
            self.count+=1;self.next_repeat=now+1/rate
            token=f'{self.side}:{self.generation}:{self.count}'
            actions.append(('preview',token))
            if self.committed:actions.append(('send',token))
            else:self.provisional.append(token)
        return actions


class ShiftQueue:
    pulse_seconds=.05
    gap_seconds=.05

    def __init__(self):
        self.reset()

    def reset(self):
        self.pending=deque();self.active=None;self.deadline=0.

    @property
    def busy(self):
        return self.active is not None or bool(self.pending)

    def append(self, side, token):
        if len(self.pending)>=128:raise ValueError('Committed shift queue overflow')
        self.pending.append(dict(side=side,token=token,generated=not token.endswith(':1')))

    def tick(self, now):
        if self.active is not None and now>=self.deadline:
            self.active=None;self.deadline=now+self.gap_seconds
        elif self.active is None and self.pending and now>=self.deadline:
            self.active=self.pending.popleft();self.deadline=now+self.pulse_seconds


class ProvisionalShifts:
    """Local-only steps on top of the normal sent/confirmed prediction model."""
    def __init__(self):self.reset()

    def reset(self):self.steps=[]

    def add(self,event):
        if len(self.steps)>=128:self.reset();return
        self.steps.append(dict(token=event['token'],direction=event['direction'],time=event['time']))

    def discard(self,tokens):
        self.steps=[s for s in self.steps if s['token'] not in tokens]

    def sent(self,token):self.discard([token])

    def ratio(self,base,estimate):
        from .shift_prediction import next_ratio
        for step in self.steps:
            if base is None:return None
            base=next_ratio(estimate,base,step['direction'])
        return base

    def expire(self,now):
        if self.steps and now-self.steps[0]['time']>3:self.reset()
