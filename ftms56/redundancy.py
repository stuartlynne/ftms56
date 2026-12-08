"""Hot TCP/BLE upstreams behind one stable, private Direct Connect socket.

Only one link owns control. The standby subscribes to measurements without
requesting FTMS control or writing circumference. All I/O lives in a helper so
BLE discovery, reconnects and control recovery cannot block downstream traffic.
"""

import asyncio
from collections import deque
import json
import logging
import signal
import socket
import subprocess
import sys
import time

from .protocol import (BIKE_DATA, POWER_DATA, CONTROL, WAHOO_CONTROL, FTMS, CYCLING_POWER,
                       DISCOVER, CHARACTERISTICS, READ, WRITE, SUBSCRIBE, NOTIFY,
                       Decoder, Packet, ProtocolError, bluetooth_uuid, characteristics, service_uuids)

READY = b"Redundant upstream ready"
STATUS = b"upstreams:"
SERIAL = bluetooth_uuid(0x2A25)
LOG = logging.getLogger(__name__)


class Link:
    def __init__(self, name, endpoint, notify, timeout=2):
        self.name, self.endpoint, self.notify, self.timeout = name, endpoint, notify, timeout
        self.writer = None
        self.ready = False
        self.serial = None
        self.services = []
        self.chars = {}
        self.pending = None
        self.sequence = 0
        self.lock = asyncio.Lock()
        self.samples = {u: deque(maxlen=100) for u in (BIKE_DATA, POWER_DATA)}
        self.latest = {}
        self.since = None
        self.stable_since = None
        self.error = None
        self.generation = 0
        self.worker = None

    async def request(self, packet):
        async with self.lock:
            if self.writer is None:
                raise ConnectionError(f"{self.name} disconnected")
            self.sequence = (self.sequence + 1) % 256
            p = Packet(packet.op, self.sequence, packet.code, packet.body)
            future = asyncio.get_running_loop().create_future()
            # The dispatcher waits for BOTH reply and exact command indication.
            self.pending = dict(packet=p, future=future, reply=None, indication=None)
            try:
                self.writer.write(p.encode())
                await self.writer.drain()
                return await asyncio.wait_for(future, self.timeout)
            finally:
                self.pending = None

    def packet(self, p):
        r = self.pending
        if p.op == NOTIFY:
            now = time.monotonic()
            if p.uuid in self.samples:
                if p.uuid == BIKE_DATA and (not self.samples[p.uuid] or not self.fresh(now)):
                    self.stable_since = now
                self.samples[p.uuid].append(now)
                self.latest[p.uuid] = (now, p)
            if r:
                command = r['packet']
                expected = None
                if command.op == WRITE and command.uuid == CONTROL:
                    if p.uuid == CONTROL and p.value[:2] == b'\x80' + command.value[:1] and len(p.value) == 3:
                        expected = p
                elif command.op == WRITE and command.uuid == WAHOO_CONTROL and command.value[:1] == b'\x48':
                    if p.uuid == WAHOO_CONTROL:
                        if p.value != b'\x01\x48\x01\x00' + command.value[1:]:
                            raise ProtocolError('Wahoo control did not confirm circumference')
                        expected = p
                if expected:
                    r['indication'] = expected
            self.notify(self, p)
        else:
            if not r or p.seq != r['packet'].seq or p.op != r['packet'].op:
                raise ProtocolError('unexpected upstream response')
            if not p.code and p.op != DISCOVER and p.uuid != r['packet'].uuid:
                raise ProtocolError('upstream response UUID mismatch')
            r['reply'] = p
        if r and r['reply'] is not None:
            command = r['packet']
            indication_needed = command.op == WRITE and (command.uuid == CONTROL or
                (command.uuid == WAHOO_CONTROL and command.value[:1] == b'\x48'))
            if (r['reply'].code or not indication_needed or r['indication'] is not None) and not r['future'].done():
                r['future'].set_result((r['reply'], r['indication']))

    async def read(self, reader, ble=False):
        decoder = Decoder()
        waiting = ble
        while data := await reader.read(65536):
            for p in decoder.feed(data):
                if p.op == 0:
                    from .ble import READY as BLE_READY
                    if not waiting or p.code or p.body != BLE_READY:
                        raise ProtocolError('BLE helper: ' + p.body.decode(errors='replace'))
                    waiting = False
                    self.connected.set()
                else:
                    if waiting:
                        raise ProtocolError('BLE helper not ready')
                    self.packet(p)
        raise ConnectionError(f'{self.name} closed')

    async def checked(self, p):
        reply, indication = await self.request(p)
        if reply.code or (indication and indication.uuid == CONTROL and indication.value[2] != 1):
            raise ProtocolError(f'{self.name} rejected operation {p.op}')
        return reply

    async def initialize(self):
        self.services = service_uuids((await self.checked(Packet(DISCOVER))).body)
        for service in (FTMS, CYCLING_POWER):
            if service in self.services:
                self.chars.update(characteristics((await self.checked(Packet(CHARACTERISTICS, body=service))).body))
        if not self.chars.get(BIKE_DATA, 0) & 4:
            raise ProtocolError('trainer lacks Indoor Bike Data notifications')
        serial = await self.checked(Packet(READ, body=SERIAL))
        self.serial = serial.value.rstrip(b'\x00').strip()
        if not self.serial:
            raise ProtocolError('cannot verify trainer serial across transports')
        for uuid in (BIKE_DATA, POWER_DATA, CONTROL, WAHOO_CONTROL):
            if self.chars.get(uuid, 0) & 4:
                await self.checked(Packet(SUBSCRIBE, body=uuid+b'\x01'))

    async def run(self):
        delay = .5
        while True:
            reader_task = None
            try:
                self.connected = asyncio.Event()
                if self.name == 'ble':
                    from .ble import BleWorker
                    self.worker = BleWorker(self.endpoint['address'], self.endpoint['adapter'], self.endpoint.get('connect_timeout', 35))
                    reader, self.writer = await asyncio.open_connection(sock=self.worker.sock)
                else:
                    reader, self.writer = await asyncio.wait_for(asyncio.open_connection(self.endpoint['host'], self.endpoint['port']), 3)
                    self.writer.get_extra_info('socket').setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    self.connected.set()
                reader_task = asyncio.create_task(self.read(reader, self.name == 'ble'))
                async def setup():
                    await asyncio.wait_for(self.connected.wait(), self.endpoint.get('connect_timeout', 35) + 2)
                    await self.initialize()
                setup_task = asyncio.create_task(setup())
                try:
                    done, _ = await asyncio.wait((reader_task, setup_task), return_when=asyncio.FIRST_COMPLETED)
                    if reader_task in done:
                        reader_task.result()
                    await setup_task
                finally:
                    setup_task.cancel()
                    await asyncio.gather(setup_task, return_exceptions=True)
                self.generation += 1
                self.since = time.monotonic()
                self.ready, self.error = True, None
                delay = .5
                await reader_task
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.error = f'{type(exc).__name__}: {exc}'
                LOG.warning('%s upstream: %s', self.name, self.error)
            finally:
                self.ready = False
                if reader_task:
                    reader_task.cancel()
                    await asyncio.gather(reader_task, return_exceptions=True)
                if self.pending and not self.pending['future'].done():
                    self.pending['future'].set_exception(ConnectionError(f'{self.name} disconnected'))
                if self.writer:
                    self.writer.close()
                    self.writer = None
                if self.worker:
                    await asyncio.to_thread(self.worker.close)
                    self.worker = None
                self.samples = {u: deque(maxlen=100) for u in (BIKE_DATA, POWER_DATA)}
                self.latest.clear()
                self.chars.clear()
            await asyncio.sleep(delay)
            delay = min(5, delay * 2)

    def fresh(self, now):
        samples = self.samples[BIKE_DATA]
        if not self.ready or not samples:
            return False
        period = (samples[-1]-samples[0])/(len(samples)-1) if len(samples)>1 else 1
        return now-samples[-1] <= max(.35, min(2.5, period*2.5))

    def status(self, now):
        def rate(uuid):
            samples = self.samples[uuid]
            recent = [v for v in samples if now-v <= 10]
            return round((len(recent)-1)/(recent[-1]-recent[0]), 2) if len(recent)>1 and recent[-1]>recent[0] else None
        return dict(connected=self.ready, error=self.error,
                    bike_hz=rate(BIKE_DATA), power_hz=rate(POWER_DATA),
                    age_s=None if not self.samples[BIKE_DATA] else round(now-self.samples[BIKE_DATA][-1], 3))


class Router:
    def __init__(self, primary, endpoints, emit, serial=None):
        self.primary, self.emit = primary, emit
        self.links = {name: Link(name, ep, self.notify) for name, ep in endpoints.items()}
        self.serial = serial.encode() if serial else None
        self.source = None
        self.control = None
        self.control_generation = None
        self.subscriptions = {}
        self.last_wheel = None
        self.last_load = None
        self.last_run = None
        self.control_requested = False
        self.switches = 0
        self.last_switch = None
        self.status_cache = None

    def eligible(self, link):
        if not link.ready:
            return False
        if self.serial is None:
            if link.name != self.primary:
                return False
            self.serial = link.serial
        if link.serial != self.serial:
            link.error = 'Serial mismatch: backup is a different trainer'
            return False
        return True

    def preferred(self):
        # Telemetry freshness does not revoke a working control connection.
        primary = self.links[self.primary]
        if self.eligible(primary):
            if self.control is None or self.control is primary or self.source is primary or time.monotonic()-primary.since >= 1:
                return primary
        if self.control and self.eligible(self.control):
            return self.control
        return next((l for l in self.links.values() if self.eligible(l)), None)

    def choose_source(self, now):
        primary = self.links[self.primary]
        healthy = lambda l: self.eligible(l) and l.fresh(now)
        if healthy(primary) and (self.source is None or self.source is primary or
                (primary.stable_since is not None and now-primary.stable_since >= 1 and len(primary.samples[BIKE_DATA]) >= 3)):
            chosen = primary
        elif self.source and healthy(self.source):
            chosen = self.source
        else:
            chosen = next((l for l in self.links.values() if healthy(l)), None)
        if chosen is not self.source:
            old = self.source
            self.source = chosen
            self.switches += 1
            self.last_switch = f'{old.name if old else "none"} → {chosen.name if chosen else "none"}'
            LOG.info('Telemetry source %s', self.last_switch)
            # One recent standby measurement immediately bridges the gap. Never
            # manufacture a 10 Hz stream by repeatedly sending cached watts.
            if chosen:
                for uuid in (BIKE_DATA, POWER_DATA):
                    sample = chosen.latest.get(uuid)
                    if sample and now-sample[0] <= 1.5:
                        self.emit(sample[1])
        return chosen

    def notify(self, link, packet):
        if packet.uuid in (CONTROL, WAHOO_CONTROL):
            return  # Results emitted only with their matching transaction.
        previous = self.source
        source = self.choose_source(time.monotonic())
        if link is source and previous is source:
            self.emit(packet)

    async def activate(self, link):
        if self.control is link and self.control_generation == link.generation:
            return
        for uuid, value in self.subscriptions.items():
            await link.checked(Packet(SUBSCRIBE, body=uuid+value))
        if self.control_requested:
            await link.checked(Packet(WRITE, body=CONTROL+b'\x00'))
        # Baseline is NOT written on standby reconnect: restore the current gear.
        for command in (self.last_wheel, self.last_load, self.last_run):
            if command:
                await link.checked(command)
        self.control, self.control_generation = link, link.generation

    @staticmethod
    def retryable(packet):
        if packet.op != WRITE:
            return True
        return (packet.uuid == WAHOO_CONTROL and packet.value[:1] == b'\x48' or
                packet.uuid == CONTROL and packet.value[:1] in (b'\x00', b'\x03', b'\x04', b'\x05', b'\x07', b'\x08', b'\x11'))

    def remember(self, p, reply, indication):
        if reply.code or (indication and indication.uuid == CONTROL and indication.value[2] != 1):
            return
        if p.op == SUBSCRIBE:
            # Standby BIKE/POWER and result subscriptions stay warm even if a
            # downstream client unsubscribes from its own forwarded stream.
            self.subscriptions[p.uuid] = p.value
        elif p.op == WRITE:
            if p.uuid == WAHOO_CONTROL and p.value[:1] == b'\x48':
                self.last_wheel = p
            elif p.uuid == CONTROL:
                if p.value[:1] == b'\x00':
                    self.control_requested = True
                elif p.value[:1] in (b'\x03', b'\x04', b'\x05', b'\x11'):
                    self.last_load = p
                elif p.value[:1] in (b'\x07', b'\x08'):
                    self.last_run = p
                elif p.value[:1] == b'\x01':
                    self.last_load = self.last_run = None
                    self.control_requested = False

    async def request(self, p):
        if p.op == SUBSCRIBE and p.uuid in (BIKE_DATA, POWER_DATA, CONTROL, WAHOO_CONTROL) and p.value == b'\x00':
            self.emit(p.reply())
            return
        tried = set()
        deadline = time.monotonic()+10
        while time.monotonic()<deadline:
            link = self.preferred()
            if link is None or link in tried:
                candidates = [l for l in self.links.values() if l not in tried and self.eligible(l)]
                if not candidates:
                    if tried:
                        break
                    await asyncio.sleep(.05)
                    continue
                link = candidates[0]
            tried.add(link)
            try:
                await self.activate(link)
                reply, indication = await link.request(p)
                self.remember(p, reply, indication)
                self.emit(Packet(reply.op, p.seq, reply.code, reply.body))
                if indication:
                    self.emit(indication)
                return
            except (OSError, TimeoutError, ProtocolError) as exc:
                link.error = str(exc)
                link.ready = False
                if link.writer:
                    link.writer.close()
                if not self.retryable(p):
                    break
        # A complete outage is surfaced to the parent rather than holding old
        # power forever or acknowledging a command the trainer never accepted.
        raise ConnectionError('No verified upstream could complete request')

    def status(self):
        now = time.monotonic()
        self.choose_source(now)
        return dict(primary=self.primary, telemetry_source=self.source.name if self.source else None,
                    control_source=self.control.name if self.control and self.control.ready else None,
                    switches=self.switches, last_switch=self.last_switch,
                    serial=self.serial.decode(errors="strict") if self.serial else None,
                    links={name:dict(l.status(now), verified=self.eligible(l)) for name,l in self.links.items()})


async def serve(sock, primary, endpoints, serial=None):
    reader, writer = await asyncio.open_connection(sock=sock)
    output = asyncio.Queue(maxsize=256)
    def emit(p):
        output.put_nowait(p.encode())  # Overflow tears down session, not silent data loss.
    router = Router(primary, endpoints, emit, serial)
    async def send():
        while True:
            writer.write(await output.get())
            await writer.drain()
    async def status():
        while not any(router.eligible(l) for l in router.links.values()):
            await asyncio.sleep(.05)
        emit(Packet(0, body=READY))
        while True:
            emit(Packet(0, body=STATUS+json.dumps(router.status()).encode()))
            await asyncio.sleep(.2)
    async def receive():
        decoder=Decoder()
        while data := await reader.read(65536):
            for p in decoder.feed(data):
                async with asyncio.timeout(12):
                    await router.request(p)
    tasks = [asyncio.create_task(l.run()) for l in router.links.values()]
    tasks += [asyncio.create_task(send()), asyncio.create_task(status()), asyncio.create_task(receive())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()


class RedundantWorker:
    def __init__(self, primary, endpoints, serial=None):
        parent, child = socket.socketpair()
        try:
            self.process = subprocess.Popen([sys.executable, '-m', 'ftms56.redundancy',
                str(child.fileno()), primary, json.dumps(endpoints), serial or ""], pass_fds=(child.fileno(),))
        except Exception:
            parent.close()
            raise
        finally:
            child.close()
        self.sock = parent

    def close(self):
        self.sock.close()
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=2)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    # Parent handles graceful baseline restoration before closing the IPC socket.
    signal.signal(signal.SIGTERM, lambda *_: None)
    signal.signal(signal.SIGINT, lambda *_: None)
    asyncio.run(serve(socket.socket(fileno=int(sys.argv[1])), sys.argv[2], json.loads(sys.argv[3]), sys.argv[4] or None))
