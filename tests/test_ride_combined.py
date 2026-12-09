import asyncio
import json
import time
import pytest
from ftms56.ride_dircon import RideServer,FC82
from ftms56.ride_protocol import RideProtocol
from ftms56.ride_settings import load_mode,save_mode,snapshot
from ftms56.play_protocol import slices
from ftms56.protocol import (Packet,Decoder,DISCOVER,CHARACTERISTICS,READ,WRITE,SUBSCRIBE,NOTIFY,
    FTMS,FEATURES,CONTROL,BIKE_DATA,CYCLING_POWER,POWER_DATA,HEART_RATE,HEART_DATA,
    Z_RX,Z_TX,Z_ASYNC,ZWIFT,service_uuids)
from ftms56.zwift import fields,uint_field as u
from test_play_dircon import Client


def test_combined_identity_declares_trainer_and_controller():
    protocol=RideProtocol(combined=True)
    assert protocol.write(b'RideOn\x02\x04')[0][1]==b'RideOn\x02\x03'
    outer=fields(protocol.write(b'\x00\x08\x00')[0][1][1:])
    wrapped=fields(outer[2])
    assert set(wrapped)=={1} and isinstance(wrapped[1],bytes)
    page=fields(wrapped[1])
    assert page[1]==515 and page[3]==b'vKICKR BIKE'
    assert len(page[2])==4 and len(page[6])==15 and len(page[3])<=12
    assert not {9,10,11}.intersection(page)
    caps=[fields(fields(raw)[8]) for key,wire,value,raw in slices(wrapped[1]) if key==8]
    assert caps==[{1:1,2:20},{1:2,2:1}]


def test_mode_persistence_live_guard_and_stale_status(tmp_path):
    cfg,status=tmp_path/'ride.json',tmp_path/'status.json'
    assert load_mode(cfg)=='controls'
    status.write_text(json.dumps(dict(updated=time.time(),clients=1,mode='controls')))
    with pytest.raises(RuntimeError,match='Disconnect'):save_mode(cfg,status,'combined')
    status.write_text(json.dumps(dict(updated=time.time(),clients=0,mode='controls')))
    save_mode(cfg,status,'combined');assert load_mode(cfg)=='combined'
    assert snapshot(cfg,status)['requested_mode']=='combined'
    with pytest.raises(ValueError):save_mode(cfg,status,'unknown')
    status.write_text(json.dumps(dict(updated=0,clients=0)))
    with pytest.raises(RuntimeError,match='not running'):save_mode(cfg,status,'controls')
    assert load_mode(cfg)=='combined'


def test_combined_tcp_measurements_controls_ratio_and_backend_loss():
    async def run():
        writes=[];backend_writers=[]
        catalog={FTMS:{FEATURES:1,CONTROL:6,BIKE_DATA:4},CYCLING_POWER:{POWER_DATA:4},HEART_RATE:{HEART_DATA:4}}
        async def backend(reader,writer):
            backend_writers.append(writer); decoder=Decoder()
            try:
                while data:=await reader.read(65536):
                    for p in decoder.feed(data):
                        if p.op==DISCOVER:reply=p.reply(b''.join(catalog)+ZWIFT)
                        elif p.op==CHARACTERISTICS:reply=p.reply(p.uuid+b''.join(k+bytes([v]) for k,v in catalog[p.uuid].items()))
                        elif p.op==READ:reply=p.reply(p.uuid+bytes(8))
                        else:reply=p.reply()
                        if p.op==WRITE:
                            writes.append((p.uuid,p.value))
                            if p.uuid==CONTROL:writer.write(Packet(NOTIFY,body=CONTROL+b'\x80'+p.value[:1]+b'\x01').encode())
                        writer.write(reply.encode());await writer.drain()
            finally:writer.close()
        back=await asyncio.start_server(backend,'127.0.0.1',0)
        gateway=RideServer(mode='combined',trainer_port=back.sockets[0].getsockname()[1])
        front=await asyncio.start_server(gateway.accept,'127.0.0.1',0)
        c=Client(*await asyncio.open_connection('127.0.0.1',front.sockets[0].getsockname()[1]))
        try:
            services=service_uuids((await c.request(DISCOVER)).body)
            assert all(u in services for u in (FC82,FTMS,CYCLING_POWER,HEART_RATE))
            assert ZWIFT not in services  # One owner for shared Zwift characteristic UUIDs.
            for uuid in (POWER_DATA,HEART_DATA,CONTROL):
                assert not (await c.request(SUBSCRIBE,uuid+b'\x01')).code
            for uuid,value in ((POWER_DATA,b'\x00\x00\x96\x00'),(HEART_DATA,b'\x10\x46\x00\x04')):
                backend_writers[0].write(Packet(NOTIFY,body=uuid+value).encode())
                assert await c.notification(uuid.hex())==value
            assert not (await c.request(WRITE,CONTROL+b'\x05\x96\x00')).code
            assert await c.notification(CONTROL.hex())==b'\x80\x05\x01'
            await c.request(WRITE,Z_RX+b'RideOn\x02\x04')
            ratio=bytes.fromhex('042a0410c0bb01')
            assert not (await c.request(WRITE,Z_RX+ratio)).code
            assert writes==[(CONTROL,b'\x05\x96\x00'),(Z_RX,ratio)]
            assert gateway.owner.trainer.notifications==3
            await c.request(SUBSCRIBE,Z_TX+b'\x01')
            # Subscribe drains the deferred handshake reply first.
            assert await c.notification(Z_TX.hex())==b'RideOn\x02\x03'
            modern=bytes.fromhex('3f08011009220438a08301')
            assert not (await c.request(WRITE,Z_RX+modern)).code
            response=fields((await c.notification(Z_TX.hex()))[1:])
            assert response[1]==0 and response[2]==9
            assert writes[-1]==(Z_RX,bytes.fromhex('042a0410a08301'))
            count=len(writes)
            await c.request(WRITE,Z_RX+bytes.fromhex('3f100a2a020801'))
            response=fields((await c.notification(Z_TX.hex()))[1:])
            assert response[1]==5 and response[2]==10 and len(writes)==count
            backend_writers[0].close()
            async with asyncio.timeout(2):
                while gateway.sessions:await asyncio.sleep(.01)
        finally:
            await c.close();front.close();back.close()
            await front.wait_closed();await back.wait_closed()
    asyncio.run(run())
