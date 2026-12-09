"""Local trainer connection for the combined Ride endpoint.

The existing bridge retains ownership of trainer translation and sensor selection.
"""
import asyncio
from .protocol import (Packet, Decoder, ProtocolError, DISCOVER, CHARACTERISTICS,
                       NOTIFY, FTMS, CYCLING_POWER, HEART_RATE, service_uuids, characteristics)

TRAINER_SERVICES = (FTMS, CYCLING_POWER, HEART_RATE)


class TrainerBackend:
    def __init__(self, port, notify, disconnected):
        self.port, self.notify, self.disconnected = port, notify, disconnected
        self.writer = self.receiver = None
        self.services = {}
        self.pending = {}
        self.sequence = 0
        self.lock = asyncio.Lock()
        self.closing = False
        self.notifications = 0

    async def connect(self):
        reader, self.writer = await asyncio.wait_for(asyncio.open_connection('127.0.0.1', self.port), 3)
        self.receiver = asyncio.create_task(self.receive(reader))
        try:
            reply = await self.request(Packet(DISCOVER))
            if reply.code: raise ProtocolError('Trainer backend discovery failed')
            for uuid in service_uuids(reply.body):
                if uuid in TRAINER_SERVICES:
                    result = await self.request(Packet(CHARACTERISTICS, body=uuid))
                    if result.code: raise ProtocolError('Trainer backend characteristic discovery failed')
                    self.services[uuid] = {u:f for u,f in characteristics(result.body).items()
                                           if u[4:] == FTMS[4:]}
            if FTMS not in self.services: raise ProtocolError('Trainer backend lacks FTMS')
        except BaseException:
            await self.close()
            raise

    async def receive(self, reader):
        try:
            decoder = Decoder()
            while data := await reader.read(65536):
                for packet in decoder.feed(data):
                    if packet.op == NOTIFY:
                        self.notifications += 1
                        self.notify(packet)
                    else:
                        future = self.pending.get((packet.op,packet.seq))
                        if future is not None and not future.done(): future.set_result(packet)
            raise ConnectionError('Trainer backend disconnected')
        except (Exception, asyncio.CancelledError):
            if not self.closing: self.disconnected()
        finally:
            for future in self.pending.values():
                if not future.done(): future.set_exception(ConnectionError('Trainer backend disconnected'))

    async def request(self, packet):
        async with self.lock:
            if not self.writer or self.writer.is_closing(): raise ConnectionError('Trainer backend unavailable')
            self.sequence = (self.sequence+1)%256
            key = packet.op,self.sequence
            future = asyncio.get_running_loop().create_future()
            self.pending[key] = future
            try:
                self.writer.write(Packet(packet.op,self.sequence,packet.code,packet.body).encode())
                await asyncio.wait_for(self.writer.drain(), 5)
                reply = await asyncio.wait_for(future, 7)
                return Packet(reply.op,packet.seq,reply.code,reply.body)
            except asyncio.TimeoutError:
                self.writer.close(); self.disconnected()
                raise
            finally:
                self.pending.pop(key,None)

    async def close(self):
        self.closing = True
        if self.writer: self.writer.close()
        if self.receiver:
            self.receiver.cancel()
            await asyncio.gather(self.receiver,return_exceptions=True)
