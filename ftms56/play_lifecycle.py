"""Independent state machines for virtual and physical Play links.

No inactivity timers, pair-wide leases, or automatic sleep decisions. The hardware
side stays enabled until the user disables it. BLE operations can still fail and
retry; those failures never expire a virtual link.
"""
from enum import Enum
import time


class VirtualState(str,Enum):
    OFFLINE='offline'
    ADVERTISING='advertising'
    PAIRING='pairing'
    ACTIVE='active'
    RECOVERING='recovering'


class HardwareState(str,Enum):
    DISABLED='disabled'
    WAITING='waiting for advertisement'
    CONNECTING='connecting'
    DISCOVERING='discovering'
    HANDSHAKING='handshaking'
    ACTIVE='active'
    RECONNECTING='reconnecting'


class StateMachine:
    def __init__(self,state):
        self.state=state
        self.since=time.monotonic()

    def change(self,state,now=None):
        if state==self.state:return False
        self.state=state
        self.since=time.monotonic() if now is None else now
        return True


class VirtualConnection(StateMachine):
    def __init__(self):super().__init__(VirtualState.OFFLINE)

    def transition(self,event,now=None):
        events={'offline':VirtualState.OFFLINE,'advertise':VirtualState.ADVERTISING,
                'connect':VirtualState.PAIRING,'active':VirtualState.ACTIVE,
                'pending':VirtualState.PAIRING,'retry':VirtualState.RECOVERING,
                'disconnect':VirtualState.ADVERTISING}
        if event not in events:raise ValueError('Unknown virtual Play event: '+event)
        if self.state==VirtualState.ACTIVE and event in ('connect','advertise','retry'):
            return False
        if event=='pending' and self.state!=VirtualState.ACTIVE:return False
        if event=='disconnect' and self.state in (VirtualState.OFFLINE,VirtualState.RECOVERING):return False
        return self.change(events[event],now)


class HardwareConnection(StateMachine):
    def __init__(self):super().__init__(HardwareState.DISABLED)

    def transition(self,event,now=None):
        events={'disable':HardwareState.DISABLED,'wait':HardwareState.WAITING,'connect':HardwareState.CONNECTING,
                'discover':HardwareState.DISCOVERING,'handshake':HardwareState.HANDSHAKING,
                'active':HardwareState.ACTIVE,'drop':HardwareState.RECONNECTING}
        if event not in events:raise ValueError('Unknown physical Play event: '+event)
        return self.change(events[event],now)
