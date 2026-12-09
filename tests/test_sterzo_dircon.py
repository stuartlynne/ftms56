"""Transparent proprietary handshake over real TCP and helper framing."""
import asyncio
import socket
from types import SimpleNamespace
from uuid import UUID

from ftms56.ble import serve
from ftms56.protocol import (Packet, Decoder, DISCOVER, CHARACTERISTICS, WRITE,
                            SUBSCRIBE, NOTIFY, UNSUPPORTED, characteristics)
from ftms56.sterzo_dircon import Relay, Upstream, STEERING, ANGLE, CONTROL, CHALLENGE


class Sterzo:
    def __init__(self):
        self.services = [SimpleNamespace(uuid=str(UUID(bytes=STEERING)), characteristics=[
            SimpleNamespace(uuid=str(UUID(bytes=u)), properties=flags) for u,flags in
            [(ANGLE,['notify']), (CONTROL,['write']), (CHALLENGE,['indicate'])]])]
        self.callbacks = {}
        self.writes = []

    async def start_notify(self, char, callback): self.callbacks[char.uuid] = callback
    async def stop_notify(self, char): del self.callbacks[char.uuid]
    async def write_gatt_char(self, char, value, response):
        assert response
        self.writes.append(value)
        if value == b'\x03\x10':
            # A real indication may precede the write response.
            self.callbacks[str(UUID(bytes=CHALLENGE))](None, b'\x03\x10\x00\x42')
        if value == b'\x02\x02':
            self.callbacks[str(UUID(bytes=ANGLE))](None, b'\x00\x00\x48\xc1')


def test_transparent_handshake_notifications_owner_and_disconnect():
    async def run():
        a,b = socket.socketpair()
        r,w = await asyncio.open_connection(sock=a)
        br,bw = await asyncio.open_connection(sock=b)
        device,relay = Sterzo(),Relay()
        helper = asyncio.create_task(serve(br,bw,device))
        upstream = Upstream(w,relay.notify)
        receiver = asyncio.create_task(upstream.receive(r))
        await asyncio.wait_for(upstream.ready,1)
        relay.services = {STEERING:{ANGLE:4,CONTROL:2,CHALLENGE:4}}
        relay.upstream = upstream
        server = await asyncio.start_server(relay.accept,'127.0.0.1',0)
        port = server.sockets[0].getsockname()[1]
        async def connect():
            reader,writer = await asyncio.open_connection('127.0.0.1',port)
            decoder,packets = Decoder(),[]
            async def request(packet, count=1):
                writer.write(packet.encode()); await writer.drain()
                async with asyncio.timeout(1):
                    while len(packets)<count: packets.extend(decoder.feed(await reader.read(4096)))
                result=packets[:count]; del packets[:count]; return result
            return writer,request
        host,ask = await connect()
        observer,probe = await connect()
        try:
            assert (await ask(Packet(DISCOVER,1)))[0].body==STEERING
            reply=(await ask(Packet(CHARACTERISTICS,2,body=STEERING)))[0]
            assert characteristics(reply.body)==relay.services[STEERING]
            for seq,u in enumerate((CHALLENGE,ANGLE),3):
                assert (await ask(Packet(SUBSCRIBE,seq,body=u+b'\x01')))[0].code==0
            assert not device.writes  # The relay never initializes the physical device itself.
            denied=(await probe(Packet(WRITE,7,body=CONTROL+b'\x03\x10')))[0]
            assert denied.code==UNSUPPORTED and not device.writes
            observer.close(); await observer.wait_closed(); await asyncio.sleep(.01)
            assert not w.is_closing()
            for command,notify in [(b'\x03\x10',Packet(NOTIFY,body=CHALLENGE+b'\x03\x10\x00\x42')),
                                    (b'\x02\x02',Packet(NOTIFY,body=ANGLE+b'\x00\x00\x48\xc1'))]:
                packets=await ask(Packet(WRITE,99,body=CONTROL+command),2)
                assert notify in packets
                assert Packet(WRITE,99,body=CONTROL) in packets
            assert device.writes==[b'\x03\x10',b'\x02\x02']
            assert relay.angle==-12.5
            host.close(); await host.wait_closed()
            async with asyncio.timeout(1):
                while relay.owner is not None: await asyncio.sleep(.01)
            assert relay.owner is None and not w.is_closing()
            # Zwift resumes a cached device with writes only, without subscribing.
            host,ask = await connect()
            packets=await ask(Packet(WRITE,100,body=CONTROL+b'\x03\x10'),2)
            assert Packet(NOTIFY,body=CHALLENGE+b'\x03\x10\x00\x42') in packets
            assert Packet(WRITE,100,body=CONTROL) in packets
        finally:
            host.close();observer.close();w.close();bw.close()
            server.close();await server.wait_closed()
            helper.cancel();receiver.cancel()
            await asyncio.gather(helper,receiver,return_exceptions=True)
    asyncio.run(run())
