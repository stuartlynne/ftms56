"""Optional FC82 gateway consuming the existing two native Play TCP endpoints.

Only connects to native proxies during a subscribed Zwift session. This preserves
their remapping, pulse scheduling, local shifting and local haptics. Physical BLE
connections remain owned by the existing Play worker.
"""

import argparse
import asyncio
import json
import signal
import time
from collections import defaultdict, deque
from pathlib import Path
from uuid import UUID

from .avahi import Publisher, SERVICE
from .play_protocol import Endpoint
from .protocol import (Packet, Decoder, ProtocolError, bluetooth_uuid, DISCOVER,
                       CHARACTERISTICS, READ, WRITE, SUBSCRIBE, NOTIFY, UNSUPPORTED,
                       NO_SERVICE, NO_CHARACTERISTIC, Z_RX, Z_TX, Z_ASYNC)
from .ride_protocol import RideProtocol, keypad, play_state
from .ride_trainer import TrainerBackend
from .ride_settings import load_mode
from .ride_trainer_protocol import trainer_set, set_response
from .zwift import fields, integer

FC82, INFO, BATTERY = [bluetooth_uuid(u) for u in (0xfc82, 0x180a, 0x180f)]
BATTERY_VALUE = bluetooth_uuid(0x2a19)
VALUES = {bluetooth_uuid(0x2a24): b'KICKR BIKE PRO',
          bluetooth_uuid(0x2a25): b'244700181',
          bluetooth_uuid(0x2a29): b'ftms56',
          bluetooth_uuid(0x2a26): b'0.1.0', BATTERY_VALUE: b'\x64'}
SERVICES = {FC82: {Z_RX: 2, Z_TX: 5, Z_ASYNC: 4},
            INFO: {u: 1 for u in VALUES if u != BATTERY_VALUE},
            BATTERY: {BATTERY_VALUE: 5}}


def log(event, **values):
    print(json.dumps(dict(time=time.time(), event=event, **values)), flush=True)


class NativePlay:
    def __init__(self, session, side, port):
        self.session, self.side, self.port = session, side, port
        self.writer = None
        self.pending = {}
        self.sequence = 0
        self.crypto = Endpoint()
        self.hello = asyncio.get_running_loop().create_future()

    async def request(self, op, body):
        self.sequence = (self.sequence + 1) % 256
        seq = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[(op, seq)] = future
        try:
            self.writer.write(Packet(op, seq, body=body).encode())
            await asyncio.wait_for(self.writer.drain(), 5)
            packet = await asyncio.wait_for(future, 5)
            if packet.code:
                raise ProtocolError('Native Play rejected request')
            return packet
        finally:
            self.pending.pop((op, seq), None)

    async def receive(self, reader):
        decoder = Decoder()
        while data := await asyncio.wait_for(reader.read(65536), 15):
            for packet in decoder.feed(data):
                if packet.op != NOTIFY:
                    future = self.pending.get((packet.op, packet.seq))
                    if future and not future.done():
                        future.set_result(packet)
                    continue
                if packet.uuid == Z_TX and packet.value.startswith(b'RideOn'):
                    self.crypto.accept_device(packet.value)
                    if not self.hello.done():
                        self.hello.set_result(True)
                elif packet.uuid in (Z_ASYNC, Z_TX) and self.crypto.ready:
                    plain = self.crypto.decrypt(packet.value)
                    state = play_state(plain, self.side)
                    if state is not None:
                        self.session.states[self.side] = state
                        self.session.publish_inputs()
        raise ConnectionError('Native Play TCP closed')

    async def run(self):
        receiver = None
        try:
            reader, self.writer = await asyncio.wait_for(
                asyncio.open_connection('127.0.0.1', self.port), 5)
            receiver = asyncio.create_task(self.receive(reader))
            for uuid in (Z_TX, Z_ASYNC):
                await self.request(SUBSCRIBE, uuid + b'\x01')
            await self.request(WRITE, Z_RX + self.crypto.hello())
            await asyncio.wait_for(self.hello, 5)
            self.session.sources[self.side] = dict(connected=True, error=None)
            log('native_play_connected', side=self.side)
            await receiver
        finally:
            if receiver:
                receiver.cancel()
                await asyncio.gather(receiver, return_exceptions=True)
            for future in self.pending.values():
                if not future.done():
                    future.cancel()
            if self.writer:
                self.writer.close()
            self.session.states.pop(self.side, None)
            self.session.sources[self.side]['connected'] = False
            self.session.publish_inputs()  # Clear only this side; retain the other.


class RideSession:
    def __init__(self, server, writer):
        self.server, self.writer = server, writer
        self.protocol = RideProtocol(combined=server.mode == 'combined')
        self.trainer = None
        self.services = {u:dict(chars) for u,chars in SERVICES.items()}
        self.subscriptions = set()
        self.deferred = defaultdict(deque)
        self.states = {}
        self.sources = {side: dict(connected=False, error=None) for side in ('left', 'right')}
        self.source_tasks = []
        self.last_frame = None
        self.last_sent = 0
        self.requests = self.frames = 0
        self.closed = False

    async def ensure_trainer(self):
        if self.protocol.combined and self.trainer is None:
            trainer = TrainerBackend(self.server.trainer_port, self.trainer_notify, self.writer.close)
            await trainer.connect()
            self.trainer = trainer
            self.services.update(trainer.services)

    def trainer_notify(self, packet):
        # The local trainer owns ratios, simulation, ERG and selected measurements.
        self.notify(packet.uuid, packet.value)

    async def trainer_request(self, packet):
        await self.ensure_trainer()
        reply = await self.trainer.request(packet)
        self.send(reply)
        return reply

    def send(self, packet):
        if self.closed:
            return
        if self.writer.is_closing() or self.writer.transport.get_write_buffer_size() > 65536:
            self.writer.close()
            raise ConnectionError('Slow FC82 peer')
        self.writer.write(packet.encode())

    def notify(self, uuid, value, defer=False):
        if uuid in self.subscriptions:
            self.send(Packet(NOTIFY, body=uuid + value))
        elif defer:
            if len(self.deferred[uuid]) >= 32:
                raise ProtocolError('Too many unsubscribed replies')
            self.deferred[uuid].append(value)

    def publish_inputs(self, force=False):
        if self.closed or not self.protocol.ready or Z_ASYNC not in self.subscriptions:
            return
        frame = keypad(self.states)
        if force or frame != self.last_frame:
            self.notify(Z_ASYNC, frame)
            self.last_frame, self.last_sent = frame, time.monotonic()
            self.frames += 1

    async def source_loop(self, side, port):
        while True:
            try:
                await NativePlay(self, side, port).run()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.sources[side] = dict(connected=False, error=f'{type(exc).__name__}: {exc}')
                log('native_play_error', side=side, error=self.sources[side]['error'])
            await asyncio.sleep(1)

    async def sync_sources(self):
        active = self.protocol.ready and Z_ASYNC in self.subscriptions
        if active and not self.source_tasks:
            self.source_tasks = [asyncio.create_task(self.source_loop(side, port))
                                 for side, port in self.server.native_ports.items()]
            self.publish_inputs(force=True)
        elif not active and self.source_tasks:
            await self.stop_sources()

    async def stop_sources(self):
        tasks, self.source_tasks = self.source_tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.states.clear()
        self.last_frame = None

    async def request(self, p):
        self.requests += 1
        if p.code or p.op not in range(1, 6):
            self.send(p.reply(b'', code=UNSUPPORTED)); return
        if p.op == DISCOVER:
            if p.body:
                raise ProtocolError('Nonempty discovery')
            await self.ensure_trainer()
            self.send(p.reply(b''.join(self.services))); return
        uuid = p.uuid
        if p.op in (CHARACTERISTICS, READ) and len(p.body) != 16:
            raise ProtocolError('Invalid discovery/read length')
        if p.op == CHARACTERISTICS:
            await self.ensure_trainer()
            chars = self.services.get(uuid)
            self.send(p.reply(uuid + b''.join(u + bytes([f]) for u, f in chars.items()))
                      if chars is not None else p.reply(code=NO_SERVICE)); return
        await self.ensure_trainer()
        flags = next((c[uuid] for c in self.services.values() if uuid in c), None)
        if flags is None:
            self.send(p.reply(code=NO_CHARACTERISTIC)); return
        if self.trainer and not any(uuid in chars for chars in SERVICES.values()):
            if p.op in (SUBSCRIBE, WRITE) and not self.server.claim(self):
                self.send(p.reply(code=UNSUPPORTED)); return
            if p.op == SUBSCRIBE:
                if p.value not in (b'\x00', b'\x01') or not flags & 4:
                    self.send(p.reply(code=UNSUPPORTED)); return
                old = set(self.subscriptions)
                if p.value == b'\x01': self.subscriptions.add(uuid)
                else: self.subscriptions.discard(uuid)
                reply = await self.trainer_request(p)
                if reply.code: self.subscriptions = old
            else:
                await self.trainer_request(p)
            return
        if p.op == READ:
            self.send(p.reply(uuid + VALUES.get(uuid, b'')) if flags & 1
                      else p.reply(code=UNSUPPORTED)); return
        if p.op == SUBSCRIBE:
            if p.value not in (b'\x00', b'\x01') or not flags & 4:
                self.send(p.reply(code=UNSUPPORTED)); return
            if not self.server.claim(self):
                self.send(p.reply(code=UNSUPPORTED)); return
            if self.trainer and uuid in (Z_ASYNC, Z_TX):
                reply = await self.trainer.request(p)
                if reply.code:
                    self.send(reply); return
            if p.value == b'\x01':
                self.subscriptions.add(uuid)
            else:
                self.subscriptions.discard(uuid)
            self.send(p.reply())
            if uuid in self.subscriptions:
                while self.deferred[uuid]:
                    self.notify(uuid, self.deferred[uuid].popleft())
            await self.sync_sources()
            return
        if p.op == WRITE and uuid == Z_RX and self.server.claim(self):
            if self.trainer:
                value = p.value
                if value[:1] == b'\x3f':
                    message_id = integer(fields(value[1:]), 2, 0)
                    try:
                        _, legacy, payload = trainer_set(value)
                    except ProtocolError as exc:
                        log('trainer_set_unsupported', value=value.hex(), error=str(exc))
                        response = set_response(message_id, 5)
                    else:
                        code = 0
                        if legacy is not None:
                            reply = await self.trainer.request(Packet(WRITE, body=Z_RX + legacy))
                            code = reply.code
                        response = set_response(message_id, 0 if not code else 1,
                                                payload if not code else None)
                        log('trainer_set', value=value.hex(),
                            legacy=legacy.hex() if legacy else None, code=code)
                    self.send(p.reply())
                    self.notify(Z_TX, response, defer=True)
                    return
                # Legacy trainer SET and trainer-specific GET pages go through
                # the existing bridge, while handshake/identity/input stay here.
                trainer_command = value[:1] == b'\x04'
                if value[:1] == b'\x00':
                    trainer_command = integer(fields(value[1:]), 1, 0) not in (0,16,1024,771)
                if trainer_command:
                    log('trainer_command', value=value.hex())
                    await self.trainer_request(p)
                    return
            was_ready = self.protocol.ready
            notifications = self.protocol.write(p.value)
            self.send(p.reply())
            for target, value in notifications:
                self.notify(target, value, defer=True)
            if not was_ready and self.protocol.ready:
                log('ride_handshake', peer=str(self.writer.get_extra_info('peername')))
            if not p.value.startswith(b'RideOn'):
                # No session keys: this path accepts only an eight-byte handshake.
                log('ride_command', opcode=p.value[0] if p.value else None,
                    bytes=len(p.value), reply_count=len(notifications), value=p.value.hex())
            await self.sync_sources()
            return
        self.send(p.reply(code=UNSUPPORTED))

    async def run(self, reader):
        decoder = Decoder()
        partial_since = None
        try:
            while True:
                read = reader.read(65536)
                data = (await asyncio.wait_for(read, max(.01, 5 - (time.monotonic() - partial_since)))
                        if partial_since else await read)
                if not data:
                    break
                packets = decoder.feed(data)
                if decoder.buffer:
                    partial_since = partial_since or time.monotonic()
                else:
                    partial_since = None
                if partial_since and time.monotonic() - partial_since > 5:
                    raise ProtocolError('Partial frame timeout')
                for packet in packets:
                    await self.request(packet)
                await asyncio.wait_for(self.writer.drain(), 5)
        finally:
            self.closed = True
            await self.stop_sources()
            if self.trainer: await self.trainer.close()
            self.writer.close()


class RideServer:
    def __init__(self, left_port=36873, right_port=36874, mode='controls', trainer_port=36866):
        self.native_ports = dict(left=left_port, right=right_port)
        self.mode, self.trainer_port = mode, trainer_port
        self.sessions = set()
        self.owner = None
        self.connections = 0

    def claim(self, session):
        if self.owner not in (None, session):
            return False
        self.owner = session
        return True

    async def accept(self, reader, writer):
        if len(self.sessions) >= 8:
            writer.close(); return
        session = RideSession(self, writer)
        self.sessions.add(session)
        self.connections += 1
        log('tcp_connected', peer=str(writer.get_extra_info('peername')))
        try:
            await session.run(reader)
        except Exception as exc:
            log('tcp_error', error=f'{type(exc).__name__}: {exc}')
        finally:
            self.sessions.discard(session)
            if self.owner is session:
                self.owner = None
            log('tcp_disconnected')

    def status(self):
        s = self.owner
        return dict(transport='FC82 DIRCON', clients=len(self.sessions), connections=self.connections,
                    mode=self.mode, trainer_connected=bool(s and s.trainer and not s.trainer.writer.is_closing()),
                    trainer_notifications=s.trainer.notifications if s and s.trainer else 0,
                    handshake=bool(s and s.protocol.ready),
                    sources=s.sources if s else {}, frames=s.frames if s else 0,
                    requests=s.requests if s else 0)


async def main(args):
    gateway = RideServer(args.left_port, args.right_port, load_mode(args.config), args.trainer_port)
    server = await asyncio.start_server(gateway.accept, args.bind, args.port)
    def advertise():
        services = 'FC82,0x1826,0x1818,0x180d' if gateway.mode == 'combined' else 'FC82'
        return Publisher('KICKR BIKE PRO 0056', SERVICE, args.port,
                         ['ble-service-uuids='+services, 'mac-address=50-50-25-6C-66-9C',
                          'serial-number=244700181'])
    publisher = advertise()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    last_status = 0
    try:
        async with server:
            while not stop.is_set():
                now = time.monotonic()
                try:
                    mode = load_mode(args.config)
                    if mode != gateway.mode and not gateway.sessions:
                        await asyncio.to_thread(publisher.close)
                        gateway.mode = mode
                        publisher = advertise()
                        log('mode_changed', mode=mode)
                except (OSError, ValueError) as exc:
                    log('configuration_error', error=str(exc))
                error = publisher.tick(now)
                if error:
                    log('advertisement_error', error=error)
                for session in list(gateway.sessions):
                    interval = .1 if session.last_frame not in (None, keypad({})) else 5
                    if now - session.last_sent >= interval:
                        try:
                            session.publish_inputs(force=True)
                        except ConnectionError:
                            session.writer.close()
                if args.status_file and now - last_status >= 1:
                    path = Path(args.status_file).expanduser()
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = path.with_suffix('.tmp')
                    tmp.write_text(json.dumps(dict(updated=time.time(), **gateway.status())))
                    tmp.replace(path)
                    last_status = now
                try:
                    await asyncio.wait_for(stop.wait(), .05)
                except asyncio.TimeoutError:
                    pass
    finally:
        for session in list(gateway.sessions):
            session.closed = True
            await session.stop_sources()
            if session.trainer: await session.trainer.close()
            session.writer.close()
        await asyncio.to_thread(publisher.close)
        if args.status_file:
            Path(args.status_file).expanduser().unlink(missing_ok=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--bind', default='0.0.0.0')
    p.add_argument('--port', type=int, default=36875)
    p.add_argument('--left-port', type=int, default=36873)
    p.add_argument('--right-port', type=int, default=36874)
    p.add_argument('--status-file')
    p.add_argument('--config')
    p.add_argument('--trainer-port', type=int, default=36866)
    asyncio.run(main(p.parse_args()))
