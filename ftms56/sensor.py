"""Nonblocking read-only BLE sensor connection, isolated from trainer control."""

from collections import deque
from uuid import uuid4
from .protocol import (
    CHARACTERISTICS,
    READ,
    SUBSCRIBE,
    NOTIFY,
    Decoder,
    Packet,
    ProtocolError,
    characteristics,
)


class SensorConnection:
    service = measurement_uuid = None
    read_uuids = ()
    label = "sensor"

    def __init__(self, address, adapter, emit, timeout=35, pair=False):
        self.address, self.adapter, self.emit, self.timeout = (
            address,
            adapter,
            emit,
            timeout,
        )
        self.pair = pair
        self.session = None
        self.worker = None
        self.ready = False
        self.error = None
        self.next_connect = 0
        self.backoff = 0.5
        self.current = None
        self.queue = deque()
        self.sequence = 0
        self.out = bytearray()
        self.decoder = Decoder()
        self.connect_deadline = 0
        self.partial_since = None

    def close(self):
        if self.worker:
            getattr(self.worker, "close_async", self.worker.close)()
            self.worker = None
        self.ready = False

    def fail(self, message, now):
        self.close()
        self.error = message
        self.next_connect = now + self.backoff
        self.backoff = min(10, self.backoff * 2)
        self.current = None
        self.queue.clear()
        self.out.clear()
        self.decoder = Decoder()
        self.partial_since = None
        self.reset_measurement()

    def reset_measurement(self):
        pass

    def read_value(self, uuid, value):
        pass

    def packet(self, packet, now):
        from .ble import READY

        if packet.op == 0:
            if (
                packet.code
                or packet.body != READY
                or self.current
                or self.queue
                or self.ready
            ):
                raise ProtocolError(
                    self.label + " BLE helper: " + packet.body.decode(errors="replace")
                )
            self.queue.append(Packet(CHARACTERISTICS, body=self.service))
            return
        if packet.op == NOTIFY:
            if packet.uuid == self.measurement_uuid:
                self.measurement(packet.value, now)
            return
        if (
            self.current is None
            or packet.op != self.current.op
            or packet.seq != self.current.seq
        ):
            raise ProtocolError(self.label + " reply does not match request")
        request, self.current = self.current, None
        if not packet.code and packet.uuid != request.uuid:
            raise ProtocolError(self.label + " reply UUID mismatch")
        if request.op == CHARACTERISTICS:
            if packet.code:
                raise ProtocolError(self.label + " service missing")
            chars = characteristics(packet.body)
            if not chars.get(self.measurement_uuid, 0) & 4:
                raise ProtocolError(self.label + " measurement notifications missing")
            self.queue.append(Packet(SUBSCRIBE, body=self.measurement_uuid + b"\x01"))
            for uuid in self.read_uuids:
                if chars.get(uuid, 0) & 1:
                    self.queue.append(Packet(READ, body=uuid))
        elif request.op == SUBSCRIBE:
            if packet.code:
                raise ProtocolError(self.label + " rejected measurement subscription")
            self.ready, self.error, self.backoff = True, None, 0.5
        elif not packet.code:
            self.read_value(request.uuid, packet.value)

    def tick(self, now):
        try:
            if self.worker is None:
                if now < self.next_connect:
                    return
                from .ble import BleWorker
                if getattr(BleWorker, "is_retiring", lambda *_: False)(self.address, self.adapter):
                    return

                self.worker = (
                    BleWorker(self.address, self.adapter, self.timeout, pair=True)
                    if self.pair
                    else BleWorker(self.address, self.adapter, self.timeout)
                )
                self.session = str(uuid4())
                self.worker.sock.setblocking(False)
                self.connect_deadline = now + self.timeout + 2
            if not self.ready and now >= self.connect_deadline:
                raise TimeoutError(self.label + " BLE connection timed out")
            for _ in range(4):
                try:
                    data = self.worker.sock.recv(65536)
                except BlockingIOError:
                    break
                if not data:
                    raise ConnectionError(self.label + " BLE disconnected")
                for packet in self.decoder.feed(data):
                    self.packet(packet, now)
                if self.decoder.buffer and self.partial_since is None:
                    self.partial_since = now
                elif not self.decoder.buffer:
                    self.partial_since = None
            if self.partial_since is not None and now - self.partial_since > 5:
                raise TimeoutError("partial sensor frame timed out")
            if self.current and now >= self.request_deadline:
                raise TimeoutError(self.label + " GATT request timed out")
            if self.current is None and self.queue:
                p = self.queue.popleft()
                self.sequence = (self.sequence + 1) % 256
                self.current = Packet(p.op, self.sequence, body=p.body)
                self.request_deadline = now + 5
                self.out.extend(self.current.encode())
            if self.out:
                try:
                    sent = self.worker.sock.send(self.out)
                    if not sent:
                        raise ConnectionError(self.label + " helper write closed")
                    del self.out[:sent]
                except BlockingIOError:
                    pass
        except (OSError, ProtocolError, ValueError) as exc:
            self.fail(f"{type(exc).__name__}: {exc}", now)
