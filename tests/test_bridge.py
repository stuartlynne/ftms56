"""Socket-level checks with an independent trainer peer; no test worker threads."""

import json
import select
import socket
import struct
import subprocess
import sys
import time

import pytest

from ftms56.bridge import Bridge, Config
from ftms56.physics import equivalent_grade
from ftms56.protocol import (BIKE_DATA, CHARACTERISTICS, CONTROL, DISCOVER, FEATURES,
                             CYCLING_POWER, WAHOO_CONTROL, wahoo_circumference,
                             FTMS, NOTIFY, POWER_RANGE, READ, SUBSCRIBE, WRITE, Z_ASYNC,
                             Z_RX, Z_TX, ZWIFT, Decoder, Packet, parse_simulation,
                             service_uuids, simulation)
from ftms56.zwift import bytes_field, uint_field
from ftms56.zwift import GEAR_RATIOS


@pytest.mark.parametrize("indication_first", [False, True])
def test_circumference_all_gears_absolute_updates_and_restoration(indication_first):
    h = Harness("circumference")
    try:
        h.trainer.indication_first = indication_first
        assert h.bridge.circumference_written == 2.0
        client = h.connect("kickr6")
        # Start at a nondefault gear, then skip around: no accumulated shift state.
        for seq, ratio in enumerate([GEAR_RATIOS[-1], *GEAR_RATIOS, 2.6099, 4.2399, 5.4899], 1):
            value = b"\x04" + bytes_field(5, uint_field(2, round(ratio * 10000)))
            assert h.request(client, Packet(WRITE, seq, body=Z_RX + value)).code == 0
            expected = round(2 * ratio / 1.68, 4)
            h.until(lambda: h.bridge.circumference_written == expected)
            assert h.bridge.ratio_matches_table is True
        circumference_writes = lambda: [c for c in h.trainer.commands if c[0] == 0x48]
        count = len(circumference_writes())
        h.request(client, Packet(WRITE, 30, body=Z_RX + value))
        for _ in range(20):
            h.tick()
        assert len(circumference_writes()) == count  # Unchanged ratio is not rewritten.
        # A flat remains flat: no equivalent-grade gearing is also applied.
        assert all(parse_simulation(c)[0] == 0 for c in h.trainer.commands if c[0] == 0x11)
        client.close()
        h.until(lambda: h.bridge.active_profile is None and circumference_writes()[-1] == wahoo_circumference(2))
    finally:
        h.close()


def test_circumference_unknown_ratio_range_and_erg():
    h = Harness("circumference")
    try:
        client = h.connect("kickr6")
        for seq, ratio in [(1, 2.1234), (2, 8.0)]:
            value = b"\x04" + bytes_field(5, uint_field(2, round(ratio * 10000)))
            h.request(client, Packet(WRITE, seq, body=Z_RX + value))
            if seq == 1:
                h.until(lambda: h.bridge.circumference_written == round(2 * ratio / 1.68, 4))
                assert h.bridge.ratio_matches_table is False
                previous = h.bridge.circumference_written
            else:
                assert h.bridge.circumference_error is not None
                assert h.bridge.circumference_written == previous
        erg = b"\x04" + uint_field(3, 250)
        h.request(client, Packet(WRITE, 3, body=Z_RX + erg))
        h.until(lambda: h.trainer.commands[-1] == b"\x05\xfa\x00" and h.bridge.current is None)
        assert h.bridge.circumference_written == 2
        assert h.bridge.zwift.mode == "ERG"
    finally:
        h.close()


def test_circumference_write_rejection_does_not_update_acknowledged_value():
    h = Harness("circumference")
    try:
        client = h.connect("kickr6")
        h.trainer.reject_wahoo = True
        value = b"\x04" + bytes_field(5, uint_field(2, 54900))
        h.request(client, Packet(WRITE, 1, body=Z_RX + value))
        h.until(lambda: not h.bridge.ready)
        assert h.bridge.circumference_written is None
        assert any("rejected circumference" in e["message"] for e in h.bridge.events)
    finally:
        h.close()


def test_circumference_tcp_ack_alone_is_not_confirmation():
    h = Harness("circumference")
    try:
        client = h.connect("kickr6")
        h.trainer.suppress_wahoo_result = True
        value = b"\x04" + bytes_field(5, uint_field(2, 54900))
        h.request(client, Packet(WRITE, 1, body=Z_RX + value))
        h.until(lambda: h.bridge.current is not None and h.bridge.current.wahoo and h.bridge.current.reply is not None)
        assert h.bridge.circumference_written == 2
        assert h.bridge.circumference_requested == 6.5357
        h.trainer.notify(WAHOO_CONTROL, b"\x01\x48\x01\x00" + struct.pack("<H", 65357))
        h.until(lambda: h.bridge.circumference_written == 6.5357)
    finally:
        h.close()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_rename_shifting_profile_and_hide_pass_through_advertisement(h, monkeypatch):
    class Advertisement:
        established = True
        def __init__(self, name, service, port, txt):
            self.command = ["avahi-publish-service", name, service, str(port), *txt]
        def close(self):
            pass

    monkeypatch.setattr("ftms56.bridge.Publisher", Advertisement)
    h.bridge.config.mdns = True
    h.bridge.config.hide_kickr5 = True
    h.bridge.config.shifting_name = "KICKR5_54BD"
    h.bridge._publish()
    assert len(h.bridge.publishers) == 2  # Shifting profile and HTTP status only.
    ad = h.bridge.publishers[0].command
    assert ad[1] == "KICKR5_54BD"
    assert ad[3] == str(h.bridge.config.kickr6_port)
    assert any("00000001-19ca-4651-86e5-fa29dcdd09d1" in v for v in ad)
    assert h.bridge.status()["links"]["kickr5"]["advertised"] is False
    old_mac = next(v for v in ad if v.startswith("mac-address="))
    h.bridge.config.shifting_id = "ftms56-kickr5-name-test"
    h.bridge._publish()
    fresh = h.bridge.publishers[0].command
    assert "serial-number=ftms56-kickr5-name-test" in fresh
    assert next(v for v in fresh if v.startswith("mac-address=")) != old_mac
    assert fresh[1] == "KICKR5_54BD"


class Trainer:
    """Fake only the trainer-side FTMS contract, not bridge implementation paths."""

    def __init__(self):
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.listener.setblocking(False)
        self.port = self.listener.getsockname()[1]
        self.peers = {}
        self.commands = []
        self.requests = []
        self.silent = False
        self.indication_first = False
        self.deny_control = False
        self.features = bytes.fromhex("034000000c600000")
        self.wahoo = False
        self.reject_wahoo = False
        self.suppress_wahoo_result = False

    def tick(self):
        readable, _, _ = select.select([self.listener, *self.peers], [], [], 0)
        for sock in readable:
            if sock is self.listener:
                peer, _ = sock.accept()
                peer.setblocking(False)
                peer.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.peers[peer] = (Decoder(), set())
                continue
            data = sock.recv(65536)
            if not data:
                del self.peers[sock]
                sock.close()
                continue
            decoder, subscriptions = self.peers[sock]
            for packet in decoder.feed(data):
                self.requests.append(packet)
                if self.silent:
                    continue
                indication = b""
                if packet.op == DISCOVER:
                    body = FTMS + (CYCLING_POWER if self.wahoo else b"")
                elif packet.op == CHARACTERISTICS:
                    if packet.uuid == CYCLING_POWER:
                        body = CYCLING_POWER + WAHOO_CONTROL + b"\x06"
                    else:
                        body = FTMS + b"".join(u + bytes([p]) for u, p in [
                            (FEATURES, 1), (CONTROL, 6), (BIKE_DATA, 4), (POWER_RANGE, 1)])
                elif packet.op == READ:
                    value = self.features if packet.uuid == FEATURES else struct.pack("<hhH", 0, 2000, 1)
                    body = packet.uuid + value
                elif packet.op == SUBSCRIBE:
                    if packet.value == b"\x01":
                        subscriptions.add(packet.uuid)
                    else:
                        subscriptions.discard(packet.uuid)
                    body = packet.uuid
                elif packet.op == WRITE:
                    self.commands.append(packet.value)
                    body = packet.uuid
                    if packet.uuid == WAHOO_CONTROL:
                        if self.reject_wahoo:
                            sock.sendall(packet.reply(code=6).encode())
                            continue
                        assert WAHOO_CONTROL in subscriptions
                        indication = Packet(NOTIFY, 77, body=WAHOO_CONTROL + b"\x01\x48\x01\x00" + packet.value[1:]).encode()
                        if self.suppress_wahoo_result:
                            indication = b""
                    else:
                        assert CONTROL in subscriptions, "control indications must be enabled before writes"
                        result = 5 if self.deny_control and packet.value == b"\x00" else 1
                        indication = Packet(NOTIFY, 77, body=CONTROL + bytes([0x80, packet.value[0], result])).encode()
                else:
                    raise AssertionError(packet)
                reply = packet.reply(body).encode()
                wire = indication + reply if self.indication_first else reply + indication
                if packet.op == SUBSCRIBE and packet.uuid == BIKE_DATA and packet.value == b"\x01":
                    # Deliberately coalesce the write reply and first telemetry frame.
                    wire += Packet(NOTIFY, 78, body=BIKE_DATA + struct.pack("<HHHh", 4 | 64, 3000, 180, 250)).encode()
                sock.sendall(wire)

    def notify(self, uuid, value):
        for sock, (_, subscriptions) in self.peers.items():
            if uuid in subscriptions:
                sock.sendall(Packet(NOTIFY, 78, body=uuid + value).encode())

    def disconnect(self):
        for peer in self.peers:
            peer.close()
        self.peers.clear()

    def close(self):
        self.disconnect()
        self.listener.close()


class Harness:
    def __init__(self, shift_mode="grade"):
        self.trainer = Trainer()
        self.trainer.wahoo = shift_mode == "circumference"
        self.bridge = Bridge(Config("127.0.0.1", trainer_port=self.trainer.port, bind="127.0.0.1",
                                    http_port=free_port(), kickr5_port=free_port(), kickr6_port=free_port(),
                                    mdns=False, request_timeout=.2, heartbeat_interval=.3, shift_mode=shift_mode))
        self.sockets = []
        self.buffers = {}
        self.bridge.start()
        self.until(lambda: self.bridge.ready)

    def tick(self):
        self.trainer.tick()
        self.bridge.step(.001)

    def until(self, predicate, timeout=2):
        deadline = time.monotonic() + timeout
        while not predicate():
            self.tick()
            if time.monotonic() > deadline:
                raise AssertionError("timed out: " + repr(self.bridge.status()))

    def connect(self, profile="kickr5"):
        port = self.bridge.config.kickr5_port if profile == "kickr5" else self.bridge.config.kickr6_port
        sock = socket.create_connection(("127.0.0.1", port), timeout=1)
        sock.setblocking(False)
        self.sockets.append(sock)
        self.buffers[sock] = (Decoder(), [])
        self.tick()
        return sock

    def received(self, sock):
        decoder, packets = self.buffers[sock]
        while True:
            try:
                data = sock.recv(65536)
                if not data:
                    return packets
                packets.extend(decoder.feed(data))
            except BlockingIOError:
                return packets

    def request(self, sock, packet):
        sock.sendall(packet.encode())
        self.until(lambda: any(p.op == packet.op and p.seq == packet.seq for p in self.received(sock)))
        packets = self.buffers[sock][1]
        reply = next(p for p in packets if p.op == packet.op and p.seq == packet.seq)
        packets.remove(reply)
        return reply

    def close(self):
        for sock in self.sockets:
            sock.close()
        self.bridge.close()
        self.trainer.close()


@pytest.fixture
def h():
    harness = Harness()
    try:
        yield harness
    finally:
        harness.close()


def test_pass_through_sequence_mapping_and_fragmented_request(h):
    client = h.connect()
    assert h.request(client, Packet(DISCOVER, 255)).body == FTMS
    encoded = Packet(READ, 0, body=FEATURES).encode()
    client.sendall(encoded[:3])
    for _ in range(3):
        h.tick()
    assert not h.received(client)
    client.sendall(encoded[3:])
    h.until(lambda: bool(h.received(client)))
    assert h.received(client)[0] == Packet(READ, 0, body=FEATURES + h.trainer.features)


def test_upstream_sequence_wrap_is_independent_of_client(h):
    client = h.connect()
    h.bridge.sequence = 254
    assert h.request(client, Packet(READ, 17, body=FEATURES)).seq == 17
    assert h.request(client, Packet(READ, 19, body=FEATURES)).seq == 19
    assert [p.seq for p in h.trainer.requests[-2:]] == [255, 0]


def test_partial_socket_writes_preserve_entire_frame(h):
    client = h.connect()
    channel = next(iter(h.bridge.clients))
    channel.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
    packet = Packet(NOTIFY, body=BIKE_DATA + b"x" * 60000)
    h.bridge._send(channel, packet)
    h.tick()
    assert channel.out  # Kernel accepted only part of the queued frame.
    h.until(lambda: bool(h.received(client)))
    assert h.received(client) == [packet]
    assert not channel.out


def test_profiles_exclusive_but_same_profile_multiple_connections(h):
    first = h.connect()
    second = h.connect()
    assert h.request(first, Packet(DISCOVER, 1)).code == 0
    assert h.request(second, Packet(DISCOVER, 1)).code == 0
    rejected = h.connect("kickr6")
    h.until(lambda: h.bridge.counters["rejected_clients"] == 1)
    assert rejected.recv(1) == b""
    assert h.bridge.active_profile == "kickr5"


def test_notification_subscription_union(h):
    first, second = h.connect(), h.connect()
    h.request(first, Packet(SUBSCRIBE, 1, body=BIKE_DATA + b"\x01"))
    h.request(second, Packet(SUBSCRIBE, 2, body=BIKE_DATA + b"\x01"))
    h.request(first, Packet(SUBSCRIBE, 3, body=BIKE_DATA + b"\x00"))
    h.received(first).clear()
    h.received(second).clear()
    h.trainer.notify(BIKE_DATA, bytes.fromhex("4400b80bb400fa00"))
    h.until(lambda: any(p.op == NOTIFY for p in h.received(second)))
    assert not h.received(first)


@pytest.mark.parametrize("indication_first", [False, True])
def test_control_ack_and_indication_order(h, indication_first):
    h.trainer.indication_first = indication_first
    client = h.connect()
    h.request(client, Packet(SUBSCRIBE, 1, body=CONTROL + b"\x01"))
    reply = h.request(client, Packet(WRITE, 2, body=CONTROL + b"\x00"))
    assert reply.code == 0
    h.until(lambda: any(p.op == NOTIFY for p in h.received(client)))
    assert next(p for p in h.received(client) if p.op == NOTIFY).value == b"\x80\x00\x01"
    assert h.bridge.control_ready


def test_virtual_service_handshake_and_simulation_translation(h):
    client = h.connect("kickr6")
    assert service_uuids(h.request(client, Packet(DISCOVER, 1)).body) == [FTMS, ZWIFT]
    reply = h.request(client, Packet(CHARACTERISTICS, 2, body=ZWIFT))
    assert len(reply.body) == 16 + 3 * 17
    for seq, uuid in [(3, Z_TX), (4, Z_ASYNC)]:
        h.request(client, Packet(SUBSCRIBE, seq, body=uuid + b"\x01"))
    # Actual Zwift's negotiation flags from the interactive LAN trace.
    assert h.request(client, Packet(WRITE, 5, body=Z_RX + b"RideOn\x02\x04")).code == 0
    h.until(lambda: any(p.op == NOTIFY and p.value == b"RideOn\x02\x00" for p in h.received(client)))
    gear = b"\x04" + bytes_field(5, uint_field(2, 54900))
    assert h.request(client, Packet(WRITE, 6, body=Z_RX + gear)).code == 0
    h.until(lambda: h.bridge.counters["translated_commands"] >= 1)
    assert h.trainer.commands[0] == b"\x00"
    translated = next(c for c in h.trainer.commands if c[0] == 0x11)
    assert parse_simulation(translated)[0] > 0
    assert h.bridge.telemetry.power == 250
    assert h.bridge.zwift.gear == 24
    assert h.bridge.status()["trainer_grade"] == parse_simulation(translated)[0]


def test_control_already_acquired_still_subscribes_to_telemetry(h):
    client = h.connect("kickr6")
    h.request(client, Packet(WRITE, 1, body=CONTROL + b"\x00"))
    assert h.bridge.control_ready
    h.request(client, Packet(WRITE, 2, body=Z_RX + bytes.fromhex("042a0410c0bb01")))
    h.until(lambda: h.bridge.counters["translated_commands"] > 0)
    assert BIKE_DATA in h.bridge.internal_subscriptions


def test_erg_cancels_queued_simulation(h):
    client = h.connect("kickr6")
    h.request(client, Packet(WRITE, 1, body=Z_RX + bytes.fromhex("042a0410c0bb01")))
    h.until(lambda: h.bridge.counters["translated_commands"] > 0)
    h.request(client, Packet(WRITE, 2, body=Z_RX + b"\x04" + uint_field(3, 250)))
    h.until(lambda: h.trainer.commands[-1] == b"\x05\xfa\x00")
    for _ in range(20):
        h.tick()
    assert h.trainer.commands[-1] == b"\x05\xfa\x00"
    assert h.bridge.zwift.mode == "ERG"


def test_denied_control_never_executes_translated_load(h):
    h.trainer.deny_control = True
    client = h.connect("kickr6")
    h.request(client, Packet(WRITE, 1, body=Z_RX + bytes.fromhex("042a0410c0bb01")))
    h.until(lambda: not h.bridge.clients)
    assert h.trainer.commands == [b"\x00"]
    assert not h.bridge.control_ready


def test_stale_telemetry_requests_neutral_once(h):
    client = h.connect("kickr6")
    h.request(client, Packet(WRITE, 1, body=Z_RX + bytes.fromhex("042a0410c0bb01")))
    h.until(lambda: h.bridge.counters["translated_commands"] > 0)
    h.bridge.telemetry.speed_updated -= 10
    h.bridge.telemetry.cadence_updated -= 10
    h.bridge.last_translation = 0
    h.until(lambda: h.bridge.stale_telemetry and h.bridge.current is None and not h.bridge.queue)
    assert parse_simulation(h.trainer.commands[-1])[0] == 0
    count = len(h.trainer.commands)
    for _ in range(10):
        h.tick()
    assert len(h.trainer.commands) == count


def test_disconnect_clears_commands_and_reconnects_without_replay(h):
    client = h.connect("kickr6")
    h.request(client, Packet(DISCOVER, 1))
    h.trainer.disconnect()
    h.until(lambda: not h.bridge.ready)
    assert not h.bridge.clients
    assert not h.bridge.queue
    h.bridge.next_connect = 0
    h.until(lambda: h.bridge.ready)
    assert h.bridge.zwift.ratio is None
    assert not h.trainer.commands


def test_last_client_release_allows_trainer_cleanup_without_blocking(h):
    client = h.connect()
    h.request(client, Packet(DISCOVER, 1))
    client.close()
    h.until(lambda: not h.bridge.clients)
    assert not h.bridge.ready and h.bridge.upstream is None
    assert h.bridge.next_connect > time.monotonic() + .5
    # No sleep in the application: the selector is still available during cooldown.
    h.bridge.next_connect = 0
    h.until(lambda: h.bridge.ready)
    assert not h.trainer.commands


def test_silent_trainer_heartbeat_timeout(h):
    h.trainer.silent = True
    h.bridge.next_heartbeat = 0
    h.until(lambda: not h.bridge.ready)
    assert any("timed out" in e["message"] for e in h.bridge.events)


def test_http_status_health_and_slow_header_deadline(h):
    sock = socket.create_connection(("127.0.0.1", h.bridge.config.http_port), timeout=1)
    sock.setblocking(False)
    h.sockets.append(sock)
    sock.sendall(b"GET /api/status HTTP/1.1\r\nHost: test\r\n\r\n")
    wire = bytearray()

    def got_http():
        try:
            wire.extend(sock.recv(65536))
        except BlockingIOError:
            pass
        return b"\r\n\r\n" in wire and wire.endswith(b"}")

    h.until(got_http)
    status = json.loads(wire.split(b"\r\n\r\n", 1)[1])
    assert status["ready"] and status["shifting_experimental"]
    assert status["clients"] == 0


def test_slow_http_and_incomplete_frame_deadlines(h):
    sock = socket.create_connection(("127.0.0.1", h.bridge.config.http_port), timeout=1)
    h.sockets.append(sock)
    h.tick()
    channel = next(c for c in h.bridge.channels if c.kind == "http")
    channel.opened -= 6
    h.tick()
    assert sock.recv(1) == b""
    client = h.connect()
    client.sendall(b"\x01\x03")
    h.until(lambda: any(c.partial_since is not None for c in h.bridge.clients))
    channel = next(iter(h.bridge.clients))
    channel.partial_since -= 6
    h.tick()
    assert not h.bridge.clients


def test_virtual_telemetry_and_handshake_do_not_acquire_control(h):
    client = h.connect("kickr6")
    h.request(client, Packet(SUBSCRIBE, 1, body=Z_ASYNC + b"\x01"))
    h.request(client, Packet(SUBSCRIBE, 2, body=Z_TX + b"\x01"))
    h.request(client, Packet(WRITE, 3, body=Z_RX + b"RideOn\x02\x00"))
    h.bridge.last_riding_data = 0
    h.until(lambda: any(p.op == NOTIFY and p.uuid == Z_ASYNC and p.value.startswith(b"\x03") for p in h.received(client)))
    assert h.trainer.commands == []
    assert not h.bridge.control_ready
    assert h.bridge.telemetry.power == 250


def test_inspector_cli_reads_coalesced_telemetry_without_control_writes(h):
    process = subprocess.Popen([sys.executable, "-m", "ftms56", "inspect", "--trainer", "127.0.0.1",
                                "--trainer-port", str(h.trainer.port), "--sample-seconds", ".03"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        h.until(lambda: process.poll() is not None)
        stdout, stderr = process.communicate()
        assert process.returncode == 0, stderr.decode()
        result = json.loads(stdout)
        assert result["telemetry"]["received"]
        assert result["telemetry"]["power"] == 250
        assert not h.trainer.commands
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_display_distinguishes_received_grade_from_accepted_trainer_command(h):
    assert h.bridge.status()["zwift_simulation_grade"] is None
    assert h.bridge.status()["trainer_grade"] is None
    client = h.connect("kickr6")
    # Real downhill wire sample: signed value -24, units 0.01 percent.
    h.request(client, Packet(WRITE, 1, body=Z_RX + bytes.fromhex("042202102f")))
    h.until(lambda: h.bridge.status()["trainer_grade"] is not None)
    status = h.bridge.status()
    assert status["zwift_simulation_grade"] == -.24
    assert status["trainer_grade"] == -.24  # Shifting inactive: direct SIM command.
    assert status["zwift_grade_age_s"] >= 0
    assert status["trainer_grade_age_s"] >= 0


def http_exchange(h, wire, remainder=b""):
    sock = socket.create_connection(("127.0.0.1", h.bridge.config.http_port), timeout=1)
    sock.setblocking(False)
    h.sockets.append(sock)
    sock.sendall(wire)
    if remainder:
        for _ in range(3):
            h.tick()
        assert h.bridge.difficulty_percent == 50
        sock.sendall(remainder)
    received = bytearray()

    def complete():
        try:
            received.extend(sock.recv(65536))
        except BlockingIOError:
            pass
        if b"\r\n\r\n" not in received:
            return False
        header, body = bytes(received).split(b"\r\n\r\n", 1)
        length = next(int(row.split(b":", 1)[1]) for row in header.split(b"\r\n") if row.lower().startswith(b"content-length:"))
        return len(body) == length

    h.until(complete)
    header, body = bytes(received).split(b"\r\n\r\n", 1)
    return int(header.split()[1]), json.loads(body)


def post_difficulty(h, value, fragment=False, origin=None):
    body = json.dumps({"percent": value}).encode()
    header = (b"POST /api/difficulty HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\n" +
              f"Content-Length: {len(body)}\r\n".encode() +
              (f"Origin: {origin}\r\n".encode() if origin else b"") + b"\r\n")
    return http_exchange(h, header + body[:3], body[3:]) if fragment else http_exchange(h, header + body)


def trainer_post(h, action, payload, origin="http://test"):
    body = json.dumps(payload).encode()
    wire = (f"POST /api/trainers/{action} HTTP/1.1\r\nHost: test\r\nOrigin: {origin}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
    return http_exchange(h, wire)


def ble_candidate():
    return dict(id="ble:hci0:AA:BB:CC:DD:EE:FF", transport="ble", name="Wahoo KICKR",
                address="AA:BB:CC:DD:EE:FF", adapter="hci0", available=True)


def test_connection_selector_shows_both_and_defaults_to_dircon(h):
    h.bridge.config.ble_address = "AA:BB:CC:DD:EE:FF"
    h.bridge.discovery.devices = [ble_candidate(),
        dict(id="tcp:192.0.2.10:36866", transport="tcp", name="Wahoo KICKR", address="192.0.2.10", port=36866, available=True),
        dict(id="tcp:192.0.2.20:36866", transport="tcp", name="Our bridge", serial="ftms56-kickr6", available=True)]
    s = h.bridge.trainer_selection()
    assert len(s["devices"]) == 2
    assert s["default_id"] == "tcp:192.0.2.10:36866"
    assert s["current_id"] == ble_candidate()["id"]
    assert s["devices"][0]["transport"] == "tcp"
    assert h.bridge.config.ble_address is not None  # Discovery never switches an active setting.


def test_selection_is_known_only_idle_and_same_origin(h, monkeypatch):
    h.bridge.discovery.devices = [ble_candidate()]
    monkeypatch.setattr(h.bridge, "_connect", lambda: None)
    assert trainer_post(h, "select", {"id":"made-up"})[0] == 400
    assert trainer_post(h, "select", {"id":ble_candidate()["id"]}, origin="http://elsewhere")[0] == 403
    h.connect()
    assert trainer_post(h, "select", {"id":ble_candidate()["id"]})[0] == 409
    assert trainer_post(h, "scan", {})[0] == 409
    assert h.bridge.config.ble_address is None


def test_dircon_selection_persists_discovered_backup_adapter(h, tmp_path, monkeypatch):
    from ftms56.cli import load_config

    path = tmp_path / "config.json"
    path.write_text(json.dumps(dict(trainer_host="127.0.0.1", trainer_port=h.trainer.port,
                                    ble_adapter="hci0")))
    h.bridge.config_path = path
    radio = "00:11:22:33:44:55"
    candidate = dict(ble_candidate(), adapter=radio,
                     id=f"ble:{radio}:AA:BB:CC:DD:EE:FF")
    h.bridge.discovery.devices = [candidate]
    monkeypatch.setattr(h.bridge, "_connect", lambda: None)
    h.bridge.select_trainer(h.bridge.current_trainer()["id"])

    # Restart must keep the same radio, even if its hci index later changes.
    restored = load_config(path)
    assert restored.backup_ble_address == candidate["address"]
    assert restored.ble_adapter == radio
    assert restored.preferred_upstream == "tcp"


def test_select_ble_persists_only_upstream_fields(h, tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(dict(trainer_host="127.0.0.1", physical_ratio=52/17, shift_baseline_ratio=52/17)))
    h.bridge.config_path = path
    h.bridge.discovery.devices = [ble_candidate()]
    monkeypatch.setattr(h.bridge, "_connect", lambda: None)
    code, _ = trainer_post(h, "select", {"id":ble_candidate()["id"]})
    assert code == 200
    saved = json.loads(path.read_text())
    assert "trainer_host" not in saved
    assert saved["ble_address"] == "AA:BB:CC:DD:EE:FF"
    assert saved["physical_ratio"] == saved["shift_baseline_ratio"] == 52/17
    assert h.bridge.config.ble_address == saved["ble_address"]
    assert saved["preferred_upstream"] == "ble"
    assert saved["backup_trainer_host"] == "127.0.0.1"
    assert saved["backup_trainer_port"] == h.trainer.port
    h.bridge.discovery.devices.append(dict(id="tcp:192.0.2.10:36866", transport="tcp", name="Wahoo KICKR", address="192.0.2.10", port=36866, available=True))
    assert h.bridge.trainer_selection()["default_id"] == ble_candidate()["id"]  # Explicit choice beats the initial DIRCON default.


def test_remember_current_connection_without_reconnecting(h, tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(dict(trainer_host="127.0.0.1", trainer_port=h.trainer.port)))
    h.bridge.config_path = path
    before = h.bridge.upstream
    current = h.bridge.current_trainer()["id"]
    assert trainer_post(h, "select", {"id":current})[0] == 200
    assert h.bridge.upstream is before and h.bridge.ready
    assert json.loads(path.read_text())["preferred_upstream"] == "tcp"
    assert not h.trainer.commands


def test_select_dircon_reconnects_and_removes_ble_from_saved_config(h, tmp_path):
    target = Trainer()
    old_tick = h.tick
    h.tick = lambda: (target.tick(), old_tick())
    try:
        path = tmp_path / "config.json"
        path.write_text(json.dumps(dict(ble_address="AA:BB:CC:DD:EE:FF", physical_ratio=52/17)))
        h.bridge.config_path = path
        d = dict(id=f"tcp:127.0.0.1:{target.port}", transport="tcp", name="Second trainer", address="127.0.0.1", port=target.port, available=True)
        h.bridge.discovery.devices = [d]
        assert trainer_post(h, "select", {"id":d["id"]})[0] == 200
        h.until(lambda: h.bridge.ready)
        saved = json.loads(path.read_text())
        assert "ble_address" not in saved
        assert saved["trainer_port"] == target.port
        assert h.bridge.config.trainer_port == target.port
        assert not target.commands
    finally:
        target.close()


def test_transport_change_restores_old_trainer_before_switching(monkeypatch):
    h = Harness("circumference")
    try:
        h.bridge._set_circumference(3)
        h.until(lambda: h.bridge.circumference_written == 3)
        h.bridge.discovery.devices = [ble_candidate()]
        monkeypatch.setattr(h.bridge, "_connect", lambda: None)
        assert trainer_post(h, "select", {"id":ble_candidate()["id"]})[0] == 200
        h.until(lambda: h.bridge.config.ble_address is not None)
        assert h.trainer.commands[-1] == wahoo_circumference(2)
        assert h.bridge.upstream is None
        assert h.bridge.pending_upstream is None
    finally:
        h.close()


def test_difficulty_api_waits_for_complete_body_and_rejects_cross_origin(h):
    code, response = post_difficulty(h, 20, fragment=True)
    assert code == 200 and response == {"percent": 20, "zwift_baseline_percent": 50}
    assert not h.trainer.commands  # Changing idle preferences does not acquire trainer control.
    assert post_difficulty(h, 100, origin="https://different-host.example")[0] == 403
    assert h.bridge.difficulty_percent == 20


@pytest.mark.parametrize("value", [-1, 101, True, "50", None, float("nan"), float("inf")])
def test_invalid_difficulty_does_not_change_load(h, value):
    assert post_difficulty(h, value)[0] == 400
    assert h.bridge.difficulty_percent == 50
    assert not h.trainer.commands


def test_live_difficulty_scales_slope_before_gearing_and_preserves_power(h):
    client = h.connect("kickr6")
    gear = b"\x04" + bytes_field(5, uint_field(2, 45000))
    grade = b"\x04" + bytes_field(4, uint_field(2, 600))  # Received +3% at a 50% baseline.
    h.request(client, Packet(WRITE, 1, body=Z_RX + gear))
    h.request(client, Packet(WRITE, 2, body=Z_RX + grade))
    h.until(lambda: h.bridge.counters["translated_commands"] > 0)
    assert post_difficulty(h, 20)[0] == 200
    expected = round(equivalent_grade(1.2, 4.5, 3.125, 3000 / 360).grade, 2)
    h.until(lambda: h.bridge.trainer_grade == expected)
    status = h.bridge.status()
    assert status["zwift_simulation_grade"] == 3
    assert status["effective_simulation_grade"] == pytest.approx(1.2)
    assert status["telemetry"]["power"] == 250
    assert post_difficulty(h, 0)[0] == 200
    flat = round(equivalent_grade(0, 4.5, 3.125, 3000 / 360).grade, 2)
    h.until(lambda: h.bridge.trainer_grade == flat)
    assert flat > 0  # Flat-road virtual gearing remains present at 0% difficulty.
    assert status["telemetry"]["power"] == 250


def test_difficulty_preserves_existing_downhill_reduction(h):
    h.bridge.zwift.grade = -2  # -8% road, halved downhill and then 50% Zwift difficulty.
    h.bridge.set_difficulty(20)
    assert h.bridge._effective_grade() == pytest.approx(-.8)


def test_difficulty_does_not_modify_pass_through_or_erg(h):
    client = h.connect("kickr5")
    post_difficulty(h, 0)
    h.request(client, Packet(WRITE, 1, body=CONTROL + simulation(3)))
    assert parse_simulation(h.trainer.commands[-1])[0] == 3
    client.close()
    h.until(lambda: not h.bridge.clients)
    h.bridge.next_connect = 0
    h.until(lambda: h.bridge.ready)
    assert h.bridge.difficulty_percent == 0  # Retained across trainer reconnects.
    client = h.connect("kickr6")
    h.request(client, Packet(WRITE, 2, body=Z_RX + b"\x04" + uint_field(3, 250)))
    h.until(lambda: h.trainer.commands[-1] == b"\x05\xfa\x00" and h.bridge.current is None)
    before = len(h.trainer.commands)
    post_difficulty(h, 100)
    for _ in range(10):
        h.tick()
    assert len(h.trainer.commands) == before
    assert h.bridge.zwift.mode == "ERG"


@pytest.mark.parametrize("baseline", [0, -1, 101, float("nan")])
def test_invalid_zwift_baseline_is_rejected(baseline):
    with pytest.raises(ValueError):
        Config("192.0.2.1", zwift_difficulty=baseline)


def post_circumference_scale(h, percent, origin="http://test"):
    body = json.dumps(dict(percent=percent)).encode()
    wire = (f"POST /api/circumference-scale HTTP/1.1\r\nHost: test\r\nOrigin: {origin}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
    return http_exchange(h, wire)


def test_live_circumference_scaler_preserves_grade_power_and_restores_baseline():
    h = Harness("circumference")
    try:
        client = h.connect("kickr6")
        gear = b"\x04" + bytes_field(5, uint_field(2, 25200))
        h.request(client, Packet(WRITE, 1, body=Z_RX + gear))
        h.request(client, Packet(WRITE, 2, body=CONTROL + simulation(3)))
        h.until(lambda: h.bridge.circumference_written == 3)
        h.until(lambda: h.bridge.trainer_grade == 3)
        h.trainer.commands.clear()
        for percent in (80, 120, 100):
            assert post_circumference_scale(h, percent) == (200, dict(percent=percent))
            h.until(lambda: h.bridge.circumference_written == 3 * percent / 100)
            assert h.bridge.status()["shifting"]["scale_percent"] == percent
        assert all(parse_simulation(c)[0] == 3 for c in h.trainer.commands if c[0] == 0x11)
        assert h.bridge.status()["telemetry"]["power"] == 250
        post_circumference_scale(h, 120)
        h.until(lambda: h.bridge.circumference_written == 3.6)
        client.close()
        h.until(lambda: h.bridge.active_profile is None and h.bridge.circumference_written == 2)
    finally:
        h.close()


def test_circumference_scaler_validation_and_idle_behavior():
    h = Harness("circumference")
    try:
        count = len(h.trainer.commands)
        assert post_circumference_scale(h, 80)[0] == 200
        assert len(h.trainer.commands) == count
        for value in (0, 49, 151, True, "100", None, float("nan"), float("inf")):
            assert post_circumference_scale(h, value)[0] == 400
        assert post_circumference_scale(h, 100, origin="http://other")[0] == 403
        assert h.bridge.circumference_scale_percent == 80
    finally:
        h.close()


def post_drivetrain(h, ring, cog, origin="http://test"):
    body=json.dumps(dict(chainring_teeth=ring,rear_cog_teeth=cog)).encode()
    header=(f"POST /api/drivetrain HTTP/1.1\r\nHost: test\r\nOrigin: {origin}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode())
    return http_exchange(h,header+body)


def test_live_tooth_counts_recalibrate_shifting_without_dropping_client():
    h=Harness("circumference")
    try:
        client=h.connect("kickr6")
        gear=b'\x04'+bytes_field(5,uint_field(2,25200))
        h.request(client,Packet(WRITE,1,body=Z_RX+gear))
        h.request(client,Packet(WRITE,2,body=CONTROL+simulation(3)))
        h.until(lambda:h.bridge.trainer_grade==3)
        h.trainer.commands.clear()
        h.bridge.set_circumference_scale(80)
        for ring,cog in ((52,17),(52,14)):
            code,result=post_drivetrain(h,ring,cog)
            assert code==200 and result['ratio']==ring/cog
            h.until(lambda:h.bridge.circumference_written==round(2*2.52/(ring/cog)*.8,4))
            assert h.bridge.config.physical_ratio==h.bridge.config.shift_baseline_ratio==ring/cog
            assert len(h.bridge.clients)==1
            assert h.bridge.telemetry.power==250
        assert all(parse_simulation(c)[0]==3 for c in h.trainer.commands if c[0]==0x11)
        client.close()
        h.until(lambda:h.bridge.active_profile is None and h.bridge.circumference_written==2)
    finally:h.close()


@pytest.mark.parametrize('ring,cog',[(0,17),(52,0),(101,17),(52,-1),(52,17.5),(True,17),(52,None),('52',17)])
def test_invalid_tooth_counts_leave_calibration_unchanged(h,ring,cog):
    ratio=h.bridge.config.physical_ratio
    assert post_drivetrain(h,ring,cog)[0]==400
    assert h.bridge.config.physical_ratio==ratio
    assert h.bridge.config.chainring_teeth is None


def test_tooth_counts_saved_and_reloaded_preserving_other_settings(h,tmp_path):
    from ftms56.cli import load_config
    path=tmp_path/'config.json'
    path.write_text(json.dumps(dict(trainer_host='127.0.0.1',trainer_port=h.trainer.port,
                                   shifting_name='keep-name',shift_baseline_circumference=2)))
    h.bridge.config_path=path
    assert post_drivetrain(h,52,17)[0]==200
    saved=json.loads(path.read_text())
    assert saved['shifting_name']=='keep-name'
    assert saved['physical_ratio']==saved['shift_baseline_ratio']==52/17
    loaded=load_config(path)
    assert (loaded.chainring_teeth,loaded.rear_cog_teeth)==(52,17)
    assert loaded.physical_ratio==loaded.shift_baseline_ratio==52/17
    assert post_drivetrain(h,52,14,origin='http://elsewhere')[0]==403
    assert json.loads(path.read_text())==saved


def test_tooth_counts_save_failure_does_not_apply_unsaved_calibration(h,tmp_path):
    h.bridge.config_path=tmp_path/'missing.json'
    assert post_drivetrain(h,52,17)[0]==400
    assert h.bridge.config.chainring_teeth is None
    assert h.bridge.config.physical_ratio==3.125


def test_play_proxy_status_is_disabled_until_explicit_start(h):
    s=h.bridge.status()['controllers']
    assert s['implemented'] and not s['enabled'] and not s['ready']
    assert not s['configured'] and not s['swap_active']
    body=json.dumps({'action':'start'}).encode()
    header=(f'POST /api/controllers/control HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
    code,result=http_exchange(h,header+body)
    assert code==400 and 'play_proxy_config' in result['error']
    assert h.bridge.ready  # Controller setup errors do not interrupt the trainer.


def test_play_repeat_api_validates_rates_before_forwarding(h,monkeypatch):
    commands=[]
    monkeypatch.setattr(h.bridge.play_proxy,'command',commands.append)
    def post(value):
        body=json.dumps(value).encode()
        header=(f'POST /api/controllers/control HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
        return http_exchange(h,header+body)[0]
    for rate in (0,5,6,7,8,9):
        assert post({'action':'repeat','rate':rate})==200
    assert commands==[{'action':'repeat','rate':rate} for rate in (0,5,6,7,8,9)]
    for rate in (-1,1,2,3,4,10,True,False,2.5,'5',None):
        assert post({'action':'repeat','rate':rate})==400
    assert post({'action':'repeat','rate':1,'extra':True})==400
    assert len(commands)==6


def test_play_repeat_delay_api_validates_before_forwarding(h,monkeypatch):
    commands=[]
    monkeypatch.setattr(h.bridge.play_proxy,'command',commands.append)
    def post(delay):
        body=json.dumps({'action':'repeat-delay','delay_ms':delay}).encode()
        header=(f'POST /api/controllers/control HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
        return http_exchange(h,header+body)[0]
    for delay in (50,75,100,125,250,375,425,500,750):assert post(delay)==200
    for delay in (0,49,126,True,False,75.0,'100',None):assert post(delay)==400
    assert commands==[{'action':'repeat-delay','delay_ms':d} for d in (50,75,100,125,250,375,425,500,750)]


def start_fake_play_worker(bridge):
    import os
    # Use the actual subprocess pipe and supervisor parser, with no BLE hardware.
    bridge.play_proxy.process=subprocess.Popen([sys.executable,'-u','-c',
        'import sys\nfor line in sys.stdin: print(line.strip(),flush=True)'],
        stdin=subprocess.PIPE,stdout=subprocess.PIPE)
    os.set_blocking(bridge.play_proxy.process.stdout.fileno(),False)
    return bridge.play_proxy.process


def test_local_play_prediction_reaches_trainer_before_zwift_and_reconciles():
    h=Harness('circumference')
    try:
        b=h.bridge;c=h.connect('kickr6');worker=start_fake_play_worker(b)
        def ratio(value,seq):
            message=b'\x04'+bytes_field(5,uint_field(2,round(value*10000)))
            assert h.request(c,Packet(WRITE,seq,body=Z_RX+message)).code==0
        def shift(number):
            event=dict(id=number,kind='press',side='right',direction=1,time=time.monotonic())
            worker.stdin.write(json.dumps({'shift_event':event}).encode()+b'\n');worker.stdin.flush()
        def circumference(r):return round(2*r/1.68,4)
        ratio(1.68,1);h.until(lambda:b.control_ready and b.circumference_written==2)
        shift(1);h.until(lambda:b.circumference_written==circumference(1.86))
        assert b.zwift.ratio==1.68 and b.prediction.counts['trainer_acked']==1
        assert b.selector.get_key(worker.stdout.fileno()).data=='play-events'
        shift(2);h.until(lambda:b.circumference_written==circumference(2.04))
        ratio(1.86,2)
        assert b.prediction.ratio==2.04 and len(b.prediction.pending)==1
        assert b.circumference_requested==circumference(2.04)
        ratio(2.04,3)
        assert not b.prediction.pending and b.prediction.counts['confirmed']==2
        assert b.prediction.counts['trainer_queued']==2  # Confirmation causes no duplicate write.
        shift(3);h.until(lambda:b.circumference_written==circumference(2.22))
        ratio(2.61,4)  # A different actual gear wins immediately.
        h.until(lambda:b.circumference_written==circumference(2.61))
        assert not b.prediction.pending and b.prediction.counts['corrections']==1
        b.prediction.cooldown_until=0
        shift(4);h.until(lambda:len(b.prediction.pending)==1)
        b.prediction.pending[0]['time']=time.monotonic()-1
        h.until(lambda:b.prediction.counts['timeouts']==1)
        h.until(lambda:b.circumference_written==circumference(2.61))
        assert b.ready
    finally:h.close()


def test_prediction_never_changes_erg_or_passthrough(h):
    worker=start_fake_play_worker(h.bridge)
    c=h.connect('kickr5')
    h.bridge.prediction.observe(1.68,time.monotonic()-1)
    h.bridge.zwift.gearing.update(1.68)
    event=dict(id=1,kind='press',side='right',direction=1,time=time.monotonic())
    worker.stdin.write(json.dumps({'shift_event':event}).encode()+b'\n');worker.stdin.flush()
    h.until(lambda:h.bridge.prediction.counts['forwarded']==1)
    assert not h.bridge.prediction.pending
    assert h.bridge.prediction.counts['predicted']==0


def test_prediction_toggle_validates_boolean_and_restores_authoritative_ratio(h):
    def post(enabled):
        body=json.dumps({'action':'prediction','enabled':enabled}).encode()
        header=(f'POST /api/controllers/control HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
        return http_exchange(h,header+body)[0]
    assert post(False)==200 and not h.bridge.prediction.enabled
    assert post(True)==200 and h.bridge.prediction.enabled
    assert post(1)==400


def test_erg_restores_baseline_and_ignores_local_shift_events():
    h=Harness('circumference')
    try:
        b=h.bridge;c=h.connect('kickr6');worker=start_fake_play_worker(b)
        message=b'\x04'+bytes_field(5,uint_field(2,24000))
        h.request(c,Packet(WRITE,1,body=Z_RX+message))
        h.until(lambda:b.control_ready and b.circumference_written==round(2*2.4/1.68,4))
        h.request(c,Packet(WRITE,2,body=CONTROL+b'\x05'+struct.pack('<h',200)))
        h.until(lambda:b.circumference_written==2)
        assert b.zwift.mode=='ERG'
        event=dict(id=1,kind='press',side='right',direction=1,time=time.monotonic())
        worker.stdin.write(json.dumps({'shift_event':event}).encode()+b'\n');worker.stdin.flush()
        h.until(lambda:b.prediction.counts['forwarded']==1)
        assert not b.prediction.pending and b.prediction.counts['predicted']==0
        assert b.circumference_requested==2
    finally:h.close()


def test_fast_release_api_requires_boolean(h,monkeypatch):
    commands=[]
    monkeypatch.setattr(h.bridge.play_proxy,'command',commands.append)
    def post(value):
        body=json.dumps({'action':'fast-release','enabled':value}).encode()
        header=(f'POST /api/controllers/control HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
        return http_exchange(h,header+body)[0]
    for value in (True,False):assert post(value)==200
    for value in (0,1,'true',None,[],{}):assert post(value)==400
    assert commands==[{'action':'fast-release','enabled':True},{'action':'fast-release','enabled':False}]


def test_max_auto_shifts_api_and_compact_shift_status(h,monkeypatch):
    commands=[]
    monkeypatch.setattr(h.bridge.play_proxy,'command',commands.append)
    def post(value):
        body=json.dumps({'action':'max-auto-shifts','count':value}).encode()
        header=(f'POST /api/controllers/control HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
        return http_exchange(h,header+body)[0]
    for cap in (2,3,4,5):assert post(cap)==200
    for cap in (0,1,6,True,False,'3',None):assert post(cap)==400
    assert len(commands)==4
    code,body=http_exchange(h,b'GET /api/shift-status HTTP/1.1\r\nHost: test\r\n\r\n')
    assert code==200 and body['statistics']['count']==0


@pytest.mark.parametrize('recording',[False,True])
def test_proxy_start_resumes_raw_trace_only_for_active_recording(h,monkeypatch,tmp_path,recording):
    commands=[];started=[]
    monkeypatch.setattr(h.bridge.play_proxy,'command',commands.append)
    monkeypatch.setattr(h.bridge.play_proxy,'start',lambda:started.append(True))
    if recording:h.bridge.shift_diagnostics.start(tmp_path,{})
    path=h.bridge.shift_diagnostics.path
    body=b'{"action":"start"}'
    header=(f'POST /api/controllers/control HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
    assert http_exchange(h,header+body)[0]==200
    assert started==[True]
    assert commands==([{'action':'trace','enabled':True}] if recording else [])
    assert h.bridge.shift_diagnostics.path==path


def test_matching_wire_ratio_does_not_repeat_trainer_write():
    h=Harness('circumference')
    try:
        b=h.bridge;c=h.connect('kickr6');worker=start_fake_play_worker(b)
        def ratio(value,seq):
            message=b'\x04'+bytes_field(5,uint_field(2,round(value*10000)))
            h.request(c,Packet(WRITE,seq,body=Z_RX+message))
        ratio(1.68,1);h.until(lambda:b.control_ready and b.circumference_written==2)
        event=dict(id=1,kind='press',side='right',direction=1,time=time.monotonic())
        worker.stdin.write(json.dumps({'shift_event':event}).encode()+b'\n');worker.stdin.flush()
        h.until(lambda:b.prediction.counts['trainer_acked']==1)
        before=b.circumference_requested
        ratio(1.8599,2)
        assert not b.prediction.pending
        assert b.circumference_requested==before  # Encoding difference is confirmation only.
        assert b.zwift.ratio==1.8599
        ratio(2.04,3)
        h.until(lambda:b.circumference_written==round(2*2.04/1.68,4))
    finally:h.close()


def test_paddle_threshold_api_validates_pairs_before_forwarding(h,monkeypatch):
    commands=[]
    monkeypatch.setattr(h.bridge.play_proxy,'command',commands.append)
    def post(press,release):
        body=json.dumps({'action':'thresholds','press':press,'release':release}).encode()
        header=(f'POST /api/controllers/control HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
        return http_exchange(h,header+body)[0]
    for press,release in ((3,1),(50,30),(1,0),(100,99)):assert post(press,release)==200
    for press,release in ((0,0),(101,0),(3,3),(3,4),(3,-1),(True,0),(3,False),(3.0,1),(3,'1'),(None,1)):
        assert post(press,release)==400
    assert len(commands)==4






def test_single_press_window_api_validates_and_removes_old_undo_api(h,monkeypatch):
    commands=[];monkeypatch.setattr(h.bridge.play_proxy,'command',commands.append)
    def post(action,value):
        body=json.dumps({'action':action,'window_ms':value}).encode()
        header=(f'POST /api/controllers/control HTTP/1.1\r\nHost: test\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
        return http_exchange(h,header+body)[0]
    for value in (0,500,600,700,750,800,900,1000):assert post('single-press-window',value)==200
    for value in (True,750.,'750',150,-1):assert post('single-press-window',value)==400
    assert post('repeat-undo',150)==400
    assert len(commands)==8


@pytest.mark.parametrize('commit',[False,True])
def test_provisional_trainer_steps_discard_or_commit_without_double_application(monkeypatch,commit):
    h=Harness('circumference')
    try:
        b=h.bridge;c=h.connect('kickr6');worker=start_fake_play_worker(b)
        haptics=[]
        monkeypatch.setattr(b.play_proxy,'command',haptics.append)
        def ratio(value,seq):
            message=b'\x04'+bytes_field(5,uint_field(2,round(value*10000)))
            assert h.request(c,Packet(WRITE,seq,body=Z_RX+message)).code==0
        def send(kind,n,token=None,**extra):
            e=dict(id=n,kind=kind,side='right',direction=1,time=time.monotonic(),token=token,**extra)
            worker.stdin.write(json.dumps({'shift_event':e}).encode()+b'\n');worker.stdin.flush()
        def circumference(r):return round(2*r/1.68,4)
        ratio(1.68,1);h.until(lambda:b.control_ready and b.circumference_written==2)
        send('preview',1,'right:1:1');send('press',2,'right:1:1')
        h.until(lambda:b.circumference_written==circumference(1.86));ratio(1.8599,2)
        send('preview',3,'right:1:2');h.until(lambda:b.circumference_written==circumference(2.04))
        send('preview',4,'right:1:3');h.until(lambda:b.circumference_written==circumference(2.22))
        assert b.zwift.ratio==1.8599 and b.local_shift_display['gear']=='11'
        assert b.prediction.counts['forwarded']==1
        if not commit:
            send('discard',5,tokens=['right:1:2','right:1:3'])
            h.until(lambda:b.circumference_written==circumference(1.86))
            assert b.zwift.ratio==1.8599 and b.prediction.counts['forwarded']==1
        else:
            send('press',5,'right:1:2');h.until(lambda:b.prediction.counts['forwarded']==2)
            assert b.circumference_requested==circumference(2.22)
            ratio(2.04,3);assert b.circumference_requested==circumference(2.22)
            send('press',6,'right:1:3');h.until(lambda:b.prediction.counts['forwarded']==3)
            ratio(2.22,4);assert b.circumference_requested==circumference(2.22)
            assert not b.prediction.pending and not b.provisional_shifts.steps
        assert b.ready
        assert [{k:v for k,v in cmd.items() if k!='time'} for cmd in haptics]==[
            {'action':'shift-haptic','side':'right','key':f'right:1:{n}'} for n in (1,2,3)]
    finally:h.close()
