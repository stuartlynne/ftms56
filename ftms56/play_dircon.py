"""DIRCON transport for the existing native left/right Play GATT profiles.

Uses Side.read/write/publish, including the original encrypted Play handshake.
No fake trainer service, Ride identity, or alternate button protocol is added.
"""

import asyncio
import hashlib
import socket
import time
from uuid import UUID

from .avahi import Publisher, SERVICE as MDNS_SERVICE
from .protocol import (
    DISCOVER,
    CHARACTERISTICS,
    READ,
    WRITE,
    SUBSCRIBE,
    NOTIFY,
    UNSUPPORTED,
    NO_SERVICE,
    NO_CHARACTERISTIC,
    WRITE_FAILED,
    Decoder,
    Packet,
    ProtocolError,
)


class Characteristic:
    def __init__(self, app, uuid, flags, value):
        self.app, self.uuid, self.flags, self.value = app, uuid, flags, value
        self.notifying = False
        self.properties = (
            (1 if "read" in flags else 0)
            | (2 if set(flags) & {"write", "write-without-response"} else 0)
            | (4 if set(flags) & {"notify", "indicate"} else 0)
        )

    def publish(self, value):
        self.value = bytes(value)
        if self.notifying and self.app.owner:
            self.app.owner.send(Packet(NOTIFY, body=UUID(self.uuid).bytes + self.value))


class Peer:
    def __init__(self, app, writer):
        self.app, self.writer = app, writer
        self.token = f"dircon:{id(self)}"
        self.out = asyncio.Queue(maxsize=128)

    def send(self, packet):
        if self.writer.is_closing():
            return
        try:
            self.out.put_nowait(packet.encode())
        except asyncio.QueueFull:
            self.writer.close()
            raise ProtocolError(
                "Slow DIRCON Play client exceeded output limit"
            ) from None

    async def flush(self):
        while True:
            data = await self.out.get()
            self.writer.write(data)
            await asyncio.wait_for(self.writer.drain(), 5)


class DirconApplication:
    def __init__(self, side):
        from .play_proxy import virtual_profile

        self.side = side
        self.services = virtual_profile(side)
        self.chars = {
            u: Characteristic(self, u, flags, value)
            for _, rows in self.services
            for u, flags, value in rows
        }
        self.port = side.worker.config.get(
            "dircon_" + side.name + "_port", 36873 if side.name == "left" else 36874
        )
        self.bind = side.worker.config.get("dircon_bind", "0.0.0.0")
        self.server = self.publisher = self.publisher_task = None
        self.owner = None
        self.peers = set()
        self.tasks = set()
        self.closed = False
        self.requests = 0
        self.connections = 0
        self.last_request = None

    @property
    def advertising(self):
        return bool(self.publisher and self.publisher.established)

    @classmethod
    async def create(cls, side):
        app = cls(side)
        app.server = await asyncio.start_server(app.accept, app.bind, app.port)
        return app

    async def advertise(self):
        from .play_proxy import SERVICE

        serial = (
            "ftms56-play-" + self.side.name + "-" + self.side.address.replace(":", "")
        )
        mac = "-".join(
            f"{x:02X}" for x in b"\x02" + hashlib.sha256(serial.encode()).digest()[:5]
        )
        self.publisher = Publisher(
            "Zwift Play-L 0056" if self.side.name == "left" else "Zwift Play-R 0057",
            MDNS_SERVICE,
            self.port,
            [
                f"serial-number={serial}",
                f"mac-address={mac}",
                f"ble-service-uuids={SERVICE}",
            ],
        )
        self.publisher_task = asyncio.create_task(self.publish_loop())

    async def publish_loop(self):
        try:
            while not self.closed:
                error = self.publisher.tick(time.monotonic())
                if error:
                    self.side.event("DIRCON advertisement: " + error)
                await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.side.virtual_error = (
                f"DIRCON advertisement: {type(exc).__name__}: {exc}"
            )
            self.side.virtual_fault.set()

    async def refresh_advertisement(self):
        # Persistent mDNS/TCP listeners stay available while physical links cycle.
        if self.publisher:
            self.publisher.retry_at = 0

    def claim(self, peer):
        if self.owner is not None and self.owner is not peer:
            return False
        self.owner = peer
        return True

    async def request(self, peer, packet):
        from .play_proxy import ASYNC

        self.requests += 1
        # Metadata only: never log handshake keys or encrypted frame bodies.
        self.last_request = dict(op=packet.op, bytes=len(packet.body))
        if packet.code or packet.op not in range(1, 6):
            return packet.reply(b"", code=UNSUPPORTED)
        if packet.op == DISCOVER:
            if packet.body:
                raise ProtocolError("Discovery body must be empty")
            return packet.reply(b"".join(UUID(u).bytes for u, _ in self.services))
        uuid = str(UUID(bytes=packet.uuid))
        self.last_request["uuid"] = uuid
        if packet.op in (CHARACTERISTICS, READ) and len(packet.body) != 16:
            raise ProtocolError("Invalid discovery/read length")
        if packet.op == CHARACTERISTICS:
            rows = next((rows for u, rows in self.services if u == uuid), None)
            if rows is None:
                return packet.reply(code=NO_SERVICE)
            return packet.reply(
                packet.uuid
                + b"".join(
                    UUID(u).bytes + bytes([self.chars[u].properties])
                    for u, _, _ in rows
                )
            )
        char = self.chars.get(uuid)
        if char is None:
            return packet.reply(code=NO_CHARACTERISTIC)
        if packet.op == READ:
            if not char.properties & 1:
                return packet.reply(code=UNSUPPORTED)
            value = await self.side.read(uuid)
            return packet.reply(packet.uuid + value)
        if packet.op == SUBSCRIBE:
            if packet.value not in (b"\x00", b"\x01"):
                raise ProtocolError("Invalid subscription value")
            if not char.properties & 4:
                return packet.reply(code=UNSUPPORTED)
            if not self.claim(peer):
                return packet.reply(code=UNSUPPORTED)
            char.notifying = packet.value == b"\x01"
            if uuid == ASYNC:
                if not char.notifying:
                    self.side.reset_repeat()
                elif self.side.virtual_crypto and self.side.virtual_crypto.ready:
                    self.side.neutralize(clear=False)
                    if self.side.active:
                        self.side.set_virtual("active")
            return packet.reply()
        if packet.op == WRITE:
            if not char.properties & 2 or not self.claim(peer):
                return packet.reply(code=UNSUPPORTED)
            if not packet.value:
                raise ProtocolError("Empty characteristic write")
            self.side.connected(peer.token, True)
            try:
                await asyncio.wait_for(self.side.write(uuid, packet.value), 8)
            except Exception as exc:
                self.side.virtual_error = (
                    f"DIRCON host write: {type(exc).__name__}: {exc}"
                )
                return packet.reply(code=WRITE_FAILED)
            return packet.reply()
        return packet.reply(code=UNSUPPORTED)

    async def receive(self, peer, reader):
        decoder = Decoder()
        while True:
            data = await asyncio.wait_for(
                reader.read(65536), 5 if decoder.buffer else None
            )
            if not data:
                return
            for packet in decoder.feed(data):
                peer.send(await self.request(peer, packet))

    async def accept(self, reader, writer):
        if self.closed or len(self.peers) >= 4:
            writer.close()
            await writer.wait_closed()
            return
        task = asyncio.current_task()
        self.tasks.add(task)
        peer = Peer(self, writer)
        self.peers.add(peer)
        self.connections += 1
        self.side.event("DIRCON TCP client connected")
        sock = writer.get_extra_info("socket")
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for key, value in (
            ("TCP_KEEPIDLE", 10),
            ("TCP_KEEPINTVL", 3),
            ("TCP_KEEPCNT", 3),
            ("TCP_USER_TIMEOUT", 15000),
        ):
            if hasattr(socket, key):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, key), value)
        jobs = [
            asyncio.create_task(self.receive(peer, reader)),
            asyncio.create_task(peer.flush()),
        ]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.side.event(f"DIRCON TCP client: {type(exc).__name__}: {exc}")
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            if self.owner is peer:
                self.owner = None
                self.side.connected(peer.token, False)
                for char in self.chars.values():
                    char.notifying = False
                # A probe can subscribe before any write/connected event.
                self.side.reset_repeat()
            self.peers.discard(peer)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            self.tasks.discard(task)
            self.side.event("DIRCON TCP client disconnected")

    async def disconnect_host(self, token):
        for peer in list(self.peers):
            if peer.token == token:
                peer.writer.close()

    def status(self):
        return dict(
            port=self.port,
            listening=bool(self.server and self.server.is_serving()),
            advertised=self.advertising,
            clients=len(self.peers),
            connections=self.connections,
            requests=self.requests,
            last_request=self.last_request,
        )

    async def close(self):
        self.closed = True
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        if self.publisher_task:
            self.publisher_task.cancel()
            await asyncio.gather(self.publisher_task, return_exceptions=True)
        if self.publisher:
            await asyncio.to_thread(self.publisher.close)
        for peer in list(self.peers):
            peer.writer.close()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*list(self.tasks), return_exceptions=True)
