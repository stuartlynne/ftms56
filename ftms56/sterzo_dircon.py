"""Experimental transparent Sterzo BLE-to-DIRCON relay; Zwift owns initialization."""
import argparse
import asyncio
import json
import math
import signal
import struct
import subprocess
import time
from pathlib import Path
from uuid import UUID

from .avahi import Publisher, SERVICE
from .ble import BleWorker, READY
from .protocol import (Packet, Decoder, ProtocolError, DISCOVER, CHARACTERISTICS,
                       READ, WRITE, SUBSCRIBE, NOTIFY, UNSUPPORTED, UNEXPECTED,
                       service_uuids, characteristics)

STEERING = UUID('347b0001-7635-408b-8918-8ff3949ce592').bytes
ANGLE = UUID('347b0030-7635-408b-8918-8ff3949ce592').bytes
CONTROL = UUID('347b0031-7635-408b-8918-8ff3949ce592').bytes
CHALLENGE = UUID('347b0032-7635-408b-8918-8ff3949ce592').bytes


def log(event, **values):
    print(json.dumps(dict(time=time.time(), event=event, **values)), flush=True)


class Upstream:
    """Serialized requests to the existing isolated BLE helper."""
    def __init__(self, writer, notify):
        self.writer, self.notify = writer, notify
        self.ready = asyncio.get_running_loop().create_future()
        self.pending = {}
        self.seq = 0
        self.lock = asyncio.Lock()

    async def receive(self, reader):
        try:
            decoder = Decoder()
            while data := await reader.read(65536):
                for p in decoder.feed(data):
                    if p.op == 0:
                        if p.code or p.body != READY:
                            raise ConnectionError(p.body.decode(errors='replace'))
                        if not self.ready.done(): self.ready.set_result(True)
                    elif p.op == NOTIFY:
                        self.notify(p)
                    else:
                        future = self.pending.get((p.op, p.seq))
                        if future is not None and not future.done(): future.set_result(p)
            raise ConnectionError('BLE helper disconnected')
        finally:
            if not self.ready.done(): self.ready.cancel()
            for future in self.pending.values():
                if not future.done(): future.cancel()
            self.writer.close()

    async def request(self, packet):
        async with self.lock:
            self.seq = (self.seq + 1) % 256
            key = packet.op, self.seq
            future = asyncio.get_running_loop().create_future()
            self.pending[key] = future
            try:
                self.writer.write(Packet(packet.op, self.seq, packet.code, packet.body).encode())
                await asyncio.wait_for(self.writer.drain(), 5)
                reply = await asyncio.wait_for(future, 8)
                return Packet(reply.op, packet.seq, reply.code, reply.body)
            except asyncio.TimeoutError:
                self.writer.close()  # No late reply may belong to a later request.
                raise
            finally:
                self.pending.pop(key, None)


class Relay:
    def __init__(self):
        self.upstream = None
        self.services = {}
        self.sessions = set()
        self.owner = None
        # Receive both streams even when a cached Zwift session resumes after
        # a relay restart with only control writes. No activation writes here.
        self.subscriptions = {ANGLE, CHALLENGE}
        self.connections = self.notifications = 0
        self.angle = self.last_angle_at = None
        self.error = None

    def notify(self, packet):
        self.notifications += 1
        if packet.uuid == ANGLE and len(packet.value) == 4:
            value = struct.unpack('<f', packet.value)[0]
            self.angle = value if math.isfinite(value) else None
            self.last_angle_at = time.time()
        log('notification', uuid=str(UUID(bytes=packet.uuid)), value=packet.value.hex(),
            angle=self.angle if packet.uuid == ANGLE else None)
        owner = self.owner
        if owner and packet.uuid in owner.subscriptions:
            owner.send(packet)

    async def request(self, session, p):
        if p.code or p.op not in range(1, 6): return p.reply(b'', code=UNSUPPORTED)
        if p.op == DISCOVER:
            if p.body: raise ProtocolError('Nonempty discovery')
        else:
            uuid = p.uuid
            if p.op in (CHARACTERISTICS, READ) and len(p.body) != 16:
                raise ProtocolError('Invalid discovery/read length')
            if p.op == SUBSCRIBE and p.value not in (b'\x00', b'\x01'):
                raise ProtocolError('Invalid subscription')
        if not self.upstream: return p.reply(b'', code=UNEXPECTED)
        if p.op == DISCOVER: return p.reply(b''.join(self.services))
        if p.op == CHARACTERISTICS and p.uuid in self.services:
            return p.reply(p.uuid + b''.join(u + bytes([f]) for u,f in self.services[p.uuid].items()))
        if p.op in (WRITE, SUBSCRIBE):
            if self.owner not in (None, session): return p.reply(code=UNSUPPORTED)
            if self.owner is None:
                # Zwift resumes TCP with writes but no repeated subscriptions.
                # Retain the physical subscription state, never cached values.
                session.subscriptions.update(self.subscriptions)
            self.owner = session
        # Subscribe locally before BLE to retain indications that arrive before its ACK.
        previous = set(session.subscriptions)
        if p.op == SUBSCRIBE:
            if p.value == b'\x01': session.subscriptions.add(p.uuid)
            else: session.subscriptions.discard(p.uuid)
        reply = await self.upstream.request(p)
        if reply.code: session.subscriptions = previous
        elif p.op == SUBSCRIBE: self.subscriptions = set(session.subscriptions)
        return reply

    async def accept(self, reader, writer):
        if len(self.sessions) >= 8:
            writer.close(); return
        session = Session(self, writer)
        self.sessions.add(session); self.connections += 1
        log('tcp_connected', peer=session.peer)
        try:
            await session.run(reader)
        except (Exception, asyncio.CancelledError) as exc:
            log('tcp_error', peer=session.peer, error=f'{type(exc).__name__}: {exc}')
        finally:
            self.sessions.discard(session)
            if self.owner is session:
                self.owner = None
                # Keep the physical link and subscriptions alive: Zwift may
                # reclassify/reconnect without re-running GATT initialization.
            writer.close()
            log('tcp_disconnected', peer=session.peer)

    async def physical_loop(self, address, adapter):
        while True:
            helper = reader_task = writer = None
            try:
                helper = BleWorker(address, adapter)
                reader, writer = await asyncio.open_connection(sock=helper.sock)
                upstream = Upstream(writer, self.notify)
                reader_task = asyncio.create_task(upstream.receive(reader))
                done, _ = await asyncio.wait((upstream.ready, reader_task), timeout=40,
                                             return_when=asyncio.FIRST_COMPLETED)
                if reader_task in done: await reader_task
                if not done: raise TimeoutError('BLE helper readiness timeout')
                await upstream.ready
                services = await upstream.request(Packet(DISCOVER))
                if services.code: raise ProtocolError('BLE discovery failed')
                catalog = {}
                for uuid in service_uuids(services.body):
                    response = await upstream.request(Packet(CHARACTERISTICS, body=uuid))
                    if response.code: raise ProtocolError('BLE characteristic discovery failed')
                    catalog[uuid] = characteristics(response.body)
                if STEERING not in catalog: raise ProtocolError('Not a Sterzo steering device')
                for uuid in self.subscriptions:
                    reply = await upstream.request(Packet(SUBSCRIBE, body=uuid+b'\x01'))
                    if reply.code: raise ProtocolError('BLE resubscription failed')
                self.services, self.upstream, self.error = catalog, upstream, None
                log('ble_ready', services={str(UUID(bytes=u)): {str(UUID(bytes=c)): f for c,f in chars.items()}
                                          for u,chars in catalog.items()})
                await reader_task
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling(): raise
                self.error = 'BLE connection ended during request'
            except Exception as exc:
                self.error = f'{type(exc).__name__}: {exc}'
                log('ble_error', error=self.error)
            finally:
                self.upstream = None
                self.angle = self.last_angle_at = None
                for session in list(self.sessions): session.writer.close()
                self.owner = None
                if writer: writer.close()
                if reader_task:
                    reader_task.cancel()
                    await asyncio.gather(reader_task, return_exceptions=True)
                if helper:
                    # IPC EOF lets the helper disconnect BLE (up to two seconds).
                    # Its generic close fallback kills after 250 ms, which can
                    # otherwise leave BlueZ connected and prevent rediscovery.
                    try: await asyncio.to_thread(helper.process.wait, timeout=3)
                    except subprocess.TimeoutExpired: pass
                    await asyncio.to_thread(helper.close)
            await asyncio.sleep(2)

    def status(self):
        return dict(connected=self.upstream is not None, clients=len(self.sessions),
                    connections=self.connections, notifications=self.notifications,
                    angle=self.angle, last_angle_at=self.last_angle_at, error=self.error,
                    owner=self.owner.peer if self.owner else None)


class Session:
    def __init__(self, relay, writer):
        self.relay, self.writer = relay, writer
        self.peer = str(writer.get_extra_info('peername'))
        self.subscriptions = set()

    def send(self, packet):
        if self.writer.is_closing(): return
        if self.writer.transport.get_write_buffer_size() > 65536:
            self.writer.close(); return
        self.writer.write(packet.encode())

    async def run(self, reader):
        decoder, partial_since = Decoder(), None
        while True:
            read = reader.read(65536)
            data = await asyncio.wait_for(read, max(.01,5-(time.monotonic()-partial_since))) if partial_since else await read
            if not data: break
            for p in decoder.feed(data):
                log('request', peer=self.peer, op=p.op, seq=p.seq, body=p.body.hex())
                reply = await self.relay.request(self, p)
                self.send(reply)
                log('reply', peer=self.peer, op=reply.op, seq=reply.seq, code=reply.code, body=reply.body.hex())
            partial_since = (partial_since or time.monotonic()) if decoder.buffer else None
            await asyncio.wait_for(self.writer.drain(), 5)


async def main(args):
    relay = Relay()
    server = await asyncio.start_server(relay.accept, args.bind, args.port)
    task = asyncio.create_task(relay.physical_loop(args.address, args.adapter))
    publisher = Publisher(args.name, SERVICE, args.port,
        ['ble-service-uuids='+str(UUID(bytes=STEERING)), 'mac-address='+args.mac,
         'serial-number=ftms56-sterzo-0058'])
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    try:
        async with server:
            while not stop.is_set():
                if relay.upstream:
                    error = publisher.tick(time.monotonic())
                    if error: log('advertisement_error', error=error)
                if args.status_file:
                    path = Path(args.status_file).expanduser(); path.parent.mkdir(parents=True,exist_ok=True)
                    tmp = path.with_suffix('.tmp'); tmp.write_text(json.dumps(dict(updated=time.time(), **relay.status())))
                    tmp.replace(path)
                try: await asyncio.wait_for(stop.wait(), 1)
                except asyncio.TimeoutError: pass
    finally:
        task.cancel(); await asyncio.gather(task, return_exceptions=True)
        await asyncio.to_thread(publisher.close)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--address', required=True)
    parser.add_argument('--adapter', default='hci0')
    parser.add_argument('--name', default='vSterzo')
    parser.add_argument('--mac', default='02-56-00-00-00-58')
    parser.add_argument('--bind', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=36876)
    parser.add_argument('--status-file')
    asyncio.run(main(parser.parse_args()))
