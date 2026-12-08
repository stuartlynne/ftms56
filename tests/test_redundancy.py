"""Independent TCP peers exercise the hot-link router, including indication loss."""

import asyncio
import struct
import time

from ftms56.protocol import (BIKE_DATA, POWER_DATA, CONTROL, WAHOO_CONTROL, FTMS,
    CYCLING_POWER, FEATURES, POWER_RANGE, DISCOVER, CHARACTERISTICS, READ, WRITE,
    SUBSCRIBE, NOTIFY, Decoder, Packet, simulation, wahoo_circumference)
from ftms56.redundancy import Link, Router, SERIAL


async def until(predicate, timeout=4):
    end=time.monotonic()+timeout
    while not predicate():
        assert time.monotonic()<end, 'condition timed out'
        await asyncio.sleep(.005)


class Peer:
    def __init__(self, power, period=.02, serial=b'same-trainer'):
        self.power, self.period, self.serial = power, period, serial
        self.enabled = True
        self.silent = False
        self.server = None
        self.writers = set()
        self.tasks = set()
        self.commands = []
        self.lose_next_indication = False
        self.lose_next_reply = False
        self.indication_first = False

    async def start(self):
        self.server=await asyncio.start_server(self.serve, '127.0.0.1', 0)
        return dict(host='127.0.0.1', port=self.server.sockets[0].getsockname()[1])

    def disconnect(self):
        self.enabled=False
        for writer in list(self.writers):writer.close()

    async def close(self):
        self.disconnect()
        self.server.close()
        await self.server.wait_closed()
        await asyncio.gather(*list(self.tasks), return_exceptions=True)

    async def serve(self, reader, writer):
        task=asyncio.current_task();self.tasks.add(task);self.writers.add(writer)
        subscriptions=set()
        async def measurements():
            while True:
                if not self.enabled:
                    writer.close();return
                if not self.silent:
                    for uuid in subscriptions & {BIKE_DATA, POWER_DATA}:
                        value=(struct.pack('<HHHh', 0x44, 3000, 160, self.power) if uuid==BIKE_DATA else
                               struct.pack('<Hh', 0, self.power))
                        writer.write(Packet(NOTIFY, body=uuid+value).encode())
                    await writer.drain()
                await asyncio.sleep(self.period)
        sampler=asyncio.create_task(measurements())
        try:
            decoder=Decoder()
            while data:=await reader.read(65536):
                if not self.enabled:break
                for p in decoder.feed(data):
                    indication=None
                    if p.op==DISCOVER:
                        reply=p.reply(FTMS+CYCLING_POWER)
                    elif p.op==CHARACTERISTICS:
                        chars=({BIKE_DATA:4, CONTROL:6, FEATURES:1, POWER_RANGE:1} if p.uuid==FTMS else
                               {POWER_DATA:4, WAHOO_CONTROL:6})
                        reply=p.reply(p.uuid+b''.join(u+bytes([f]) for u,f in chars.items()))
                    elif p.op==READ:
                        value=({SERIAL:self.serial, FEATURES:bytes.fromhex('034000000c600000'),
                                POWER_RANGE:struct.pack('<hhH', 0, 2000, 1)}).get(p.uuid,b'')
                        reply=p.reply(p.uuid+value)
                    elif p.op==SUBSCRIBE:
                        if p.value==b'\x01':subscriptions.add(p.uuid)
                        else:subscriptions.discard(p.uuid)
                        reply=p.reply()
                    else:
                        self.commands.append(p)
                        reply=p.reply()
                        if p.uuid==CONTROL:
                            indication=Packet(NOTIFY, body=CONTROL+b'\x80'+p.value[:1]+b'\x01')
                        elif p.uuid==WAHOO_CONTROL:
                            indication=Packet(NOTIFY, body=WAHOO_CONTROL+b'\x01\x48\x01\x00'+p.value[1:])
                    if self.lose_next_reply and p.op==WRITE:
                        self.lose_next_reply=False;writer.close();return
                    if self.indication_first and indication:
                        writer.write(indication.encode());indication=None
                    writer.write(reply.encode())
                    if indication:
                        if self.lose_next_indication:
                            self.lose_next_indication=False
                        else:writer.write(indication.encode())
                    await writer.drain()
        except (OSError, ConnectionError):pass
        finally:
            sampler.cancel();await asyncio.gather(sampler,return_exceptions=True)
            writer.close();self.writers.discard(writer);self.tasks.discard(task)


async def setup(serial=b'same-trainer'):
    primary,backup=Peer(241),Peer(242,.1,serial)
    endpoints=dict(tcp=await primary.start(), standby=await backup.start())
    output=[]
    router=Router('tcp',endpoints,output.append)
    tasks=[asyncio.create_task(l.run()) for l in router.links.values()]
    async def clock():
        while True:
            router.status();await asyncio.sleep(.01)
    tasks.append(asyncio.create_task(clock()))
    await until(lambda: all(l.ready for l in router.links.values()))
    await until(lambda: router.source is not None)
    return router,primary,backup,output,tasks


async def cleanup(primary,backup,tasks):
    for t in tasks:t.cancel()
    await asyncio.gather(*tasks,return_exceptions=True)
    await primary.close();await backup.close()


def test_hot_failover_preserves_control_gear_and_fails_back_without_duplicate_data():
    async def run():
        r,a,b,out,tasks=await setup()
        try:
            for seq,p in enumerate((Packet(SUBSCRIBE, body=CONTROL+b'\x01'),
                Packet(WRITE,body=CONTROL+b'\x00'), Packet(WRITE,body=WAHOO_CONTROL+wahoo_circumference(3)),
                Packet(WRITE,body=CONTROL+simulation(3))),1):
                await r.request(Packet(p.op,seq,body=p.body))
            assert not b.commands  # Standby receives measurements without changing resistance.
            a.disconnect()
            await until(lambda:r.source is r.links['standby'])
            out.clear()
            await r.request(Packet(WRITE,99,body=CONTROL+simulation(4)))
            assert r.control is r.links['standby']
            assert [p.value for p in b.commands]==[b'\x00',wahoo_circumference(3),simulation(3),simulation(4)]
            assert len([p for p in out if p.op==WRITE and p.seq==99])==1
            assert out[-1].uuid==CONTROL and out[-1].value==b'\x80\x11\x01'
            await asyncio.sleep(.15)
            powers=[struct.unpack_from('<h',p.value,6)[0] for p in out if p.op==NOTIFY and p.uuid==BIKE_DATA]
            assert powers and set(powers)=={242}
            a.enabled=True
            await until(lambda:r.links['tcp'].ready)
            await until(lambda:r.source is r.links['tcp'])
            await r.request(Packet(WRITE,100,body=CONTROL+simulation(5)))
            assert r.control is r.links['tcp']
            assert [p.value for p in a.commands[-4:]]==[b'\x00',wahoo_circumference(3),simulation(4),simulation(5)]
            assert all(p.value!=wahoo_circumference(2) for p in a.commands if p.uuid==WAHOO_CONTROL)
        finally:await cleanup(a,b,tasks)
    asyncio.run(run())


def test_silent_primary_uses_one_hz_samples_without_inventing_ten_hz():
    async def run():
        r,a,b,out,tasks=await setup()
        try:
            b.period=1
            await asyncio.sleep(.1)
            a.silent=True
            await until(lambda:r.source is r.links['standby'])
            out.clear()
            await asyncio.sleep(1.2)
            samples=[p for p in out if p.op==NOTIFY and p.uuid==BIKE_DATA]
            assert 1<=len(samples)<=2
            assert r.links['tcp'].ready  # Silent measurements, not a closed TCP socket.
            a.silent=False
            await until(lambda:r.source is r.links['tcp'])
        finally:await cleanup(a,b,tasks)
    asyncio.run(run())


def test_different_trainer_is_never_used_as_backup():
    async def run():
        r,a,b,out,tasks=await setup(b'different-trainer')
        try:
            a.disconnect()
            await until(lambda:r.source is None)
            out.clear();await asyncio.sleep(.2)
            assert not out
            assert not b.commands
            assert 'different trainer' in r.links['standby'].error
        finally:await cleanup(a,b,tasks)
    asyncio.run(run())


def test_lost_control_indication_retries_absolute_command_on_backup():
    async def run():
        r,a,b,out,tasks=await setup()
        try:
            r.links['tcp'].timeout=.15
            a.lose_next_indication=True
            await r.request(Packet(WRITE,22,body=CONTROL+simulation(7)))
            assert r.control is r.links['standby']
            assert b.commands[-1].value==simulation(7)
            assert len([p for p in out if p.op==WRITE and p.seq==22])==1
        finally:await cleanup(a,b,tasks)
    asyncio.run(run())


def test_link_accepts_indication_before_reply():
    async def run():
        r,a,b,out,tasks=await setup()
        try:
            a.indication_first=True
            await r.request(Packet(WRITE,23,body=CONTROL+b'\x00'))
            assert r.control_requested
            assert len([p for p in out if p.op==WRITE and p.seq==23])==1
        finally:await cleanup(a,b,tasks)
    asyncio.run(run())


def test_downstream_zwift_socket_survives_primary_loss_and_return(monkeypatch):
    from ftms56.bridge import Bridge, Config
    from ftms56.protocol import Z_RX
    from ftms56.zwift import bytes_field, uint_field
    from ftms56.redundancy import serve
    import socket

    async def run():
        a,b=Peer(241),Peer(242,.1)
        endpoints=dict(tcp=await a.start(),standby=await b.start())
        workers=[]
        class Worker:
            def __init__(self, primary, ignored, serial=None):
                self.sock,child=socket.socketpair()
                self.task=asyncio.create_task(serve(child,primary,endpoints,serial))
                workers.append(self)
            def close(self):self.sock.close()
        monkeypatch.setattr('ftms56.redundancy.RedundantWorker',Worker)
        def port():
            with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
        bridge=Bridge(Config('127.0.0.1',trainer_port=endpoints['tcp']['port'],
            backup_ble_address='AA:BB:CC:DD:EE:FF',http_port=port(),kickr5_port=port(),kickr6_port=port(),
            bind='127.0.0.1',mdns=False,shift_mode='circumference'))
        received=[]
        writer=None
        async def steps():
            while True:bridge.step(0);await asyncio.sleep(.001)
        stepper=None;receiver=None
        try:
            bridge.start();stepper=asyncio.create_task(steps())
            await until(lambda:bridge.ready)
            reader,writer=await asyncio.open_connection('127.0.0.1',bridge.config.kickr6_port)
            async def read():
                decoder=Decoder()
                while data:=await reader.read(65536):received.extend(decoder.feed(data))
            receiver=asyncio.create_task(read())
            async def send(p):
                writer.write(p.encode());await writer.drain()
                await until(lambda:any(v.op==p.op and v.seq==p.seq for v in received))
                assert next(v for v in received if v.op==p.op and v.seq==p.seq).code==0
            await send(Packet(SUBSCRIBE,1,body=BIKE_DATA+b'\x01'))
            gear=b'\x04'+bytes_field(5,uint_field(2,25200))
            await send(Packet(WRITE,2,body=Z_RX+gear))
            await send(Packet(WRITE,3,body=CONTROL+simulation(3)))
            await until(lambda:bridge.circumference_written==3)
            await until(lambda:bridge.upstream_status and bridge.upstream_status['links']['standby']['verified'])
            generation=bridge.counters['reconnects']
            a.disconnect()
            await until(lambda:bridge.upstream_status['telemetry_source']=='standby')
            await send(Packet(WRITE,4,body=CONTROL+simulation(4)))
            await until(lambda:bridge.telemetry.power==242)
            assert not receiver.done() and len(bridge.clients)==1 and bridge.ready
            a.enabled=True
            await until(lambda:bridge.upstream_status['telemetry_source']=='tcp')
            await send(Packet(WRITE,5,body=CONTROL+simulation(5)))
            await until(lambda:bridge.telemetry.power==241)
            assert not receiver.done() and len(bridge.clients)==1
            assert bridge.counters['reconnects']==generation
            assert bridge.circumference_written==3
            assert bridge.zwift.ratio==2.52
        finally:
            if writer:writer.close()
            for task in (receiver,stepper):
                if task:task.cancel()
            await asyncio.gather(*(t for t in (receiver,stepper) if t),return_exceptions=True)
            bridge.close()
            await asyncio.gather(*(w.task for w in workers),return_exceptions=True)
            await a.close();await b.close()
    asyncio.run(run())


def test_verified_serial_allows_starting_with_primary_offline():
    async def run():
        out=[]
        r=Router('tcp',{},out.append,serial='known')
        primary=Link('tcp',{},r.notify);backup=Link('standby',{},r.notify)
        r.links=dict(tcp=primary,standby=backup)
        backup.serial=b'known';backup.ready=True
        backup.packet(Packet(NOTIFY,body=BIKE_DATA+struct.pack('<HHHh',0x44,3000,160,250)))
        assert r.source is backup and out
        unknown=Router('tcp',{},lambda _:None)
        assert not unknown.eligible(backup)  # Unknown standby cannot establish trainer identity.
    asyncio.run(run())


def test_standby_loss_does_not_interrupt_primary_and_total_outage_stops_samples():
    async def run():
        r,a,b,out,tasks=await setup()
        try:
            b.disconnect()
            await until(lambda:not r.links['standby'].ready)
            out.clear();await asyncio.sleep(.15)
            assert r.source is r.links['tcp']
            assert any(p.op==NOTIFY and p.uuid==BIKE_DATA for p in out)
            a.disconnect()
            await until(lambda:r.source is None)
            out.clear();await asyncio.sleep(.15)
            assert not out
        finally:await cleanup(a,b,tasks)
    asyncio.run(run())


def test_ambiguous_non_idempotent_command_is_not_repeated_on_backup():
    async def run():
        r,a,b,out,tasks=await setup()
        try:
            a.lose_next_reply=True
            try:
                await r.request(Packet(WRITE,42,body=CONTROL+b'\x13'))
            except ConnectionError:pass
            else:raise AssertionError('Unconfirmed non-idempotent write must fail')
            assert len(a.commands)==1 and not b.commands
            assert not any(p.op==WRITE and p.seq==42 for p in out)
        finally:await cleanup(a,b,tasks)
    asyncio.run(run())
