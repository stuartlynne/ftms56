import asyncio
import pytest

from ftms56.ride_protocol import RideProtocol, keypad, play_state
from ftms56.ride_dircon import RideServer, FC82
from ftms56.play_protocol import neutral_buttons, ButtonMapper
from ftms56.protocol import (Packet, DISCOVER, CHARACTERISTICS, READ, WRITE,
                            SUBSCRIBE, Z_RX, Z_TX, Z_ASYNC, service_uuids, ProtocolError)
from ftms56.zwift import fields, uint_field as u
from test_play_dircon import Client, setup


def test_ride_handshake_device_info_and_exact_keypad_examples():
    p = RideProtocol()
    with pytest.raises(ProtocolError):
        p.write(b'\x00\x08\x00')
    reply = p.write(b'RideOn\x02\x04')
    assert reply[0] == (Z_TX, b'RideOn\x02\x00')
    assert reply[1][1].hex() == '2a0803120d220b524944455f4f4e28302900'
    with pytest.raises(ProtocolError):
        p.write(b'RideOn\x01\x02' + b'x' * 64)
    info = fields(p.write(b'\x00\x08\x00')[0][1][1:])
    page = fields(fields(info[2])[1])
    assert fields(page[8]) == {1: 2, 2: 1}  # User input only, never trainer power.
    assert page[6] == b'0B-5050256C669C'
    assert p.write(b'\x00' + u(1, 1024))[0][1].hex() == '3c088008120608ffff031003'
    assert p.write(b'\x00' + u(1, 9999)) == []
    assert keypad({}).hex() == '2308ffffffff0f1a04080010001a0408011000'
    assert keypad({'right': {6: 0}}).hex() == '2308ffdfffff0f1a04080010001a0408011000'
    assert keypad({'left': {8: 99}}).hex() == '2308ffffffff0f1a04080010631a0408011000'
    state = play_state(neutral_buttons('left'), 'left')
    state[2] = 0  # Left upper button maps to up, not right-side Y.
    assert fields(keypad({'left': state})[1:])[1] == 0xfffffffd
    with pytest.raises(ProtocolError):
        play_state(neutral_buttons('left'), 'right')


def test_real_brake_capture_survives_swap_and_ride_translation():
    states={}
    for side,encoded in (('left',200),('right',199)):
        # User-labelled brake capture: field 8 changes, field 9 stays zero.
        raw=neutral_buttons(side).replace(b'\x40\x00',u(8,encoded))
        mapped=ButtonMapper(side).map(raw)
        states[side]=play_state(mapped,side)
        assert states[side][6]==1
    assert keypad(states).hex()=='2308ffffffff0f1a05080010c8011a05080110c701'


def test_real_native_tcp_gateway_pulses_independence_and_session_cleanup():
    async def run():
        worker = await setup()
        left, right = worker.sides.values()
        gateway = RideServer(left.application.port, right.application.port)
        server = await asyncio.start_server(gateway.accept, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        client = observer = None

        async def until(predicate):
            async with asyncio.timeout(3):
                while not predicate():
                    await asyncio.sleep(.01)

        async def frame_with(mask):
            async with asyncio.timeout(3):
                while True:
                    value = await client.notification(Z_ASYNC.hex())
                    if value[:1] == b'\x23' and fields(value[1:])[1] == mask:
                        return value

        try:
            client = Client(*await asyncio.open_connection('127.0.0.1', port))
            assert FC82 in service_uuids((await client.request(DISCOVER)).body)
            assert not (await client.request(CHARACTERISTICS, FC82)).code
            # Handshake before subscriptions: responses must be retained per session.
            assert not (await client.request(WRITE, Z_RX + b'RideOn\x02\x04')).code
            assert not gateway.owner.source_tasks
            await client.request(SUBSCRIBE, Z_TX + b'\x01')
            assert await client.notification(Z_TX.hex()) == b'RideOn\x02\x00'
            await client.request(SUBSCRIBE, Z_ASYNC + b'\x01')
            await until(lambda: left.active and right.active)
            await frame_with(0xffffffff)
            # Both inputs can coexist; each physical release clears only its own bit.
            press_right = neutral_buttons('right').replace(b'\x30\x01', b'\x30\x00')
            press_left = neutral_buttons('left').replace(b'\x30\x01', b'\x30\x00')
            right.publish_plain('00000002-19ca-4651-86e5-fa29dcdd09d1', press_right)
            await frame_with(0xffffefff)
            left.publish_plain('00000002-19ca-4651-86e5-fa29dcdd09d1', press_left)
            await frame_with(0xffffeeff)
            right.publish_plain('00000002-19ca-4651-86e5-fa29dcdd09d1', neutral_buttons('right'))
            await frame_with(0xfffffeff)
            # A reader may inspect, but cannot take a second input ownership.
            observer = Client(*await asyncio.open_connection('127.0.0.1', port))
            assert not (await observer.request(DISCOVER)).code
            assert (await observer.request(SUBSCRIBE, Z_ASYNC + b'\x01')).code
            # Dropped native side releases its held shift without dropping Zwift/right.
            left.application.owner.writer.close()
            await frame_with(0xffffffff)
            assert right.active
            await client.close()
            client = None
            await until(lambda: gateway.owner is None and not left.active and not right.active)
            assert not gateway.sessions or len(gateway.sessions) == 1  # observer
        finally:
            if client:
                await client.close()
            if observer:
                await observer.close()
            server.close()
            await server.wait_closed()
            for s in list(gateway.sessions):
                s.writer.close()
                await s.stop_sources()
            for side in worker.sides.values():
                await side.application.close()
    asyncio.run(run())
