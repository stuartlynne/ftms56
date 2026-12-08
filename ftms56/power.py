"""Read-only BLE Cycling Power meter and explicit trainer/meter power selection.

Cycling Power Measurement follows Bluetooth SIG GATT Specification Supplement
2026-09-09 section 3.75. No meter calibration/control writes are issued.
"""

from collections import deque
import struct
import time

from .protocol import (BIKE_DATA, POWER_DATA, CYCLING_POWER, CHARACTERISTICS, READ,
                       SUBSCRIBE, NOTIFY, Decoder, Packet, ProtocolError,
                       bluetooth_uuid, characteristics)

POWER_FEATURE = bluetooth_uuid(0x2A65)
SENSOR_LOCATION = bluetooth_uuid(0x2A5D)


def cycling_power(data):
    """Validate optional fields before accepting instantaneous signed watts."""
    if len(data) < 4:
        raise ProtocolError('short Cycling Power Measurement')
    flags, watts = struct.unpack_from('<Hh', data)
    offset, fields = 4, {}
    for bit, size, name in ((0,1,'balance'),(2,2,'torque'),(4,6,'wheel'),(5,4,'crank'),
                           (6,4,'force'),(7,4,'extreme_torque'),(8,3,'angles'),
                           (9,2,'top'),(10,2,'bottom'),(11,2,'energy')):
        if flags & (1 << bit):
            if offset+size > len(data):
                raise ProtocolError('truncated Cycling Power Measurement field')
            fields[name] = data[offset:offset+size]
            offset += size
    return watts, fields


def cycling_with_power(data, watts):
    """Keep trainer revolutions; omit its force, torque, balance and energy."""
    _, fields = cycling_power(data or b'\x00\x00\x00\x00')
    flags = (16 if 'wheel' in fields else 0) | (32 if 'crank' in fields else 0)
    return struct.pack('<Hh', flags, watts) + fields.get('wheel', b'') + fields.get('crank', b'')


def bike_with_power(data, watts):
    """Replace/omit instantaneous power and remove trainer average power/energy.

    All other fields remain byte-for-byte trainer measurements. A meter update
    can use a fresh trainer frame, or a power-only continuation when unavailable.
    """
    if data is None:
        return struct.pack('<Hh', 0x41, watts) if watts is not None else None
    if len(data) < 2:
        raise ProtocolError('short Indoor Bike Data')
    flags, = struct.unpack_from('<H', data)
    offset, before, after = 2, bytearray(), bytearray()
    for bit, size in ((None,2),(1,2),(2,2),(3,2),(4,3),(5,2),(6,2),(7,2),
                      (8,5),(9,1),(10,1),(11,2),(12,2)):
        present = not flags & 1 if bit is None else flags & (1 << bit)
        if present:
            if offset+size > len(data):
                raise ProtocolError('truncated Indoor Bike Data field')
            if bit not in (6,7,8):
                (before if bit is None or bit < 6 else after).extend(data[offset:offset+size])
            offset += size
    clean_flags = flags & ~(64 | 128 | 256)
    if watts is not None:
        clean_flags |= 64
    return struct.pack('<H', clean_flags) + before + (struct.pack('<h', watts) if watts is not None else b'') + after


class PowerReading:
    def __init__(self):
        self.power = None
        self.updated = None
        self.samples = deque(maxlen=100)
        self.stable_since = None

    def observe(self, watts, now):
        if not self.fresh(now):
            self.stable_since = now
        self.power, self.updated = watts, now
        self.samples.append(now)

    def fresh(self, now, max_age=None):
        if self.updated is None:
            return False
        period = (self.samples[-1]-self.samples[0])/(len(self.samples)-1) if len(self.samples)>1 else 1
        limit = max_age if max_age is not None else max(.35, min(2.5, period*2.5))
        return now-self.updated <= limit

    def status(self, now):
        recent = [t for t in self.samples if now-t <= 10]
        hz = (len(recent)-1)/(recent[-1]-recent[0]) if len(recent)>1 and recent[-1]>recent[0] else None
        return dict(power=self.power, age_s=None if self.updated is None else round(now-self.updated, 3),
                    hz=None if hz is None else round(hz, 2))


class PowerMux:
    def __init__(self):
        self.trainer, self.meter = PowerReading(), PowerReading()
        self.active = None

    def select(self, primary, trainer_connected, meter_connected, now, enabled=True):
        sources = dict(trainer=self.trainer, meter=self.meter)
        connected = dict(trainer=trainer_connected, meter=meter_connected)
        healthy = lambda name: connected[name] and sources[name].fresh(now, 5 if not enabled else None)
        preferred = sources[primary]
        if healthy(primary) and (self.active in (None,primary) or
                preferred.stable_since is not None and now-preferred.stable_since>=1 and len(preferred.samples)>=3):
            self.active=primary
        elif self.active is None or not healthy(self.active):
            other='meter' if primary=='trainer' else 'trainer'
            self.active=other if healthy(other) else primary if healthy(primary) else None
        return self.active, sources[self.active].power if self.active else None


class MeterConnection:
    """Nonblocking private GATT peer; failures never tear down the trainer."""
    def __init__(self, address, adapter, emit, timeout=35):
        self.address, self.adapter, self.emit, self.timeout = address, adapter, emit, timeout
        self.worker = None
        self.ready = False
        self.error = None
        self.feature_hex = None
        self.location = None
        self.cadence = None
        self.crank = None
        self.crank_seen = None
        self.reading = PowerReading()
        self.revision = 0
        self.next_connect = 0
        self.backoff = .5
        self.current = None
        self.queue = deque()
        self.sequence = 0
        self.out = bytearray()
        self.decoder = Decoder()
        self.connect_deadline = 0
        self.partial_since = None

    def close(self):
        if self.worker:
            self.worker.close()
            self.worker = None
        self.ready = False

    def fail(self, message, now):
        self.close()
        self.error = message
        self.next_connect = now+self.backoff
        self.backoff = min(10,self.backoff*2)
        self.current = None
        self.queue.clear()
        self.out.clear()
        self.decoder = Decoder()
        self.partial_since = None
        self.crank = self.crank_seen = self.cadence = None

    def measurement(self, data, now):
        watts, fields = cycling_power(data)
        if 'crank' in fields:
            current=struct.unpack('<HH', fields['crank'])
            if self.crank is not None:
                revs=(current[0]-self.crank[0]) & 0xffff
                ticks=(current[1]-self.crank[1]) & 0xffff
                if revs and ticks:
                    rpm=60*1024*revs/ticks
                    self.cadence=rpm if rpm<=300 else None
                    self.crank_seen=now
                elif self.crank_seen is not None and now-self.crank_seen>3:
                    self.cadence=0
            self.crank=current
        self.reading.observe(watts,now)
        self.revision += 1
        self.emit(data,now)

    def packet(self, packet, now):
        from .ble import READY
        if packet.op==0:
            if packet.code or packet.body!=READY or self.current or self.queue or self.ready:
                raise ProtocolError('Power meter BLE helper: '+packet.body.decode(errors='replace'))
            self.queue.append(Packet(CHARACTERISTICS,body=CYCLING_POWER))
            return
        if packet.op==NOTIFY:
            if packet.uuid==POWER_DATA:
                self.measurement(packet.value,now)
            return
        if self.current is None or packet.op!=self.current.op or packet.seq!=self.current.seq:
            raise ProtocolError('power meter reply does not match request')
        request,self.current = self.current,None
        if not packet.code and packet.uuid!=request.uuid:
            raise ProtocolError('power meter reply UUID mismatch')
        if request.op==CHARACTERISTICS:
            if packet.code:
                raise ProtocolError('device lacks Cycling Power service')
            chars=characteristics(packet.body)
            if not chars.get(POWER_DATA,0) & 4:
                raise ProtocolError('device lacks Cycling Power Measurement notifications')
            self.queue.append(Packet(SUBSCRIBE,body=POWER_DATA+b'\x01'))
            for uuid in (POWER_FEATURE,SENSOR_LOCATION):
                if chars.get(uuid,0) & 1:
                    self.queue.append(Packet(READ,body=uuid))
        elif request.op==SUBSCRIBE:
            if packet.code:
                raise ProtocolError('power meter rejected measurement subscription')
            self.ready,self.error,self.backoff = True,None,.5
        elif not packet.code:
            if request.uuid==POWER_FEATURE and len(packet.value)==4:
                self.feature_hex=packet.value.hex()
            elif request.uuid==SENSOR_LOCATION and len(packet.value)==1:
                self.location=packet.value[0]

    def tick(self, now):
        try:
            if self.worker is None:
                if now<self.next_connect:
                    return
                from .ble import BleWorker
                self.worker=BleWorker(self.address,self.adapter,self.timeout)
                self.worker.sock.setblocking(False)
                self.connect_deadline=now+self.timeout+2
            if not self.ready and now>=self.connect_deadline:
                raise TimeoutError('power meter BLE connection timed out')
            for _ in range(4):
                try:
                    data=self.worker.sock.recv(65536)
                except BlockingIOError:
                    break
                if not data:
                    raise ConnectionError('power meter BLE disconnected')
                for packet in self.decoder.feed(data):
                    self.packet(packet,now)
                if self.decoder.buffer and self.partial_since is None:
                    self.partial_since=now
                elif not self.decoder.buffer:
                    self.partial_since=None
            if self.partial_since is not None and now-self.partial_since>5:
                raise TimeoutError('partial power meter frame timed out')
            if self.current and now>=self.request_deadline:
                raise TimeoutError('power meter GATT request timed out')
            if self.current is None and self.queue:
                p=self.queue.popleft()
                self.sequence=(self.sequence+1)%256
                self.current=Packet(p.op,self.sequence,body=p.body)
                self.request_deadline=now+5
                self.out.extend(self.current.encode())
            if self.out:
                try:
                    sent=self.worker.sock.send(self.out)
                    if not sent:
                        raise ConnectionError('power meter helper write closed')
                    del self.out[:sent]
                except BlockingIOError:
                    pass
        except (OSError,ProtocolError,ValueError) as exc:
            self.fail(f'{type(exc).__name__}: {exc}',now)

    def status(self, now):
        return dict(address=self.address,adapter=self.adapter,connected=self.ready,error=self.error,
                    feature_hex=self.feature_hex,sensor_location=self.location,
                    cadence=self.cadence,**self.reading.status(now))
