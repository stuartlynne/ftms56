"""Native Play protocol over actual TCP; no BLE emulator or Ride framing."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from ftms56.play_dircon import DirconApplication
from ftms56.play_proxy import (
    Side,
    Worker,
    ASYNC,
    RX,
    TX,
    SERVICE,
    BATTERY,
    configuration,
)
from ftms56.play_protocol import Endpoint, neutral_buttons
from ftms56.protocol import (
    Packet,
    Decoder,
    DISCOVER,
    CHARACTERISTICS,
    READ,
    WRITE,
    SUBSCRIBE,
    NOTIFY,
    service_uuids,
    characteristics,
)
from test_bridge import free_port


def config():
    return dict(
        central_adapter="AA:BB:CC:DD:EE:01",
        virtual_transport="dircon",
        dircon_bind="127.0.0.1",
        dircon_left_port=free_port(),
        dircon_right_port=free_port(),
        hardware_enabled=False,
        swap=False,
        shift_field=6,
        threshold=50,
        left=dict(physical="AA:BB:CC:DD:EE:02", adapter="AA:BB:CC:DD:EE:03"),
        right=dict(physical="AA:BB:CC:DD:EE:04", adapter="AA:BB:CC:DD:EE:05"),
    )


class Client:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.decoder = Decoder()
        self.packets = []
        self.seq = 0

    async def receive(self, predicate):
        async def run():
            while True:
                for p in self.packets:
                    if predicate(p):
                        self.packets.remove(p)
                        return p
                raw = await self.reader.read(65536)
                assert raw, "Unexpected TCP disconnect"
                self.packets.extend(self.decoder.feed(raw))

        return await asyncio.wait_for(run(), 2)

    async def request(self, op, body=b"", fragment=False):
        self.seq = (self.seq + 1) % 256
        p = Packet(op, self.seq, body=body)
        raw = p.encode()
        if fragment:
            self.writer.write(raw[:3])
            await self.writer.drain()
            await asyncio.sleep(0.01)
            self.writer.write(raw[3:])
        else:
            self.writer.write(raw)
        await self.writer.drain()
        return await self.receive(lambda r: r.op == op and r.seq == p.seq)

    async def notification(self, uuid):
        return (
            await self.receive(lambda p: p.op == NOTIFY and p.uuid == UUID(uuid).bytes)
        ).value

    async def close(self):
        self.writer.close()
        await self.writer.wait_closed()
        await asyncio.sleep(0.01)


async def open_client(side):
    return Client(*await asyncio.open_connection("127.0.0.1", side.application.port))


async def setup():
    worker = Worker(config())
    for name in ("left", "right"):
        side = Side(
            worker, name, dict(adapter=None, address=worker.config[name]["adapter"])
        )
        worker.sides[name] = side
        side.application = await DirconApplication.create(side)
        side.set_virtual("advertise")
    return worker


async def pair(side):
    client = await open_client(side)
    for uuid in (ASYNC, TX):
        assert not (await client.request(SUBSCRIBE, UUID(uuid).bytes + b"\x01")).code
    host = Endpoint()
    assert not (
        await client.request(WRITE, UUID(RX).bytes + host.hello(), fragment=True)
    ).code
    host.accept_device(await client.notification(TX))
    assert host.decrypt(await client.notification(ASYNC)) == neutral_buttons(side.name)
    assert side.active
    return client, host


def test_native_play_two_tcp_sessions_encrypted_buttons_haptics_and_reconnection():
    async def run():
        worker = await setup()
        left, right = worker.sides.values()
        clients = []
        try:
            for side in (left, right):
                probe = await open_client(side)
                services = service_uuids((await probe.request(DISCOVER)).body)
                assert UUID(SERVICE).bytes in services
                chars = characteristics(
                    (await probe.request(CHARACTERISTICS, UUID(SERVICE).bytes)).body
                )
                assert chars[UUID(RX).bytes] == 2 and chars[UUID(TX).bytes] == 5
                assert (await probe.request(READ, UUID(BATTERY).bytes)).value == b"\x00"
                await probe.close()
            lc, lh = await pair(left)
            clients.append(lc)
            rc, rh = await pair(right)
            clients.append(rc)
            assert left.virtual_crypto is not right.virtual_crypto
            # Unchanged button/haptic path, with only the physical BLE write mocked.
            writes = []

            async def hardware(uuid, value, encrypted=False, deadline=None):
                writes.append((uuid, value, encrypted))
                return True

            left.write_hardware = hardware
            plaintext = b"\x12haptic-test"
            assert not (
                await lc.request(WRITE, UUID(RX).bytes + lh.encrypt(plaintext))
            ).code
            assert writes == [(RX, plaintext, True)]
            button = neutral_buttons("left")
            left.publish_plain(ASYNC, button)
            assert lh.decrypt(await lc.notification(ASYNC)) == button
            # Second peer can inspect without stealing the keyed session.
            observer = await open_client(left)
            assert not (await observer.request(DISCOVER)).code
            assert (await observer.request(SUBSCRIBE, UUID(ASYNC).bytes + b"\x01")).code
            await observer.close()
            assert left.active and right.active
            old = left.virtual_crypto
            await lc.close()
            clients.remove(lc)
            assert not left.virtual_connected and left.virtual_crypto is None
            assert right.active
            left.publish_plain(ASYNC, button)  # No stale state buffered for next host.
            new, host = await pair(left)
            clients.append(new)
            assert left.virtual_crypto is not old
            right.publish_plain(ASYNC, b"\x15")
            assert rh.decrypt(await rc.notification(ASYNC)) == b"\x15"
        finally:
            for c in clients:
                await c.close()
            for side in worker.sides.values():
                await side.application.close()

    asyncio.run(run())


def test_burst_discovery_subscription_and_handshake_and_malformed_peer():
    async def run():
        worker = await setup()
        side = worker.sides["left"]
        c = await open_client(side)
        try:
            host = Endpoint()
            requests = [
                Packet(DISCOVER, 10),
                Packet(CHARACTERISTICS, 11, body=UUID(SERVICE).bytes),
                Packet(SUBSCRIBE, 12, body=UUID(TX).bytes + b"\x01"),
                Packet(SUBSCRIBE, 13, body=UUID(ASYNC).bytes + b"\x01"),
                Packet(WRITE, 14, body=UUID(RX).bytes + host.hello()),
            ]
            c.writer.write(b"".join(p.encode() for p in requests))
            await c.writer.drain()
            for p in requests:
                assert not (
                    await c.receive(lambda q: q.op == p.op and q.seq == p.seq)
                ).code
            host.accept_device(await c.notification(TX))
            assert host.decrypt(await c.notification(ASYNC)) == neutral_buttons("left")
            assert side.active
            # Invalid write permission is rejected without destroying the session.
            assert (await c.request(WRITE, UUID(BATTERY).bytes + b"\x01")).code
            bad = await open_client(side)
            bad.writer.write(
                Packet(SUBSCRIBE, 1, body=UUID(ASYNC).bytes + b"\x01\x00").encode()
            )
            await bad.writer.drain()
            assert await asyncio.wait_for(bad.reader.read(), 1) == b""
            await bad.close()
            assert side.active
        finally:
            await c.close()
            for s in worker.sides.values():
                await s.application.close()

    asyncio.run(run())


def test_play_dircon_mdns_native_service_and_side_specific_identity(monkeypatch):
    class Ad:
        established = True

        def __init__(self, name, service, port, txt):
            self.args = (name, service, port, txt)

        def tick(self, now):
            return None

        def close(self):
            pass

    monkeypatch.setattr("ftms56.play_dircon.Publisher", Ad)

    async def run():
        worker = await setup()
        try:
            for side in worker.sides.values():
                await side.application.advertise()
            ads = [s.application.publisher.args for s in worker.sides.values()]
            assert [a[0] for a in ads] == ["Zwift Play-L 0056", "Zwift Play-R 0057"]
            assert all(a[1] == "_wahoo-fitness-tnp._tcp" for a in ads)
            assert all("ble-service-uuids=" + SERVICE in a[3] for a in ads)
            assert (
                ads[0][2] != ads[1][2]
                and ads[0][3][0] != ads[1][3][0]
                and ads[0][3][1] != ads[1][3][1]
            )
            assert all(
                s.status()["virtual_transport"] == "dircon"
                for s in worker.sides.values()
            )
        finally:
            for s in worker.sides.values():
                await s.application.close()

    asyncio.run(run())


def test_transport_configuration_validation(tmp_path):
    path = tmp_path / "play.json"
    cfg = config()
    cfg["right"]["adapter"] = cfg["left"]["adapter"]
    path.write_text(json.dumps(cfg))
    assert configuration(path)["virtual_transport"] == "dircon"
    cfg["virtual_transport"] = "ble"
    path.write_text(json.dumps(cfg))
    with pytest.raises(ValueError):
        configuration(path)
    cfg["virtual_transport"] = "dircon"
    cfg["dircon_right_port"] = cfg["dircon_left_port"]
    path.write_text(json.dumps(cfg))
    with pytest.raises(ValueError):
        configuration(path)
