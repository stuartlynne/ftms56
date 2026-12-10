"""One selector loop owns all TCP sockets and serialized trainer transactions."""

from collections import deque
from dataclasses import asdict, dataclass, field, replace
import errno
import importlib.resources
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import selectors
import socket
import struct
import tempfile
import time
from uuid import UUID
from urllib.parse import urlsplit, parse_qs

from . import __version__
from .avahi import Publisher, SERVICE
from .discovery import TrainerDiscovery
from .physics import Translation, equivalent_grade
from .protocol import (
    BIKE_DATA, CHARACTERISTICS, CONTROL, DISCOVER, FEATURES, FTMS, NOTIFY, POWER_RANGE,
    READ, SUBSCRIBE, UNEXPECTED, UNSUPPORTED, WRITE, WRITE_FAILED, Z_ASYNC,
    Z_CHARACTERISTICS, Z_RX, Z_TX, ZWIFT, Decoder, Packet, ProtocolError,
    characteristics, parse_simulation, service_uuids, simulation,
    CYCLING_POWER, POWER_DATA, WAHOO_CONTROL, wahoo_circumference,
)
from .telemetry import Telemetry
from .heart_rate import HeartConnection, heart_rate, bike_with_heart_rate
from .moxy import MoxyConnection, moxy_data, MOXY_DATA
from . import virtual_devices
from .sensor_events import SensorEvents
from .sensor_dircon import SensorProfile
from .protocol import HEART_RATE, HEART_DATA
from .power import MeterConnection, PowerMux, bike_with_power, cycling_with_power
from .zwift import State, riding_data
from .shift_prediction import ShiftPrediction
from .play_repeat import valid_delay, valid_max_shifts
from .shift_diagnostics import ShiftDiagnostics
from .play_protocol import valid_thresholds
from .play_commit import ProvisionalShifts, valid_single_window
from .play_haptics import shift_key

LOG = logging.getLogger(__name__)
MAX_OUTPUT = 1024 * 1024
MAX_QUEUE = 128


@dataclass
class Config:
    trainer_host: str
    trainer_port: int = 36866
    ble_address: str | None = None
    ble_adapter: str = "hci0"
    ble_connect_timeout: float = 35
    preferred_upstream: str | None = None
    power_meter_address: str | None = None
    power_meter_name: str | None = None
    power_meter_adapter: str | None = None
    power_primary: str = "trainer"
    power_spike_filter: bool = True
    hrm_address: str | None = None
    hrm_name: str | None = None
    hrm_adapter: str | None = None
    hrm_pair: bool = False
    moxy_address: str | None = None
    moxy_name: str | None = None
    moxy_adapter: str | None = None
    moxy_dircon_port: int = 36877
    moxy_dircon_name: str = "vMoxy"
    sensor_dircon: bool = True
    power_dircon_port: int = 36871
    hrm_dircon_port: int = 36872
    power_dircon_name: str = "vPowerMeter"
    hrm_dircon_name: str = "vHRM"
    backup_ble_address: str | None = None
    backup_trainer_host: str | None = None
    backup_trainer_port: int = 36866
    trainer_serial: str | None = None
    bind: str = "0.0.0.0"
    http_port: int = 36865
    kickr6_port: int = 36866
    kickr5_port: int = 36867
    name: str = "ftms56"
    shifting_name: str | None = None
    shifting_id: str | None = None
    hide_kickr5: bool = False
    mdns: bool = True
    physical_ratio: float = 50 / 16
    chainring_teeth: int | None = None
    rear_cog_teeth: int | None = None
    circumference: float = 2.105
    shift_mode: str = "grade"
    shift_baseline_circumference: float = 2.0
    shift_baseline_ratio: float = 1.68
    trainer_mass_kg: float = 85
    zwift_difficulty: float = 50
    trainer_difficulty: float = 50
    min_grade: float = -20
    max_grade: float = 20
    request_timeout: float = 5
    heartbeat_interval: float = 10
    trace: str | None = None
    play_proxy_config: str | None = None
    ride_gateway_config: str | None = None
    ride_gateway_status: str | None = None

    def __post_init__(self):
        # Do hostname lookup once in the CLI, never inside the service loop.
        ipaddress.IPv4Address(self.trainer_host)
        ipaddress.IPv4Address(self.bind)
        if self.trainer_serial is not None and (not isinstance(self.trainer_serial, str) or not self.trainer_serial.strip()):
            raise ValueError("trainer serial must be a nonempty string")
        if self.backup_ble_address and (self.ble_address or self.backup_trainer_host):
            raise ValueError("BLE backup requires a TCP primary")
        if self.backup_trainer_host:
            if not self.ble_address:
                raise ValueError("TCP backup requires a BLE primary")
            ipaddress.IPv4Address(self.backup_trainer_host)
        for address in (self.backup_ble_address,):
            if address and (len(address.split(":")) != 6 or any(len(v) != 2 for v in address.split(":")) or len(bytes.fromhex(address.replace(":", ""))) != 6):
                raise ValueError("backup BLE address must be a Bluetooth MAC address")
        if not 0 < self.backup_trainer_port <= 65535:
            raise ValueError("backup trainer port must be within 1..65535")
        if type(self.sensor_dircon) is not bool:
            raise ValueError("sensor_dircon must be boolean")
        if type(self.power_spike_filter) is not bool:
            raise ValueError("power_spike_filter must be boolean")
        for name in (self.power_dircon_name, self.hrm_dircon_name, self.moxy_dircon_name):
            if not isinstance(name, str) or not name.strip() or len(name.encode()) > 63 or any(ord(c) < 32 for c in name):
                raise ValueError("sensor DIRCON names must be nonempty, at most 63 UTF-8 bytes, without control characters")
        if type(self.hrm_pair) is not bool:
            raise ValueError("hrm_pair must be boolean")
        for label, address in (("HRM", self.hrm_address), ("Moxy", self.moxy_address)):
            if address is not None:
                if not isinstance(address, str):
                    raise ValueError(f"{label} must be a Bluetooth MAC address")
                parts = address.split(":")
                if len(parts) != 6 or any(len(p) != 2 for p in parts) or len(bytes.fromhex("".join(parts))) != 6:
                    raise ValueError(f"{label} must be a Bluetooth MAC address")
        if self.power_primary not in ("trainer", "meter"):
            raise ValueError("power primary must be trainer or meter")
        if self.power_primary == "meter" and not self.power_meter_address:
            raise ValueError("meter primary requires power_meter_address")
        if self.power_meter_address:
            parts = self.power_meter_address.split(":")
            if len(parts) != 6 or any(len(p) != 2 for p in parts) or len(bytes.fromhex("".join(parts))) != 6:
                raise ValueError("power meter must be a Bluetooth MAC address")
            if self.power_meter_address.upper() in {str(self.ble_address).upper(), str(self.backup_ble_address).upper()}:
                raise ValueError("Select trainer power instead of opening a second BLE connection to the trainer")
        if self.preferred_upstream not in (None, "tcp", "ble"):
            raise ValueError("preferred_upstream must be tcp or ble")
        if self.ble_address is not None:
            try:
                parts = self.ble_address.split(":")
                if len(parts) != 6 or any(len(part) != 2 for part in parts) or len(bytes.fromhex("".join(parts))) != 6:
                    raise ValueError
            except ValueError:
                raise ValueError("BLE trainer must be a Bluetooth MAC address") from None
        if not math.isfinite(self.ble_connect_timeout) or self.ble_connect_timeout <= 0:
            raise ValueError("BLE connection timeout must be positive and finite")
        if self.shift_mode not in ("grade", "circumference"):
            raise ValueError("shift mode must be grade or circumference")
        if self.chainring_teeth is not None or self.rear_cog_teeth is not None:
            if any(type(value) is not int or not 1 <= value <= 100
                   for value in (self.chainring_teeth, self.rear_cog_teeth)):
                raise ValueError("chainring and rear cog must both be whole tooth counts within 1..100")
            self.physical_ratio = self.shift_baseline_ratio = self.chainring_teeth / self.rear_cog_teeth
        if not math.isfinite(self.shift_baseline_ratio) or self.shift_baseline_ratio <= 0:
            raise ValueError("shift baseline ratio must be positive and finite")
        wahoo_circumference(self.shift_baseline_circumference)
        if any(not math.isfinite(x) or x <= 0 for x in (
                self.physical_ratio, self.circumference, self.trainer_mass_kg)):
            raise ValueError("physical ratio, circumference and trainer mass must be positive")
        if not -100 <= self.min_grade <= self.max_grade <= 100:
            raise ValueError("grade limits must be ordered within -100..100")
        if not math.isfinite(self.zwift_difficulty) or not 0 < self.zwift_difficulty <= 100:
            raise ValueError("Zwift difficulty baseline must be greater than 0 and at most 100 percent")
        if not math.isfinite(self.trainer_difficulty) or not 0 <= self.trainer_difficulty <= 100:
            raise ValueError("trainer difficulty must be within 0..100 percent")
        if any(not math.isfinite(x) or x <= 0 for x in (self.request_timeout, self.heartbeat_interval)):
            raise ValueError("timeouts must be positive")
        ports = [self.http_port, self.kickr6_port, self.kickr5_port, self.power_dircon_port, self.hrm_dircon_port, self.moxy_dircon_port]
        if len(set(ports)) != len(ports) or not all(0 < x <= 65535 for x in [*ports, self.trainer_port]):
            raise ValueError("listener ports must be distinct and within 1..65535")
        if self.backup_trainer_host in ("127.0.0.1", self.bind) and self.backup_trainer_port in ports:
            raise ValueError("backup address would connect back to this bridge")
        if not self.ble_address and self.trainer_host in ("127.0.0.1", self.bind) and self.trainer_port in ports:
            raise ValueError("upstream address would connect back to this bridge")


@dataclass(eq=False)
class Channel:
    sock: socket.socket
    kind: str
    profile: str | None = None
    decoder: Decoder = field(default_factory=Decoder)
    out: bytearray = field(default_factory=bytearray)
    incoming: bytearray = field(default_factory=bytearray)
    subscriptions: set = field(default_factory=set)
    connected: bool = True
    closing: bool = False
    last_read: float = field(default_factory=time.monotonic)
    opened: float = field(default_factory=time.monotonic)
    partial_since: float | None = None


@dataclass
class Request:
    packet: Packet
    client: Channel | None = None
    callback: object = None
    tag: str = ""
    seq: int = 0
    deadline: float = 0
    reply: Packet | None = None
    indication: bytes | None = None

    @property
    def cp(self):
        return self.packet.op == WRITE and self.packet.uuid == CONTROL

    @property
    def wahoo(self):
        return (self.client is None and self.packet.op == WRITE and
                self.packet.uuid == WAHOO_CONTROL and self.packet.value[:1] == b"\x48")


class Bridge:
    def __init__(self, config: Config, config_path=None):
        self.config = config
        self.config_path = Path(config_path).expanduser().resolve() if config_path else None
        self.coaching = None
        self.coaching_error = None
        self.discovery = TrainerDiscovery()
        self.power_discovery = TrainerDiscovery("power")
        self.hrm_discovery = TrainerDiscovery("hrm")
        self.hrm = None
        self.moxy_discovery = TrainerDiscovery("moxy")
        self.moxy = None
        self.sensor_events = SensorEvents()
        self.sensor_endpoints = {}
        self.sensor_clients = set()
        self.sensor_errors = {}
        self.sensor_retry_at = {}
        self.sensor_shutdown = False
        self.controller_discovery = TrainerDiscovery("controllers")
        from .play_process import PlayProcess
        self.play_proxy = PlayProcess(config.play_proxy_config)
        self.prediction = ShiftPrediction()
        self.shift_diagnostics = ShiftDiagnostics()
        self.provisional_shifts = ProvisionalShifts()
        self.local_shift_display = None
        self.play_proxy_fd = None
        self.play_proxy_process = None
        self.power_mux = PowerMux()
        self.power_meter = None
        self.power_meter_revision = 0
        self.last_power_source = None
        self.raw_bike = self.raw_cycling = None
        self.raw_bike_updated = self.raw_cycling_updated = None
        self.pending_upstream = None
        self.backup_discovery_checked = False
        self.selector = selectors.DefaultSelector()
        self.channels = set()
        self.clients = set()
        self.upstream = None
        self.ble_worker = None
        self.upstream_status = None
        self.ble_waiting = False
        self.active_profile = None
        self.queue = deque()
        self.current = None
        self.sequence = 0
        self.ready = False
        self.shifting_available = False
        self.services = []
        self.ftms_chars = {}
        self.wahoo_chars = {}
        self.circumference_requested = None
        self.circumference_written = None
        self.circumference_updated = None
        self.circumference_error = None
        self.circumference_scale_percent = 100.0
        self.ratio_matches_table = None
        self.last_checked_ratio = None
        self.feature_value = b""
        self.power_range = (0, 2000, 1)
        self.internal_subscriptions = set()
        self.control_ready = False
        self.control_requested = False
        self.zwift = State(identity=config.name, display_name=config.shifting_name, serial_id=config.shifting_id)
        self.telemetry = Telemetry()
        self.wind, self.crr, self.cw = 0, .004, .51
        self.difficulty_percent = config.trainer_difficulty
        self.translation = None
        self.trainer_grade = None
        self.trainer_grade_updated = None
        self.next_connect = 0
        self.backoff = 1
        self.connect_deadline = 0
        self.next_heartbeat = 0
        self.last_translation = 0
        self.last_riding_data = 0
        self.stale_telemetry = False
        self.started = time.monotonic()
        self.stopping = False
        self.events = deque(maxlen=30)
        self.counters = dict(trainer_rx_bytes=0, trainer_tx_bytes=0, client_rx_bytes=0,
                             client_tx_bytes=0, trainer_rx_packets=0, client_rx_packets=0,
                             reconnects=0, rejected_clients=0, translated_commands=0)
        self.publishers = []
        self.trace = open(config.trace, "a", buffering=1) if config.trace else None
        self.html = importlib.resources.files("ftms56").joinpath("status.html").read_bytes()

    def event(self, message: str, level: int = logging.INFO):
        self.events.append(dict(time=time.strftime("%Y-%m-%d %H:%M:%S%z"), message=message,
                                level=logging.getLevelName(level)))
        LOG.log(level, message)

    def _trace(self, direction: str, packet: Packet, profile=None):
        if self.trace:
            self.trace.write(json.dumps(dict(time=time.time(), direction=direction, profile=profile,
                                            difficulty_percent=self.difficulty_percent,
                                            zwift_baseline_percent=self.config.zwift_difficulty,
                                            shift_method=self.config.shift_mode,
                                            circumference_scale_percent=self.circumference_scale_percent,
                                            shift_baseline_circumference_m=self.config.shift_baseline_circumference,
                                            shift_baseline_ratio=self.config.shift_baseline_ratio,
                                            physical_ratio=self.config.physical_ratio,
                                            power_primary=self.config.power_primary,
                                            power_meter_address=self.config.power_meter_address,
                                            power_meter_name=self.config.power_meter_name,
                                            power_source=self.power_mux.active,
                                            upstream_transport="ble" if self.config.ble_address else "tcp",
                                            upstream_status=self.upstream_status,
                                            packet_hex=packet.encode().hex())) + "\n")

    def _register(self, sock, kind, profile=None, connected=True):
        sock.setblocking(False)
        ch = Channel(sock, kind, profile, connected=connected)
        self.channels.add(ch)
        self.selector.register(sock, selectors.EVENT_READ | (0 if connected else selectors.EVENT_WRITE), ch)
        return ch

    def _interest(self, ch):
        if ch not in self.channels:
            return
        events = selectors.EVENT_READ
        if ch.out or not ch.connected:
            events |= selectors.EVENT_WRITE
        self.selector.modify(ch.sock, events, ch)

    def _send(self, ch, data):
        if ch not in self.channels:
            return
        if isinstance(data, Packet):
            self._trace("trainer-out" if ch is self.upstream else "client-out", data, ch.profile)
            data = data.encode()
        if len(ch.out) + len(data) > MAX_OUTPUT:
            raise ProtocolError("slow peer exceeded 1 MiB output limit")
        ch.out.extend(data)
        self._interest(ch)

    @staticmethod
    def _tcp_options(sock):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for name, value in [("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 3), ("TCP_KEEPCNT", 3),
                            ("TCP_USER_TIMEOUT", 15000)]:
            option = getattr(socket, name, None)
            if option is not None:
                sock.setsockopt(socket.IPPROTO_TCP, option, value)

    def start(self):
        try:
            for kind, profile, port in [("http-listener", None, self.config.http_port),
                                         ("trainer-listener", "kickr5", self.config.kickr5_port),
                                         ("trainer-listener", "kickr6", self.config.kickr6_port)]:
                dual_stack = self.config.bind == "0.0.0.0" and socket.has_dualstack_ipv6()
                sock = socket.socket(socket.AF_INET6 if dual_stack else socket.AF_INET)
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    if dual_stack:
                        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                    sock.bind(("::" if dual_stack else self.config.bind, port))
                    sock.listen(16)
                    self._register(sock, kind, profile)
                except Exception:
                    sock.close()
                    raise
            self.event(f"HTTP on {self.config.bind}:{self.config.http_port}; connecting to trainer")
            try:
                self._coaching()
            except (ValueError, OSError, RuntimeError) as exc:
                self.coaching_error = "Could not load coach connection settings"
                self.event(self.coaching_error, logging.WARNING)
            self._connect()
            if self.config_path and not self.redundant_endpoints():
                self.discovery.start(self.config.ble_adapter)
        except Exception:
            self.close()
            raise

    def redundant_endpoints(self, config=None):
        c = config or self.config
        if not (c.backup_ble_address or c.backup_trainer_host):
            return None
        return dict(tcp=dict(host=c.backup_trainer_host or c.trainer_host,
                             port=c.backup_trainer_port if c.ble_address else c.trainer_port),
                    ble=dict(address=c.ble_address or c.backup_ble_address,
                             adapter=c.ble_adapter, connect_timeout=c.ble_connect_timeout))

    def _connect(self):
        endpoints = self.redundant_endpoints()
        if endpoints:
            from .redundancy import RedundantWorker
            if getattr(RedundantWorker, 'is_retiring', lambda *_: False)(endpoints['ble']['address'], endpoints['ble']['adapter']):
                return
            self.ble_waiting = True
            self.ble_worker = RedundantWorker("ble" if self.config.ble_address else "tcp", endpoints, self.config.trainer_serial)
            self.upstream = self._register(self.ble_worker.sock, "upstream")
            self.connect_deadline = time.monotonic() + self.config.ble_connect_timeout + 20
            self.event("Connecting DIRCON and BLE; verifying trainer identity")
            return
        if self.config.ble_address:
            from .ble import BleWorker
            if getattr(BleWorker, "is_retiring", lambda *_: False)(self.config.ble_address, self.config.ble_adapter):
                return
            self.ble_waiting = True
            self.ble_worker = BleWorker(self.config.ble_address, self.config.ble_adapter, self.config.ble_connect_timeout)
            self.upstream = self._register(self.ble_worker.sock, "upstream")
            self.connect_deadline = time.monotonic() + self.config.ble_connect_timeout + 2
            self.event(f"Connecting to BLE trainer {self.config.ble_address} on {self.config.ble_adapter}")
            return
        sock = socket.socket()
        try:
            self._tcp_options(sock)
            sock.setblocking(False)
            result = sock.connect_ex((self.config.trainer_host, self.config.trainer_port))
            if result not in (0, errno.EINPROGRESS, errno.EWOULDBLOCK):
                raise OSError(result, "trainer connect")
            self.upstream = self._register(sock, "upstream", connected=False)
            self.connect_deadline = time.monotonic() + self.config.request_timeout
        except OSError as exc:
            sock.close()
            self._lost(f"trainer connection failed: {exc}")

    def _drop(self, ch):
        if ch not in self.channels:
            return
        self.selector.unregister(ch.sock)
        self.channels.remove(ch)
        ch.sock.close()
        self.sensor_clients.discard(ch)
        if ch in self.clients:
            self.clients.remove(ch)
            self.queue = deque(r for r in self.queue if r.client is not ch)
            if not self.clients:
                self.prediction.reset(time.monotonic())
                self.shift_diagnostics.reset_session();self.local_shift_display=None
                self.provisional_shifts.reset()
                self.active_profile = None
                if self.config.shift_mode == "circumference" and self.circumference_written is not None:
                    self.queue.clear()
                    self._set_circumference(self.config.shift_baseline_circumference,
                        after=lambda: self._lost("last Zwift connection closed; baseline restored", session_reset=True))
                else:
                    self._lost("last Zwift connection closed; resetting trainer session", session_reset=True)
            else:
                for uuid in ch.subscriptions - self.internal_subscriptions:
                    if not any(uuid in c.subscriptions for c in self.clients):
                        self._enqueue(Packet(SUBSCRIBE, body=uuid + b"\x00"))

    def _lost(self, reason, session_reset=False):
        if self.stopping:
            return
        self.event(reason, logging.INFO if session_reset else logging.WARNING)
        # Detach clients before closing so _drop cannot recursively reset.
        clients, self.clients = self.clients, set()
        for ch in clients:
            self._drop(ch)
        if self.upstream:
            self._drop(self.upstream)
        if self.ble_worker:
            getattr(self.ble_worker, "close_async", self.ble_worker.close)()
            self.ble_worker = None
        self.ble_waiting = False
        self.upstream_status = None
        self.upstream = None
        self.ready = self.shifting_available = self.control_ready = self.control_requested = False
        self.active_profile = None
        self.queue.clear()
        self.current = None
        self.internal_subscriptions.clear()
        self.services = []
        self.ftms_chars = {}
        self.wahoo_chars = {}
        # A lost TCP link does not establish that the trainer reset its setting.
        if (self.circumference_written is not None and
                self.circumference_written != self.config.shift_baseline_circumference):
            self.event("Circumference restoration unconfirmed after connection loss; baseline will be written on reconnect", logging.WARNING)
        self.circumference_written = None
        self.circumference_requested = None
        self.circumference_updated = None
        self.last_checked_ratio = None
        self.ratio_matches_table = None
        self.feature_value = b""
        self.power_range = (0, 2000, 1)
        self.telemetry = Telemetry()
        self.power_mux.trainer = type(self.power_mux.trainer)()
        self.raw_bike = self.raw_cycling = None
        self.raw_bike_updated = self.raw_cycling_updated = None
        self.prediction.reset(time.monotonic())
        self.shift_diagnostics.reset_session();self.local_shift_display=None
        self.provisional_shifts.reset()
        self.zwift = State(identity=self.config.name, display_name=self.config.shifting_name, serial_id=self.config.shifting_id)
        self.translation = None
        self.trainer_grade = None
        self.trainer_grade_updated = None
        self.stale_telemetry = False
        self.wind, self.crr, self.cw = 0, .004, .51
        self._unpublish()
        now = time.monotonic()
        # A live KICKR accepted an immediate reconnect but then ignored its
        # discovery request. Allow its previous connection to drain/release.
        self.next_connect = now + (1 if session_reset else self.backoff)
        self.backoff = min(self.backoff * 2, 30)
        if self.pending_upstream is not None:
            self.config, self.pending_upstream = self.pending_upstream, None
            self.backoff = 1
            self.next_connect = now

    def _enqueue(self, packet, client=None, callback=None, tag=""):
        request = Request(packet, client, callback, tag)
        if tag in ("translation", "circumference"):
            self.queue = deque(r for r in self.queue if r.tag != tag)
        if len(self.queue) >= MAX_QUEUE:
            raise ProtocolError("trainer request queue full")
        self.queue.append(request)

    def _pump(self, now):
        if self.current is not None or not self.queue or not self.upstream or not self.upstream.connected or self.ble_waiting:
            return
        self.current = self.queue.popleft()
        self.sequence = (self.sequence + 1) & 255
        self.current.seq = self.sequence
        self.current.deadline = now + (max(15, self.config.request_timeout) if self.redundant_endpoints() else self.config.request_timeout)
        p = self.current.packet
        self._send(self.upstream, Packet(p.op, self.sequence, p.code, p.body))

    def _finish(self):
        request, self.current = self.current, None
        reply = request.reply
        if (not reply.code and request.cp and request.indication is not None and
                request.indication[2] == 1 and request.packet.value[0] == 0x11):
            self.trainer_grade = parse_simulation(request.packet.value)[0]
            self.trainer_grade_updated = time.monotonic()
        if request.client in self.clients:
            self._send(request.client, Packet(reply.op, request.packet.seq, reply.code, reply.body))
        if request.callback:
            request.callback(reply, request.indication)

    def _bootstrap(self):
        def got_services(packet, _):
            if packet.code:
                raise ProtocolError("trainer service discovery failed")
            self.services = service_uuids(packet.body)
            if ZWIFT in self.services:
                raise ProtocolError("upstream already exposes Zwift shifting; select the KICKR5, not another bridge")
            if self.config.shift_mode == "circumference":
                if CYCLING_POWER not in self.services:
                    raise ProtocolError("circumference mode requires Cycling Power service")
                self._enqueue(Packet(CHARACTERISTICS, body=CYCLING_POWER), callback=got_wahoo_chars)
            if FTMS in self.services:
                self._enqueue(Packet(CHARACTERISTICS, body=FTMS), callback=got_chars)
            else:
                self._ready()

        def got_wahoo_chars(packet, _):
            if packet.code:
                raise ProtocolError("trainer Wahoo characteristic discovery failed")
            self.wahoo_chars = characteristics(packet.body)
            if self.wahoo_chars.get(WAHOO_CONTROL, 0) & 6 != 6:
                raise ProtocolError("trainer does not expose Wahoo circumference write/result control")
            if self.wahoo_chars[WAHOO_CONTROL] & 4:
                self.internal_subscriptions.add(WAHOO_CONTROL)
                def subscribed(reply, _):
                    if reply.code:
                        raise ProtocolError("trainer rejected Wahoo result subscription")
                self._enqueue(Packet(SUBSCRIBE, body=WAHOO_CONTROL + b"\x01"), callback=subscribed)
            # Write a known baseline before advertising a ready test session.
            self._set_circumference(self.config.shift_baseline_circumference)

        def got_chars(packet, _):
            if packet.code:
                raise ProtocolError("trainer FTMS discovery failed")
            self.ftms_chars = characteristics(packet.body)
            if FEATURES in self.ftms_chars:
                self._enqueue(Packet(READ, body=FEATURES), callback=got_features)
            else:
                self._ready()

        def got_features(packet, _):
            if packet.code or packet.uuid != FEATURES or len(packet.value) != 8:
                raise ProtocolError("invalid FTMS feature response")
            self.feature_value = packet.value
            target = int.from_bytes(packet.value[4:], "little")
            self.shifting_available = bool(target & (1 << 13) and
                                            self.ftms_chars.get(CONTROL, 0) & 2 and
                                            self.ftms_chars.get(CONTROL, 0) & 4 and
                                            self.ftms_chars.get(BIKE_DATA, 0) & 4)
            if POWER_RANGE in self.ftms_chars:
                self._enqueue(Packet(READ, body=POWER_RANGE), callback=got_power_range)
            else:
                self._ready()

        def got_power_range(packet, _):
            if not packet.code and len(packet.value) == 6:
                self.power_range = struct.unpack("<hhH", packet.value)
            self._ready()

        self._enqueue(Packet(DISCOVER), callback=got_services)

    def _ready(self):
        if self.config.shift_mode == "circumference" and self.circumference_written is None:
            raise ProtocolError("circumference baseline was not acknowledged during discovery")
        self.ready = True
        self.backoff = 1
        self.next_heartbeat = time.monotonic() + self.config.heartbeat_interval
        self.event("Trainer ready; virtual shifting " + ("available (experimental)" if self.shifting_available else "unavailable"))
        self._publish()

    def _publish(self):
        if not self.config.mdns:
            return
        self._unpublish()
        try:
            for profile, port in [("kickr5", self.config.kickr5_port), ("kickr6", self.config.kickr6_port)]:
                if profile == "kickr5" and self.config.hide_kickr5 and virtual_devices.read()["trainer"] is None:
                    continue
                if profile == "kickr6" and not self.shifting_available:
                    continue
                services = [u for u in self.services if u in (FTMS, bytes.fromhex("0000181800001000800000805f9b34fb"))]
                if self.config.hrm_address and HEART_RATE not in services:
                    services.append(HEART_RATE)
                if profile == "kickr6":
                    services.append(ZWIFT)
                uuids = ",".join("0x" + UUID(bytes=u).hex[4:8] if u[4:] == FTMS[4:] else str(UUID(bytes=u)) for u in services)
                # Stable locally administered virtual MACs, distinct from trainer and each other.
                import hashlib
                identity_override = self.config.shifting_id if profile == "kickr6" else None
                suffix = hashlib.sha256((identity_override or self.config.name + profile).encode()).digest()[:5]
                mac = "-".join(f"{x:02X}" for x in b"\x02" + suffix)
                display_name = (self.config.shifting_name if profile == "kickr6" else None) or f"{self.config.name} v{profile.upper()}"
                self.publishers.append(Publisher(display_name, SERVICE, port,
                                                  [f"serial-number={identity_override or self.config.name + '-' + profile}",
                                                   f"mac-address={mac}", f"ble-service-uuids={uuids}"]))
                self.publishers[-1].device_key = profile
            self.publishers.append(Publisher(f"{self.config.name} status", "_http._tcp", self.config.http_port, ["path=/"]))
        except RuntimeError as exc:
            self.event(str(exc), logging.ERROR)

    def _unpublish(self):
        for publisher in self.publishers:
            publisher.close()
        self.publishers.clear()

    def _accept(self, listener):
        sock, address = listener.sock.accept()
        if listener.kind == "http-listener":
            if sum(ch.kind == "http" for ch in self.channels) >= 16:
                sock.close()
            else:
                self._register(sock, "http")
            return
        if listener.kind == "sensor-listener":
            endpoint = self.sensor_endpoints.get(listener.profile)
            if endpoint is None or sum(c.profile == listener.profile for c in self.sensor_clients) >= 8:
                sock.close()
                return
            self._tcp_options(sock)
            self.sensor_clients.add(self._register(sock, "sensor-client", listener.profile))
            self.event(f"{endpoint['profile'].name} client connected from {address[0]}")
            return
        if self.pending_upstream is not None or not self.ready or (listener.profile == "kickr6" and not self.shifting_available) or (
                self.active_profile is not None and self.active_profile != listener.profile) or len(self.clients) >= 4:
            self.counters["rejected_clients"] += 1
            sock.close()
            return
        self._tcp_options(sock)
        client = self._register(sock, "client", listener.profile)
        self.clients.add(client)
        self.active_profile = listener.profile
        if listener.profile == "kickr6":
            self._ensure_subscriptions((BIKE_DATA,))
        self.event(f"{listener.profile} client connected from {address[0]}")

    def _ensure_subscriptions(self, uuids):
        def subscribed(reply, _):
            if reply.code:
                raise ProtocolError("trainer rejected internal telemetry/control subscription")

        for uuid in uuids:
            if uuid not in self.ftms_chars:
                raise ProtocolError("required FTMS characteristic missing")
            if uuid not in self.internal_subscriptions:
                self.internal_subscriptions.add(uuid)
                self._enqueue(Packet(SUBSCRIBE, body=uuid + b"\x01"), callback=subscribed)

    def _ensure_control(self):
        self._ensure_subscriptions((CONTROL, BIKE_DATA))
        if self.control_ready or self.control_requested:
            return
        self.control_requested = True

        def controlled(reply, indication):
            if reply.code or indication is None or indication[2] != 1:
                raise ProtocolError("trainer denied FTMS control")
            self.control_ready = True

        self._enqueue(Packet(WRITE, body=CONTROL + b"\x00"), callback=controlled, tag="request-control")

    def _translate(self, now):
        if self.active_profile != "kickr6" or self.zwift.mode != "SIM":
            return
        if now - self.last_translation < .25:
            return
        if self.config.shift_mode == "circumference":
            self._ensure_control()
            if self.zwift.ratio is not None:
                self._apply_ratio()
            grade = max(self.config.min_grade, min(self.config.max_grade, self._effective_grade()))
            self.translation = None
            self._enqueue(Packet(WRITE, body=CONTROL + simulation(grade, self.wind, self.crr, self.cw)),
                          callback=self._translated, tag="translation")
            self.last_translation = now
            return
        speed = self.telemetry.speed(self.config.physical_ratio, self.config.circumference, now)
        if speed is None and self.zwift.ratio is not None:
            if self.translation is not None and not self.stale_telemetry and self.control_ready:
                self.event("Speed/cadence telemetry stale; requesting neutral simulation until it returns", logging.WARNING)
                self._enqueue(Packet(WRITE, body=CONTROL + simulation(0, self.wind, self.crr, self.cw)),
                              callback=self._translated, tag="translation")
                self.stale_telemetry = True
                self.translation = None
            return
        if self.stale_telemetry:
            self.event("Speed/cadence telemetry recovered")
            self.stale_telemetry = False
        self._ensure_control()
        self.translation = self._calculate_translation(speed or 0)
        self._enqueue(Packet(WRITE, body=CONTROL + simulation(self.translation.grade, self.wind, self.crr, self.cw)),
                      callback=self._translated, tag="translation")
        self.last_translation = now

    def _effective_grade(self):
        return self.zwift.grade * self.difficulty_percent / self.config.zwift_difficulty

    def _calculate_translation(self, speed):
        grade = self._effective_grade()
        if self.config.shift_mode == "circumference":
            output = max(self.config.min_grade, min(self.config.max_grade, grade))
            return Translation(output, grade, output != grade, 1)
        if self.zwift.ratio is None:
            output = max(self.config.min_grade, min(self.config.max_grade, grade))
            return Translation(output, grade, output != grade, 1)
        return equivalent_grade(
            grade, self.zwift.ratio, self.config.physical_ratio, speed,
            self.zwift.rider_kg + self.zwift.bike_kg, self.config.trainer_mass_kg,
            self.wind, self.crr, self.cw, self.config.min_grade, self.config.max_grade)

    def set_difficulty(self, percent):
        if (isinstance(percent, bool) or not isinstance(percent, (int, float)) or
                not math.isfinite(percent) or not 0 <= percent <= 100):
            raise ValueError("percent must be a finite number within 0..100")
        if percent != self.difficulty_percent:
            self.difficulty_percent = float(percent)
            self.last_translation = 0
            self.queue = deque(r for r in self.queue if r.tag != "translation")
            self.event(f"GUI trainer difficulty set to {percent:g}% (Zwift baseline {self.config.zwift_difficulty:g}%)")

    def _set_circumference(self, metres, after=None):
        value = wahoo_circumference(metres)
        metres = struct.unpack("<H", value[1:])[0] / 10000
        self.circumference_requested = metres
        self.shift_diagnostics.note('trainer-write-queued',time=time.monotonic(),circumference_mm=metres*1000)
        predicted = dict(self.prediction.pending[-1]) if self.prediction.pending else None
        if predicted:
            self.prediction.counts['trainer_queued'] += 1
            self.prediction.note('trainer-queued',id=predicted['id'],circumference_mm=metres*1000)

        def written(reply, _):
            if reply.code:
                self.circumference_error = "Trainer rejected circumference write"
                raise ProtocolError(self.circumference_error)
            if predicted:
                self.prediction.counts['trainer_acked'] += 1
                self.prediction.last_trainer_ack_ms=round((time.monotonic()-predicted['time'])*1000,1)
                self.prediction.note('trainer-ack',id=predicted['id'],circumference_mm=metres*1000,
                                     latency_ms=self.prediction.last_trainer_ack_ms)
            self.shift_diagnostics.note('trainer-write-ack',time=time.monotonic(),circumference_mm=metres*1000)
            self.circumference_written = metres
            self.circumference_updated = time.monotonic()
            self.circumference_error = None
            self.event(f"Wahoo circumference write acknowledged: {metres * 1000:.1f} mm")
            if after:
                after()

        self._enqueue(Packet(WRITE, body=WAHOO_CONTROL + value), callback=written, tag="circumference")

    def _apply_ratio(self, haptic_event=None):
        ratio = self.zwift.ratio
        if ratio != self.last_checked_ratio:
            self.last_checked_ratio = ratio
            estimate = self.zwift.gearing.status(ratio)
            self.ratio_matches_table = estimate["ratio_matches"]
            self.event(f"Virtual ratio {ratio:g}; community table " +
                       (f"{estimate['preset']} gear {estimate['gear_label']} ({estimate['confidence']})"
                        if self.ratio_matches_table else "MISMATCH"),
                       logging.INFO if self.ratio_matches_table else logging.WARNING)
        if self.prediction.pending or self.prediction.confirmed_target is not None:
            ratio = self.prediction.ratio
        if self.prediction.enabled and time.monotonic()>=self.prediction.cooldown_until:
            provisional=self.provisional_shifts.ratio(ratio,self.zwift.gearing)
            if provisional is not None:ratio=provisional
        previous=self.local_shift_display['ratio'] if self.local_shift_display else None
        if previous is None or abs(previous-ratio)>.0002:
            direction=0 if previous is None else (1 if ratio>previous else -1)
            self.local_shift_display=self.shift_diagnostics.display(ratio,self.zwift.gearing,direction,time.monotonic())
            self.shift_diagnostics.note('trainer-gear-requested',display=self.local_shift_display,
                                        provisional=len(self.provisional_shifts.steps))
        metres = (self.config.shift_baseline_circumference * ratio / self.config.shift_baseline_ratio
                  * self.circumference_scale_percent / 100)
        try:
            value = wahoo_circumference(metres)
        except ProtocolError as exc:
            if self.provisional_shifts.steps:
                self.provisional_shifts.reset();self._apply_ratio();return
            if self.prediction.pending:
                self.prediction.cancel('Predicted circumference outside trainer range',time.monotonic(),cooldown=1)
                self._apply_ratio()
                return
            message = f"Ratio {ratio:g}: {exc}; retaining last circumference"
            if message != self.circumference_error:
                self.event(message, logging.WARNING)
            self.circumference_error = message
            return
        metres = struct.unpack("<H", value[1:])[0] / 10000
        if metres != self.circumference_requested:
            self._set_circumference(metres)
            if haptic_event is not None and self.prediction.enabled:
                try:
                    self.play_proxy.command(dict(action='shift-haptic',side=haptic_event['side'],
                                                 key=shift_key(haptic_event),time=time.monotonic()))
                except ValueError as exc:
                    # Feedback failure must never interrupt trainer control.
                    self.shift_diagnostics.note('haptic-dispatch-error',error=str(exc))

    def set_circumference_scale(self, percent):
        if (isinstance(percent, bool) or not isinstance(percent, (int, float)) or
                not math.isfinite(percent) or not 50 <= percent <= 150):
            raise ValueError("percent must be a finite number within 50..150")
        if self.config.shift_mode != "circumference":
            raise RuntimeError("Circumference scaling requires circumference shifting mode")
        if percent != self.circumference_scale_percent:
            self.circumference_scale_percent = float(percent)
            self.last_translation = 0
            self.event(f"GUI circumference scale set to {percent:g}%")

    def drivetrain(self):
        return dict(chainring_teeth=self.config.chainring_teeth, rear_cog_teeth=self.config.rear_cog_teeth,
                    ratio=self.config.physical_ratio, persistent=self.config_path is not None)

    def set_drivetrain(self, chainring_teeth, rear_cog_teeth):
        # Config validates both counts and derives both calibration ratios.
        if chainring_teeth is None or rear_cog_teeth is None:
            raise ValueError("Enter both chainring and rear cog tooth counts")
        if self.pending_upstream is not None:
            raise RuntimeError("Wait for the trainer connection change to finish")
        updated = replace(self.config, chainring_teeth=chainring_teeth, rear_cog_teeth=rear_cog_teeth)
        if self.config_path:
            values = json.loads(self.config_path.read_text())
            values.update(chainring_teeth=chainring_teeth, rear_cog_teeth=rear_cog_teeth,
                          physical_ratio=updated.physical_ratio, shift_baseline_ratio=updated.shift_baseline_ratio)
            self._save_config(values)
        self.config = updated
        self.queue = deque(r for r in self.queue if r.tag not in ("translation", "circumference"))
        self.last_translation = 0
        self.event(f"Physical drivetrain set to {chainring_teeth}/{rear_cog_teeth} ({updated.physical_ratio:.4f})")

    def _restore_baseline(self):
        self.prediction.cancel("Baseline restored", time.monotonic())
        if self.config.shift_mode == "circumference" and self.circumference_requested is not None:
            self.queue = deque(r for r in self.queue if r.tag != "circumference")
            self._set_circumference(self.config.shift_baseline_circumference)

    def _translated(self, reply, indication):
        if reply.code or indication is None or indication[2] != 1:
            raise ProtocolError("trainer rejected translated simulation command")
        self.counters["translated_commands"] += 1

    def _client_packet(self, client, packet):
        self.counters["client_rx_packets"] += 1
        self._trace("client-in", packet, client.profile)
        if packet.code or packet.op not in range(1, 6):
            self._send(client, packet.reply(b"", code=UNSUPPORTED))
            return
        if packet.op == DISCOVER:
            if packet.body:
                raise ProtocolError("discovery request must have no body")
        else:
            uuid = packet.uuid
            if packet.op in (CHARACTERISTICS, READ) and len(packet.body) != 16:
                raise ProtocolError("invalid discovery/read request length")
            if packet.op == SUBSCRIBE and (len(packet.value) != 1 or packet.value[0] not in (0, 1)):
                raise ProtocolError("invalid subscription request")
            if packet.op == WRITE and not packet.value:
                raise ProtocolError("empty characteristic write")
            if self.config.hrm_address and uuid in (HEART_RATE, HEART_DATA):
                if packet.op == CHARACTERISTICS and uuid == HEART_RATE:
                    self._send(client, packet.reply(HEART_RATE + HEART_DATA + b"\x04"))
                elif packet.op == SUBSCRIBE and uuid == HEART_DATA:
                    if packet.value == b"\x01":
                        client.subscriptions.add(uuid)
                    else:
                        client.subscriptions.discard(uuid)
                    # Never replay a cached RR packet on subscribe.
                    self._send(client, packet.reply())
                else:
                    self._send(client, packet.reply(code=UNSUPPORTED))
                return
            if client.profile == "kickr6" and (uuid == ZWIFT or uuid in Z_CHARACTERISTICS):
                self._local(client, packet)
                return
        if packet.op == SUBSCRIBE:
            uuid = packet.uuid
            previous = uuid in client.subscriptions
            if packet.value == b"\x01":
                client.subscriptions.add(uuid)
            else:
                client.subscriptions.discard(uuid)
            enabled = uuid in self.internal_subscriptions or any(uuid in c.subscriptions for c in self.clients)

            def subscription_done(reply, _):
                if reply.code and client in self.clients:
                    if previous:
                        client.subscriptions.add(uuid)
                    else:
                        client.subscriptions.discard(uuid)

            self._enqueue(Packet(SUBSCRIBE, packet.seq, body=uuid + bytes([enabled])), client, subscription_done)
            return
        if packet.op == WRITE and packet.uuid == CONTROL:
            value = packet.value
            # Indications must be enabled before any FTMS control transaction.
            if CONTROL not in self.internal_subscriptions:
                self.internal_subscriptions.add(CONTROL)
                self._enqueue(Packet(SUBSCRIBE, body=CONTROL + b"\x01"))
            if client.profile == "kickr6":
                if value[0] == 0x11:
                    grade, self.wind, self.crr, self.cw = parse_simulation(value)
                    self.zwift.grade, self.zwift.mode = grade, "SIM"
                    self.zwift.grade_updated = time.monotonic()
                    self.zwift.wind, self.zwift.crr, self.zwift.cw = self.wind, self.crr, self.cw
                    speed = 0
                    if self.config.shift_mode == "circumference" and self.zwift.ratio is not None:
                        self._apply_ratio()
                    elif self.zwift.ratio is not None:
                        speed = self.telemetry.speed(self.config.physical_ratio, self.config.circumference, time.monotonic())
                        if speed is None:
                            self._send(client, packet.reply(code=WRITE_FAILED))
                            return
                    self.translation = self._calculate_translation(speed)
                    packet = Packet(WRITE, packet.seq, body=CONTROL + simulation(
                        self.translation.grade, self.wind, self.crr, self.cw))
                elif value[0] == 5:
                    self.zwift.mode = "ERG"
                    if len(value) == 3:
                        self.zwift.target_power = struct.unpack("<h", value[1:])[0]
                    self.queue = deque(r for r in self.queue if r.tag != "translation")
                    self._restore_baseline()
                elif value[0] in (1, 4, 8):
                    self.zwift.ratio = None
                    self.zwift.mode = "MANUAL"
                    self.queue = deque(r for r in self.queue if r.tag != "translation")
                    self._restore_baseline()
        self._enqueue(packet, client)

    def _local(self, client, packet):
        uuid = packet.uuid
        if packet.op == CHARACTERISTICS and uuid == ZWIFT:
            body = ZWIFT + b"".join(u + bytes([flags]) for u, flags in Z_CHARACTERISTICS.items())
            self._send(client, packet.reply(body))
        elif packet.op == SUBSCRIBE and uuid in (Z_ASYNC, Z_TX):
            if packet.value == b"\x01":
                client.subscriptions.add(uuid)
            else:
                client.subscriptions.discard(uuid)
            self._send(client, packet.reply())
        elif packet.op == WRITE and uuid == Z_RX:
            try:
                previous_unknown = self.zwift.unknown_messages
                previous_revision = self.zwift.ratio_revision
                action = self.zwift.receive(packet.value)
                if self.zwift.ratio_revision != previous_revision:
                    corrections=self.prediction.counts['corrections']
                    self.prediction.observe(self.zwift.ratio, time.monotonic())
                    if self.prediction.counts['corrections']!=corrections:self.provisional_shifts.reset()
                    self.shift_diagnostics.observe(self.zwift.ratio,self.zwift.gearing,time.monotonic())

                if action == "status" and self.zwift.unknown_messages > previous_unknown:
                    self.event("Unsupported optional Zwift GET; returned empty status: " + packet.value.hex(), logging.WARNING)
                self.wind, self.crr, self.cw = self.zwift.wind, self.zwift.crr, self.zwift.cw
                if action == "unknown":
                    self.event("Unrecognized Zwift command: " + packet.value.hex(), logging.WARNING)
                    self._send(client, packet.reply(code=UNSUPPORTED))
                    return
                if action in ("sim", "erg"):
                    self._ensure_control()
                if action == "sim":
                    if self.config.shift_mode == "circumference" and self.zwift.ratio is not None:
                        self._apply_ratio()
                    elif (self.config.shift_mode == "circumference" and
                          self.circumference_requested != round(self.config.shift_baseline_circumference, 4)):
                        self._restore_baseline()
                    self._translate(time.monotonic())
                elif action == "erg":
                    self.queue = deque(r for r in self.queue if r.tag != "translation")
                    self._restore_baseline()
                    low, high, increment = self.power_range
                    target = self.zwift.target_power
                    if not low <= target <= high:
                        raise ProtocolError("ERG target outside trainer supported power range")
                    self._enqueue(Packet(WRITE, body=CONTROL + b"\x05" + struct.pack("<h", target)),
                                  callback=self._translated, tag="erg")
                self._send(client, packet.reply())
                for characteristic, value in self.zwift.notifications:
                    self._notify(characteristic, value)
                self.zwift.notifications.clear()
            except ProtocolError as exc:
                self.event(str(exc), logging.WARNING)
                self._send(client, packet.reply(code=WRITE_FAILED))
        else:
            self._send(client, packet.reply(code=UNSUPPORTED))

    def _notify(self, uuid, value):
        if uuid == BIKE_DATA and self.config.hrm_address:
            value = bike_with_heart_rate(value, self.hrm.bpm(time.monotonic()) if self.hrm else None)
        if value is None:
            return
        for client in list(self.clients):
            if uuid in client.subscriptions:
                try:
                    self._send(client, Packet(NOTIFY, body=uuid + value))
                except ProtocolError as exc:
                    self.event(f"Dropping slow client: {exc}", logging.WARNING)
                    self._drop(client)

    def _trainer_packet(self, packet):
        self.counters["trainer_rx_packets"] += 1
        self._trace("trainer-in", packet)
        if packet.op == NOTIFY:
            uuid = packet.uuid
            now = time.monotonic()
            old_power_time = self.telemetry.power_updated
            if uuid == WAHOO_CONTROL and self.config.shift_mode == "circumference":
                self.event("Wahoo control notification: " + packet.value.hex())
            try:
                self.telemetry.receive(uuid, packet.value)
            except ProtocolError as exc:
                self.event(str(exc), logging.WARNING)
                if uuid in (BIKE_DATA, POWER_DATA):
                    return
            if self.telemetry.power_updated != old_power_time and (uuid == BIKE_DATA or
                    self.raw_bike_updated is None or now-self.raw_bike_updated>.5 or
                    not int.from_bytes(self.raw_bike[:2], "little") & 64):
                self.power_mux.trainer.observe(self.telemetry.power, now)
            if uuid == BIKE_DATA:
                self.raw_bike, self.raw_bike_updated = packet.value, now
            elif uuid == POWER_DATA:
                self.raw_cycling, self.raw_cycling_updated = packet.value, now
            r = self.current
            private = False
            if uuid == CONTROL and r is not None and r.cp:
                if len(packet.value) != 3 or packet.value[:2] != bytes([0x80, r.packet.value[0]]):
                    raise ProtocolError("unexpected FTMS control indication")
                r.indication = packet.value
                private = r.client is None
                if packet.value[2] == 1 and r.packet.value[0] == 0:
                    self.control_ready = True
                if packet.value[2] == 5:
                    self.control_ready = self.control_requested = False
                if r.reply is not None:
                    self._finish()
            elif uuid == WAHOO_CONTROL and r is not None and r.wahoo:
                # Observed KICKR5 response: 01 48 01 00 <uint16 circumference>.
                expected = b"\x01\x48\x01\x00" + r.packet.value[1:]
                if packet.value != expected:
                    raise ProtocolError("Wahoo circumference result rejected or did not echo requested value")
                r.indication = packet.value
                private = r.client is None
                if r.reply is not None:
                    self._finish()
            if uuid == HEART_DATA and self.config.hrm_address:
                return  # The selected strap owns the virtual HRS stream.
            if not private:
                value = packet.value
                if self.config.power_meter_address and self.selected_power(now)[0] == "meter":
                    if uuid == POWER_DATA:
                        return  # External samples drive CPM at the meter's actual rate.
                    if uuid == BIKE_DATA:
                        value = bike_with_power(value, None)
                self._notify(uuid, value)
            return
        r = self.current
        if r is None or packet.seq != r.seq or packet.op != r.packet.op:
            raise ProtocolError("trainer response does not match outstanding request")
        if packet.code == 0 and packet.op != DISCOVER and packet.uuid != r.packet.uuid:
            raise ProtocolError("trainer response UUID does not match request")
        if r.client is not None and r.client.profile == "kickr6" and packet.op == DISCOVER and not packet.code:
            packet = Packet(packet.op, packet.seq, body=packet.body + ZWIFT)
        if r.client is not None and not packet.code and self.config.hrm_address:
            if packet.op == DISCOVER and HEART_RATE not in service_uuids(packet.body):
                packet = Packet(packet.op, packet.seq, body=packet.body + HEART_RATE)
            elif packet.op == READ and packet.uuid == FEATURES and len(packet.value) == 8:
                features = int.from_bytes(packet.value[:4], "little") | (1 << 10)
                packet = Packet(packet.op, packet.seq, body=FEATURES + features.to_bytes(4, "little") + packet.value[4:])
        r.reply = packet
        if packet.code or not (r.cp or r.wahoo) or r.indication is not None:
            self._finish()

    def _power_trainer_connected(self):
        if not self.ready or not self.upstream or not self.upstream.connected or self.ble_waiting:
            return False
        return not self.upstream_status or any(v["connected"] and v["verified"] for v in self.upstream_status["links"].values())

    def selected_power(self, now=None):
        now = time.monotonic() if now is None else now
        return self.power_mux.select(self.config.power_primary, self._power_trainer_connected(),
                                     bool(self.power_meter and self.power_meter.ready), now,
                                     enabled=bool(self.config.power_meter_address))

    def power_status(self, now=None):
        now = time.monotonic() if now is None else now
        active, watts = self.selected_power(now)
        devices = {"trainer":dict(id="trainer", name="Trainer power", transport="trainer", available=self._power_trainer_connected())}
        trainer_addresses = {str(self.config.ble_address).upper(), str(self.config.backup_ble_address).upper()}
        for device in self.power_discovery.devices:
            if device["address"].upper() not in trainer_addresses:
                devices[device["id"]] = device
        meter_id = None
        if self.config.power_meter_address:
            adapter = self.config.power_meter_adapter or self.config.ble_adapter
            address = self.config.power_meter_address.upper()
            meter_id = f"ble:{adapter}:{address}"
            devices.setdefault(meter_id,dict(id=meter_id,name=self.config.power_meter_name or "Configured power meter",
                                            transport="ble",address=address,adapter=adapter,available=False))
        return dict(devices=list(devices.values()),
                    primary_id=meter_id if self.config.power_primary=="meter" else "trainer",
                    standby_id="trainer" if self.config.power_primary=="meter" else meter_id,
                    active_id=meter_id if active=="meter" else "trainer" if active=="trainer" else None,
                    active=active,power=watts,fallback=active is not None and active!=self.config.power_primary,
                    trainer=dict(connected=self._power_trainer_connected(),**self.power_mux.trainer.status(now)),
                    meter=self.power_meter.status(now) if self.power_meter else None,
                    scanning=self.power_discovery.process is not None, scanned=self.power_discovery.completed,
                    errors=self.power_discovery.errors,persistent=self.config_path is not None)

    def select_power(self, device_id):
        selection=self.power_status()
        device=next((d for d in selection["devices"] if d["id"]==device_id),None)
        if device is None:
            raise ValueError("Select a discovered power meter or trainer power")
        if device_id=="trainer":
            updated=replace(self.config,power_primary="trainer")
        else:
            updated=replace(self.config,power_primary="meter",power_meter_address=device["address"],
                            power_meter_adapter=device["adapter"],power_meter_name=device["name"])
        if self.config_path:
            values=json.loads(self.config_path.read_text())
            values["power_primary"]=updated.power_primary
            for key in ("power_meter_address","power_meter_adapter","power_meter_name"):
                value=getattr(updated,key)
                if value is not None:
                    values[key]=value
            self._save_config(values)
        if (updated.power_meter_address,updated.power_meter_adapter)!=(self.config.power_meter_address,self.config.power_meter_adapter):
            if self.power_meter:
                self.power_meter.close()
                self.power_meter=None
            self.power_mux.meter=type(self.power_mux.meter)()
            self.power_meter_revision=0
        self.config=updated
        self.event(f"Primary power source selected: {device['name']}")

    def _meter_measurement(self, data, now):
        from .power import cycling_power
        watts,_=cycling_power(data)
        self.power_mux.meter.observe(watts,now)
        self._sensor_notify("power", data)
        self._trace("power-meter-in",Packet(NOTIFY,body=POWER_DATA+data))
        meter = self.power_meter
        self.sensor_events.append("power_meter", f"ble:{self.config.power_meter_address}",
                                  meter.session if meter else None, POWER_DATA, data,
                                  dict(power_w=watts, cadence_rpm=meter.cadence if meter else None), now)

    def _publish_selected_power(self, watts, now):
        bike=self.raw_bike if self.raw_bike_updated is not None and now-self.raw_bike_updated<=2.5 else None
        cycling=self.raw_cycling if self.raw_cycling_updated is not None and now-self.raw_cycling_updated<=2.5 else None
        self._notify(BIKE_DATA,bike_with_power(bike,watts))
        self._notify(POWER_DATA,cycling_with_power(cycling,watts))

    def _meter_rejected(self, data, now):
        from .power import cycling_power
        watts, _ = cycling_power(data)
        meter = self.power_meter
        self._trace("power-meter-rejected", Packet(NOTIFY, body=POWER_DATA+data))
        self.sensor_events.append(
            "power_meter_rejected", f"ble:{self.config.power_meter_address}",
            meter.session if meter else None, POWER_DATA, data,
            dict(power_w=watts, accepted=False, reason="high_power_without_ramp"), now)

    def _tick_power(self, now):
        if self.config.power_meter_address and self.power_meter is None:
            self.power_meter=MeterConnection(self.config.power_meter_address,
                                            self.config.power_meter_adapter or self.config.ble_adapter,
                                            self._meter_measurement,self.config.ble_connect_timeout,
                                            spike_filter=self.config.power_spike_filter,
                                            reject=self._meter_rejected)
        if self.power_meter:
            self.power_meter.tick(now)
            if not self.power_meter.ready:
                self.power_mux.meter=type(self.power_mux.meter)()
            if self.ready and BIKE_DATA not in self.internal_subscriptions:
                self._ensure_subscriptions((BIKE_DATA,))
        source,watts=self.selected_power(now)
        changed=source!=self.last_power_source
        if changed:
            self.event("Power source: "+str(self.last_power_source)+" → "+str(source))
            self.last_power_source=source
        if self.power_meter:
            new_sample=self.power_meter.revision!=self.power_meter_revision
            self.power_meter_revision=self.power_meter.revision
            if watts is not None and (changed or source=="meter" and new_sample):
                self._publish_selected_power(watts,now)

    def _close_sensor_endpoint(self, kind):
        endpoint = self.sensor_endpoints.pop(kind, None)
        if endpoint:
            if endpoint['publisher']:
                endpoint['publisher'].close()
            self._drop(endpoint['listener'])
            for client in list(self.sensor_clients):
                if client.profile == kind:
                    self._drop(client)

    def _sync_sensor_endpoints(self, now):
        # Sensor availability and clients do not depend on trainer readiness.
        if self.sensor_shutdown:
            return
        import hashlib
        for kind, address in (("power", self.config.power_meter_address), ("hrm", self.config.hrm_address), ("moxy", self.config.moxy_address)):
            name, port = getattr(self.config, kind + '_dircon_name'), getattr(self.config, kind + '_dircon_port')
            key = (address, name, port, self.config.bind, self.config.mdns)
            endpoint = self.sensor_endpoints.get(kind)
            enabled = self.config.sensor_dircon and bool(address)
            if endpoint and (not enabled or endpoint['key'] != key):
                self._close_sensor_endpoint(kind)
                endpoint = None
                self.sensor_retry_at[kind] = 0
            if not enabled:
                self.sensor_errors.pop(kind, None)
                continue
            if endpoint or now < self.sensor_retry_at.get(kind, 0):
                continue
            sock = None
            publisher = None
            try:
                serial = self.config.name + '-' + kind + '-' + address.upper().replace(':', '')
                profile = SensorProfile(kind, name, serial)
                dual = self.config.bind == '0.0.0.0' and socket.has_dualstack_ipv6()
                sock = socket.socket(socket.AF_INET6 if dual else socket.AF_INET)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if dual:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                sock.bind(('::' if dual else self.config.bind, port))
                sock.listen(8)
                if self.config.mdns:
                    mac = '-'.join(f'{x:02X}' for x in b'\x02' + hashlib.sha256(serial.encode()).digest()[:5])
                    publisher = Publisher(name, SERVICE, port, [f'serial-number={serial}', f'mac-address={mac}',
                                          'ble-service-uuids=' + ('0x' + UUID(bytes=profile.service).hex[4:8]
                                              if profile.service[4:] == FTMS[4:] else str(UUID(bytes=profile.service)))])
                listener = self._register(sock, 'sensor-listener', kind)
                self.sensor_endpoints[kind] = dict(key=key, profile=profile, publisher=publisher, listener=listener)
                self.sensor_errors.pop(kind, None)
                self.event(f"{name} sensor DIRCON listening on port {port}")
            except (OSError, RuntimeError, ValueError) as exc:
                if sock:
                    sock.close()
                if publisher:
                    publisher.close()
                self.sensor_errors[kind] = str(exc)
                self.sensor_retry_at[kind] = now + 10
                self.event(f"{name} sensor DIRCON: {exc}", logging.WARNING)

        for kind, endpoint in self.sensor_endpoints.items():
            publisher = endpoint['publisher']
            if publisher and now >= self.sensor_retry_at.get(kind, 0):
                try:
                    error = publisher.tick(now)
                    if error:
                        self.sensor_errors[kind] = error
                    else:
                        self.sensor_errors.pop(kind, None)
                except (OSError, RuntimeError) as exc:
                    self.sensor_errors[kind] = str(exc)
                    self.sensor_retry_at[kind] = now + 10
                    self.event(f"{kind} sensor advertisement: {exc}", logging.WARNING)

    def _sensor_notify(self, kind, value):
        endpoint = self.sensor_endpoints.get(kind)
        if not endpoint:
            return
        uuid = endpoint['profile'].measurement
        for client in list(self.sensor_clients):
            if client.profile == kind and uuid in client.subscriptions:
                try:
                    self._send(client, Packet(NOTIFY, body=uuid + value))
                except ProtocolError as exc:
                    self.event(f"Dropping slow sensor client: {exc}", logging.WARNING)
                    self._drop(client)

    def sensor_dircon_status(self):
        result = {}
        for kind, address, sensor in (("power", self.config.power_meter_address, self.power_meter),
                                      ("hrm", self.config.hrm_address, self.hrm),
                                      ("moxy", self.config.moxy_address, self.moxy)):
            endpoint = self.sensor_endpoints.get(kind)
            publisher = endpoint['publisher'] if endpoint else None
            result[kind] = dict(name=getattr(self.config, kind+'_dircon_name'),
                                port=getattr(self.config, kind+'_dircon_port'),
                                enabled=self.config.sensor_dircon and bool(address),
                                listening=endpoint is not None,
                                advertised=bool(publisher and publisher.established),
                                clients=sum(c.profile == kind for c in self.sensor_clients),
                                source_connected=bool(sensor and sensor.ready),
                                error=self.sensor_errors.get(kind))
        return result

    def hrm_status(self, now=None):
        now = time.monotonic() if now is None else now
        devices = {d["id"]: d for d in self.hrm_discovery.devices}
        selected = None
        if self.config.hrm_address:
            adapter = self.config.hrm_adapter or self.config.ble_adapter
            selected = f"ble:{adapter}:{self.config.hrm_address.upper()}"
            devices.setdefault(selected, dict(id=selected, name=self.config.hrm_name or "Configured HRM",
                                               address=self.config.hrm_address, adapter=adapter, available=False))
        return dict(devices=list(devices.values()), selected_id=selected, pair=self.config.hrm_pair,
                    reading=self.hrm.status(now) if self.hrm else None,
                    scanning=self.hrm_discovery.process is not None, scanned=self.hrm_discovery.completed,
                    errors=self.hrm_discovery.errors, persistent=self.config_path is not None)

    def select_hrm(self, device_id, pair=False):
        if type(pair) is not bool:
            raise ValueError("pair must be boolean")
        device = next((d for d in self.hrm_status()["devices"] if d["id"] == device_id), None)
        if device_id is not None and device is None:
            raise ValueError("Select a discovered heart rate monitor")
        values = dict(hrm_address=device['address'] if device else None,
                      hrm_name=device['name'] if device else None,
                      hrm_adapter=device['adapter'] if device else None, hrm_pair=pair)
        updated = replace(self.config, **values)
        if self.config_path:
            saved = json.loads(self.config_path.read_text())
            saved.update(values)
            self._save_config(saved)
        if self.hrm:
            self.hrm.close()
            self.hrm = None
        self.config = updated
        if not device:
            for client in self.clients:
                client.subscriptions.discard(HEART_DATA)
        if self.ready:
            self._publish()
        self.event("Heart rate monitor: " + (device['name'] if device else "disabled"))

    def _hrm_measurement(self, data, now):
        values = heart_rate(data)
        self.sensor_events.append("hrm", f"ble:{self.config.hrm_address}",
                                  self.hrm.session if self.hrm else None, HEART_DATA, data, values, now)
        self._trace("hrm-in", Packet(NOTIFY, body=HEART_DATA + data))
        self._notify(HEART_DATA, data)
        self._sensor_notify("hrm", data)
        # An HR-only continuation also updates clients when trainer data is idle.
        bpm = self.hrm.bpm(now) if self.hrm else None
        if bpm is not None:
            self._notify(BIKE_DATA, bike_with_heart_rate(None, bpm))

    def _tick_hrm(self, now):
        if self.config.hrm_address and self.hrm is None:
            self.hrm = HeartConnection(self.config.hrm_address, self.config.hrm_adapter or self.config.ble_adapter,
                                       self._hrm_measurement, self.config.ble_connect_timeout, pair=self.config.hrm_pair)
        if self.hrm:
            self.hrm.tick(now)

    def moxy_status(self, now=None):
        now = time.monotonic() if now is None else now
        devices = {d["id"]: d for d in self.moxy_discovery.devices}
        selected = None
        if self.config.moxy_address:
            adapter = self.config.moxy_adapter or self.config.ble_adapter
            selected = f"ble:{adapter}:{self.config.moxy_address.upper()}"
            devices.setdefault(selected, dict(id=selected, name=self.config.moxy_name or "Configured Moxy",
                                               address=self.config.moxy_address, adapter=adapter, available=False))
        return dict(devices=list(devices.values()), selected_id=selected,
                    reading=self.moxy.status(now) if self.moxy else None,
                    scanning=self.moxy_discovery.process is not None, scanned=self.moxy_discovery.completed,
                    errors=self.moxy_discovery.errors, persistent=self.config_path is not None)

    def select_moxy(self, device_id):
        device = next((d for d in self.moxy_status()["devices"] if d["id"] == device_id), None)
        if device_id is not None and device is None:
            raise ValueError("Select a discovered Moxy")
        values = dict(moxy_address=device['address'] if device else None,
                      moxy_name=device['name'] if device else None,
                      moxy_adapter=device['adapter'] if device else None)
        updated = replace(self.config, **values)
        if self.config_path:
            saved = json.loads(self.config_path.read_text())
            saved.update(values)
            self._save_config(saved)
        if self.moxy:
            self.moxy.close()
            self.moxy = None
        self.config = updated
        self.event("Moxy: " + (device['name'] if device else "disabled"))

    def _moxy_measurement(self, data, now):
        values = moxy_data(data)
        self.sensor_events.append("moxy", f"ble:{self.config.moxy_address}",
                                  self.moxy.session if self.moxy else None, MOXY_DATA, data, values, now)
        self._trace("moxy-in", Packet(NOTIFY, body=MOXY_DATA + data))
        self._sensor_notify("moxy", data)

    def _tick_moxy(self, now):
        if self.config.moxy_address and self.moxy is None:
            self.moxy = MoxyConnection(self.config.moxy_address, self.config.moxy_adapter or self.config.ble_adapter,
                                       self._moxy_measurement, self.config.ble_connect_timeout)
        if self.moxy:
            self.moxy.tick(now)

    def current_trainer(self):
        if self.config.ble_address:
            address = self.config.ble_address.upper()
            return dict(id=f"ble:{self.config.ble_adapter}:{address}", transport="ble", name="Configured trainer",
                        address=address, adapter=self.config.ble_adapter, available=False)
        return dict(id=f"tcp:{self.config.trainer_host}:{self.config.trainer_port}", transport="tcp",
                    name="Configured trainer", address=self.config.trainer_host,
                    port=self.config.trainer_port, available=False)

    def backup_trainer(self):
        if self.config.backup_ble_address:
            address = self.config.backup_ble_address.upper()
            return dict(id=f"ble:{self.config.ble_adapter}:{address}", transport="ble", name="Standby trainer",
                        address=address, adapter=self.config.ble_adapter, available=False)
        if self.config.backup_trainer_host:
            host, port = self.config.backup_trainer_host, self.config.backup_trainer_port
            return dict(id=f"tcp:{host}:{port}", transport="tcp", name="Standby trainer",
                        address=host, port=port, available=False)
        return None

    def trainer_selection(self):
        current = self.current_trainer()
        own_serials = {f"{self.config.name}-kickr5", f"{self.config.name}-kickr6", self.config.shifting_id}
        own_serials.update(self.config.name + '-' + kind + '-' + address.upper().replace(':', '')
                           for kind, address in (("power", self.config.power_meter_address), ("hrm", self.config.hrm_address), ("moxy", self.config.moxy_address)) if address)
        devices = {d["id"]: d for d in self.discovery.devices if d.get("serial") not in own_serials - {None} and d.get("trainer_candidate", True)}
        devices.setdefault(current["id"], current)
        backup = self.backup_trainer()
        if backup:
            devices.setdefault(backup["id"], backup)
        devices = sorted(devices.values(), key=lambda d: (d["transport"] != "tcp", d["name"], d["id"]))
        preferred = next((d["id"] for d in devices if d["transport"] == "tcp" and d["available"]), current["id"])
        if self.config.preferred_upstream == current["transport"]:
            preferred = current["id"]
        return dict(devices=devices, current_id=current["id"], backup_id=backup["id"] if backup else None, default_id=preferred,
                    scanning=self.discovery.process is not None, scanned=self.discovery.completed,
                    errors=self.discovery.errors, switching=self.pending_upstream is not None,
                    can_switch=not self.clients and self.pending_upstream is None,
                    preference=self.config.preferred_upstream,
                    persistent=self.config_path is not None)

    def _save_config(self, values):
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.config_path.parent, delete=False) as f:
                temporary = Path(f.name)
                json.dump(values, f, indent=2)
                f.write("\n")
            os.chmod(temporary, self.config_path.stat().st_mode & 0o777)
            temporary.replace(self.config_path)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()

    def select_trainer(self, device_id):
        if self.clients or self.pending_upstream is not None:
            raise RuntimeError("Disconnect Zwift before changing the trainer connection")
        selection = self.trainer_selection()
        device = next((d for d in selection["devices"] if d["id"] == device_id), None)
        if device is None:
            raise ValueError("Select a discovered trainer; scan again if it is no longer listed")
        opposite = [d for d in selection["devices"] if d["transport"] != device["transport"] and d["available"]]
        old_current = self.current_trainer()
        backup = (old_current if old_current["transport"] != device["transport"] else self.backup_trainer())
        if backup is None and len(opposite) == 1:
            backup = opposite[0]
        if device["transport"] == "tcp":
            updated = replace(self.config, ble_address=None, trainer_host=device["address"], trainer_port=device["port"],
                              backup_trainer_host=None, backup_ble_address=backup["address"] if backup else None,
                              ble_adapter=backup.get("adapter", self.config.ble_adapter) if backup else self.config.ble_adapter)
            route = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                route.connect((updated.trainer_host, updated.trainer_port))
                if route.getsockname()[0] == updated.trainer_host and updated.trainer_port in (
                        updated.http_port, updated.kickr5_port, updated.kickr6_port):
                    raise ValueError("Cannot select this bridge as its own upstream")
            finally:
                route.close()
        else:
            updated = replace(self.config, trainer_host="127.0.0.1", ble_address=device["address"], ble_adapter=device["adapter"],
                              backup_ble_address=None, backup_trainer_host=backup["address"] if backup else None,
                              backup_trainer_port=backup["port"] if backup else 36866)
        updated = replace(updated, preferred_upstream=device["transport"])
        same_upstream = (device_id == selection["current_id"] and
                         self.redundant_endpoints() == self.redundant_endpoints(updated))
        if self.config_path:
            values = json.loads(self.config_path.read_text())
            if not isinstance(values, dict):
                raise ValueError("Configuration file must contain a JSON object")
            values["preferred_upstream"] = updated.preferred_upstream
            for key in ("backup_ble_address", "backup_trainer_host", "backup_trainer_port"):
                values.pop(key, None)
            if updated.backup_ble_address:
                values["backup_ble_address"] = updated.backup_ble_address
                values["ble_adapter"] = updated.ble_adapter
            if updated.backup_trainer_host:
                values.update(backup_trainer_host=updated.backup_trainer_host, backup_trainer_port=updated.backup_trainer_port)
            if updated.ble_address:
                values.pop("trainer_host", None)
                values.update(ble_address=updated.ble_address, ble_adapter=updated.ble_adapter)
            else:
                values.pop("ble_address", None)
                values.update(trainer_host=updated.trainer_host, trainer_port=updated.trainer_port)
            self._save_config(values)
        if same_upstream:
            self.config = updated
            return
        self.pending_upstream = updated
        self.event(f"Selected {device['transport'].upper()} trainer {device['name']} ({device['address']})")
        if self.ready and self.config.shift_mode == "circumference" and self.circumference_written is not None:
            self.queue.clear()
            self._set_circumference(self.config.shift_baseline_circumference,
                after=lambda: self._lost("Changing upstream after restoring baseline", session_reset=True))
        else:
            self._lost("Changing selected trainer connection", session_reset=True)

    def controller_status(self):
        scan = self.controller_discovery
        return dict(**self.play_proxy.status(),prediction=self.prediction.status(),
                    scanning=scan.process is not None, scanned=scan.completed,
                    scan_age_s=None if scan.completed_at is None else round(time.monotonic()-scan.completed_at, 1),
                    devices=scan.devices, errors=scan.errors)

    def status(self):
        now = time.monotonic()
        telemetry = asdict(self.telemetry)
        for key in ("updated", "power_updated", "speed_updated", "cadence_updated"):
            value = telemetry.pop(key)
            telemetry[key + "_age_s"] = None if value is None else round(now - value, 2)
        _, selected_watts = self.selected_power(now)
        telemetry["power"] = selected_watts
        profile_connections = {profile: sum(c.profile == profile for c in self.clients)
                               for profile in ("kickr5", "kickr6")}
        upstream_connected = bool(self.upstream and self.upstream.connected and not self.ble_waiting)
        upstream_address = (f"BLE {self.config.ble_address} ({self.config.ble_adapter})" if self.config.ble_address else
                            f"{self.config.trainer_host}:{self.config.trainer_port}")
        if self.upstream_status:
            upstream_connected = upstream_connected and any(l["connected"] and l["verified"] for l in self.upstream_status["links"].values())
        upstream_state = ("Connected" if self.ready else "Discovering services" if upstream_connected
                          else "Connecting" if self.upstream else "Disconnected; retrying")
        if self.upstream_status and not upstream_connected:
            upstream_state = "Both trainer links unavailable; retrying"
        return dict(version=__version__, uptime_s=round(now - self.started),
                    trainer=upstream_address, upstream_transport="ble" if self.config.ble_address else "tcp",
                    ready=self.ready and upstream_connected, connected=upstream_connected,
                    trainer_selection=self.trainer_selection(),
                    redundancy=self.upstream_status,
                    active_profile=self.active_profile, clients=len(self.clients),
                    links=dict(wahoo=dict(state=upstream_state, connected=upstream_connected,
                                          ready=self.ready and upstream_connected, address=upstream_address),
                               **{profile: dict(connected=count > 0, clients=count,
                                                port=getattr(self.config, profile + "_port"),
                                                advertised=self.config.mdns and self.ready and
                                                    (not self.config.hide_kickr5 if profile == "kickr5" else self.shifting_available),
                                                name=(self.config.shifting_name if profile == "kickr6" else None) or
                                                     f"{self.config.name} v{profile.upper()}")
                                  for profile, count in profile_connections.items()}),
                    shifting_available=self.shifting_available, shifting_experimental=True,
                    control_ready=self.control_ready, mode=self.zwift.mode,
                    gear=self.zwift.gear, ratio=self.zwift.ratio, requested_grade=self.zwift.grade,
                    gearing=self.zwift.gearing.status(self.zwift.ratio),
                    zwift_simulation_grade=self.zwift.grade if self.zwift.grade_updated is not None else None,
                    difficulty=dict(percent=self.difficulty_percent, zwift_baseline_percent=self.config.zwift_difficulty),
                    effective_simulation_grade=self._effective_grade() if self.zwift.grade_updated is not None else None,
                    zwift_grade_age_s=None if self.zwift.grade_updated is None else round(now - self.zwift.grade_updated, 2),
                    trainer_grade=self.trainer_grade,
                    trainer_grade_age_s=None if self.trainer_grade_updated is None else round(now - self.trainer_grade_updated, 2),
                    target_power=self.zwift.target_power, unknown_zwift_messages=self.zwift.unknown_messages,
                    simulation=dict(wind_mps=self.wind, crr=self.crr, cw=self.cw),
                    translation=asdict(self.translation) if self.translation else None,
                    stale_telemetry=self.stale_telemetry,
                    physical_ratio=self.config.physical_ratio, trainer_mass_kg=self.config.trainer_mass_kg,
                    drivetrain=self.drivetrain(),
                    power_sources=self.power_status(now),
                    heart_rate=self.hrm_status(now),
                    moxy=self.moxy_status(now),
                    virtual_devices=virtual_devices.read(),
                    sensor_dircon=self.sensor_dircon_status(),
                    controllers=self.controller_status(),
                    ride_gateway=self.ride_gateway_status(),
                    shifting=dict(method=self.config.shift_mode,
                                  scale_percent=self.circumference_scale_percent,
                                  baseline_circumference_mm=self.config.shift_baseline_circumference * 1000,
                                  baseline_ratio=self.config.shift_baseline_ratio,
                                  requested_circumference_mm=None if self.circumference_requested is None else self.circumference_requested * 1000,
                                  written_circumference_mm=None if self.circumference_written is None else self.circumference_written * 1000,
                                  write_age_s=None if self.circumference_updated is None else round(now - self.circumference_updated, 2),
                                  ratio_matches_table=self.ratio_matches_table,
                                  error=self.circumference_error),
                    telemetry=telemetry, queue_depth=len(self.queue), counters=self.counters,
                    services=[str(UUID(bytes=u)) for u in self.services],
                    feature_hex=self.feature_value.hex(), events=list(self.events),
                    mdns=[dict(name=p.command[1], established=p.established) for p in self.publishers])

    def ride_gateway_status(self):
        from .ride_settings import snapshot
        try:
            return snapshot(self.config.ride_gateway_config, self.config.ride_gateway_status)
        except (ValueError, OSError) as exc:
            return dict(configured=bool(self.config.ride_gateway_config), available=False, error=str(exc))

    def _coaching(self):
        if self.coaching is None:
            from .remote_client import RemoteClients
            path = self.config_path.with_name(self.config_path.stem + "-coaches.json") if self.config_path else None
            self.coaching = RemoteClients(path)
        return self.coaching

    def _http(self, ch, data):
        ch.incoming.extend(data)
        if len(ch.incoming) > 8192:
            self._drop(ch)
            return
        if b"\r\n\r\n" not in ch.incoming:
            return
        raw_headers, raw_body = bytes(ch.incoming).split(b"\r\n\r\n", 1)
        line = raw_headers.split(b"\r\n", 1)[0].split()
        if len(line) != 3:
            self._drop(ch)
            return
        method, path, _ = line
        headers = {}
        for row in raw_headers.split(b"\r\n")[1:]:
            name, sep, value = row.partition(b":")
            if not sep or name.lower() in headers:
                self._http_reply(ch, "400 Bad Request", "text/plain", b"Invalid headers\n")
                return
            headers[name.lower()] = value.strip().decode("latin-1")
        try:
            length = int(headers.get(b"content-length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > 1024 or b"transfer-encoding" in headers:
            self._http_reply(ch, "400 Bad Request", "text/plain", b"Invalid body length\n")
            return
        if len(raw_body) < length:
            return
        code, mime = "200 OK", "text/html; charset=utf-8"
        if method == b"POST" and path in (b"/api/virtual-devices", b"/api/ride-gateway", b"/api/coaching", b"/api/difficulty", b"/api/circumference-scale", b"/api/drivetrain", b"/api/power/scan", b"/api/power/select", b"/api/hrm/scan", b"/api/hrm/select", b"/api/moxy/scan", b"/api/moxy/select", b"/api/controllers/scan", b"/api/controllers/control", b"/api/trainers/scan", b"/api/trainers/select"):
            mime = "application/json"
            origin = headers.get(b"origin")
            if origin and urlsplit(origin).netloc.lower() != headers.get(b"host", "").lower():
                code, body = "403 Forbidden", b'{"error":"Origin does not match host"}'
            elif headers.get(b"content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                code, body = "415 Unsupported Media Type", b'{"error":"Use application/json"}'
            else:
                try:
                    settings = json.loads(raw_body[:length])
                    if path.endswith(b"/scan") and any(d.process for d in
                            (self.discovery, self.power_discovery, self.hrm_discovery,
                             self.moxy_discovery, self.controller_discovery)):
                        raise RuntimeError("Wait for the current Bluetooth scan to finish")
                    if path == b"/api/virtual-devices":
                        if self.clients or self.sensor_clients or self.ride_gateway_status().get("clients"):
                            raise RuntimeError("Disconnect applications before changing virtual devices")
                        from .virtual_devices import save
                        body = json.dumps(save(settings)).encode()
                        if self.ready:
                            self._publish()
                    elif path == b"/api/coaching":
                        if not isinstance(settings, dict):
                            raise ValueError("Expected a coaching command object")
                        self._coaching().action(settings)
                        body = json.dumps(self.coaching.snapshot()).encode()
                    elif path == b"/api/ride-gateway":
                        if not isinstance(settings, dict) or set(settings) != {"mode"}:
                            raise ValueError("Expected an object containing mode")
                        from .ride_settings import save_mode
                        body = json.dumps(save_mode(self.config.ride_gateway_config,
                            self.config.ride_gateway_status, settings['mode'])).encode()
                    elif path == b"/api/controllers/control":
                        repeat_command=(isinstance(settings,dict) and set(settings)=={"action","rate"} and
                                        settings["action"]=="repeat" and type(settings["rate"]) is int and settings["rate"] in (0,5,6,7,8,9))
                        delay_command=(isinstance(settings,dict) and set(settings)=={"action","delay_ms"} and
                                       settings["action"]=="repeat-delay" and valid_delay(settings["delay_ms"]))
                        max_shifts_command=(isinstance(settings,dict) and set(settings)=={'action','count'} and
                                            settings['action']=='max-auto-shifts' and valid_max_shifts(settings['count']))
                        threshold_command=(isinstance(settings,dict) and set(settings)=={'action','press','release'} and
                                           settings['action']=='thresholds' and valid_thresholds(settings['press'],settings['release']))
                        window_command=(isinstance(settings,dict) and set(settings)=={'action','window_ms'} and
                                      settings['action']=='single-press-window' and valid_single_window(settings['window_ms']))
                        fast_release_command=(isinstance(settings,dict) and set(settings)=={"action","enabled"} and
                                              settings["action"]=="fast-release" and type(settings["enabled"]) is bool)
                        if not isinstance(settings,dict) or (not repeat_command and not delay_command and not fast_release_command and not max_shifts_command and not threshold_command and not window_command and settings not in ({"action":"test-start"},{"action":"test-stop"},{"action":"start"},{"action":"stop"},{"action":"rearm"},{"action":"retry-left"},{"action":"retry-right"},
                                                                                 {"action":"swap","enabled":True},{"action":"swap","enabled":False},
                                                                                 {"action":"hardware","enabled":True},{"action":"hardware","enabled":False},
                                                                                 {"action":"prediction","enabled":True},{"action":"prediction","enabled":False},
                                                                                 {"action":"local-shift-haptics","enabled":True},{"action":"local-shift-haptics","enabled":False})):
                            raise ValueError("Unknown Play control command")
                        self.event('Play control requested: '+json.dumps(settings,sort_keys=True))
                        self.shift_diagnostics.note('control-request',command=settings)
                        if settings['action']=='test-start':
                            self.play_proxy.command({'action':'trace','enabled':True})
                            self.shift_diagnostics.start(Path.home()/'.local/state/ftms56/shift-tests',self.play_proxy.status())
                        elif settings['action']=='test-stop':
                            self.play_proxy.command({'action':'trace','enabled':False})
                            self.shift_diagnostics.stop()
                        elif settings['action']=='prediction':
                            if type(settings['enabled']) is not bool:raise ValueError('Prediction enabled must be boolean')
                            self.prediction.enabled=settings['enabled']
                            self.prediction.cancel('Prediction setting changed',time.monotonic())
                            if self._prediction_ready() and self.zwift.ratio is not None:self._apply_ratio()
                        elif settings["action"]=="start":
                            self.play_proxy.start()
                            if self.shift_diagnostics.file:
                                self.play_proxy.command({'action':'trace','enabled':True})
                                self.shift_diagnostics.note('controller-trace-resumed')
                        else:self.play_proxy.command(settings)
                        body=json.dumps(self.controller_status()).encode()
                    elif path == b"/api/controllers/scan":
                        if settings != {}:
                            raise ValueError("Expected an empty object")
                        if self.clients:
                            raise RuntimeError("Disconnect Zwift before scanning for Play controllers")
                        if self.discovery.process or self.power_discovery.process:
                            raise RuntimeError("Wait for the current Bluetooth scan to finish")
                        self.controller_discovery.start(self.config.ble_adapter)
                        body = json.dumps(self.controller_status()).encode()
                    elif path == b"/api/hrm/scan":
                        if settings != {}:
                            raise ValueError("Expected an empty object")
                        if self.clients:
                            raise RuntimeError("Disconnect Zwift before scanning for HRMs")
                        if any(d.process for d in (self.discovery, self.power_discovery, self.controller_discovery)):
                            raise RuntimeError("Wait for the current Bluetooth scan to finish")
                        self.hrm_discovery.start(self.config.hrm_adapter or self.config.ble_adapter)
                        body = json.dumps(self.hrm_status()).encode()
                    elif path == b"/api/hrm/select":
                        if not isinstance(settings, dict) or set(settings) != {"id", "pair"}:
                            raise ValueError("Expected id and pair")
                        self.select_hrm(settings["id"], settings["pair"])
                        body = json.dumps(self.hrm_status()).encode()
                    elif path == b"/api/moxy/scan":
                        if settings != {}:
                            raise ValueError("Expected an empty object")
                        if self.clients:
                            raise RuntimeError("Disconnect Zwift before scanning for Moxy sensors")
                        if any(d.process for d in (self.discovery, self.power_discovery, self.controller_discovery, self.hrm_discovery)):
                            raise RuntimeError("Wait for the current Bluetooth scan to finish")
                        self.moxy_discovery.start(self.config.moxy_adapter or self.config.ble_adapter)
                        body = json.dumps(self.moxy_status()).encode()
                    elif path == b"/api/moxy/select":
                        if not isinstance(settings, dict) or set(settings) != {"id"}:
                            raise ValueError("Expected id")
                        self.select_moxy(settings["id"])
                        body = json.dumps(self.moxy_status()).encode()
                    elif path == b"/api/power/scan":
                        if settings != {}:
                            raise ValueError("Expected an empty object")
                        if self.clients:
                            raise RuntimeError("Disconnect Zwift before scanning for power meters")
                        self.power_discovery.start(self.config.power_meter_adapter or self.config.ble_adapter)
                        body = json.dumps(self.power_status()).encode()
                    elif path == b"/api/power/select":
                        if not isinstance(settings, dict) or set(settings) != {"id"}:
                            raise ValueError("Expected an object containing id")
                        self.select_power(settings["id"])
                        body = json.dumps(self.power_status()).encode()
                    elif path == b"/api/difficulty":
                        if not isinstance(settings, dict) or set(settings) != {"percent"}:
                            raise ValueError("Expected an object containing percent")
                        self.set_difficulty(settings["percent"])
                        body = json.dumps(self.status()["difficulty"]).encode()
                    elif path == b"/api/drivetrain":
                        if not isinstance(settings, dict) or set(settings) != {"chainring_teeth", "rear_cog_teeth"}:
                            raise ValueError("Expected chainring_teeth and rear_cog_teeth")
                        self.set_drivetrain(**settings)
                        body = json.dumps(self.drivetrain()).encode()
                    elif path == b"/api/circumference-scale":
                        if not isinstance(settings, dict) or set(settings) != {"percent"}:
                            raise ValueError("Expected an object containing percent")
                        self.set_circumference_scale(settings["percent"])
                        body = json.dumps(dict(percent=self.circumference_scale_percent)).encode()
                    else:
                        if not isinstance(settings, dict) or set(settings) != (set() if path.endswith(b"/scan") else {"id"}):
                            raise ValueError("Expected {} for scan or an object containing id for selection")
                        if path.endswith(b"/scan"):
                            if self.clients:
                                raise RuntimeError("Disconnect Zwift before scanning for trainers")
                            self.backup_discovery_checked = False
                            self.discovery.start(self.config.ble_adapter)
                        else:
                            self.select_trainer(settings["id"])
                        body = json.dumps(self.trainer_selection()).encode()
                except RuntimeError as exc:
                    code, body = "409 Conflict", json.dumps(dict(error=str(exc))).encode()
                except (ValueError, UnicodeDecodeError, OSError) as exc:
                    code, body = "400 Bad Request", json.dumps(dict(error=str(exc))).encode()
        elif method != b"GET":
            code, body = "405 Method Not Allowed", b"Method not allowed\n"
        elif path == b"/":
            body = self.html
        elif path == b"/coaching":
            body = importlib.resources.files("ftms56").joinpath("remote.html").read_bytes()
        elif path == b"/api/coaching":
            state = self.coaching.snapshot() if self.coaching else dict(connections=[], error=self.coaching_error)
            mime, body = "application/json", json.dumps(state).encode()
        elif path == b"/api/shift-status":
            mime, body = "application/json", json.dumps(dict(self.shift_diagnostics.status(),local=self.local_shift_display)).encode()
        elif path.split(b"?", 1)[0] == b"/api/sensor-events":
            mime = "application/json"
            try:
                query = parse_qs(urlsplit(path.decode('ascii')).query, keep_blank_values=True)
                if set(query) - {"epoch", "after", "limit"} or any(len(v) != 1 for v in query.values()):
                    raise ValueError("Invalid sensor event query")
                args = {k: v[0] for k, v in query.items()}
                if 'limit' in args:
                    args['limit'] = int(args['limit'])
                body = json.dumps(self.sensor_events.read(**args)).encode()
            except (ValueError, UnicodeError) as exc:
                code, body = "400 Bad Request", json.dumps(dict(error=str(exc))).encode()
        elif path == b"/api/status":
            mime, body = "application/json", json.dumps(self.status()).encode()
        elif path == b"/healthz":
            healthy = self.status()["ready"]
            code = "200 OK" if healthy else "503 Service Unavailable"
            mime, body = "text/plain", b"ready\n" if healthy else b"trainer unavailable\n"
        else:
            code, body = "404 Not Found", b"Not found\n"
        self._http_reply(ch, code, mime, body)

    def _http_reply(self, ch, code, mime, body):
        header = f"HTTP/1.1 {code}\r\nContent-Type: {mime}\r\nContent-Length: {len(body)}\r\nConnection: close\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n\r\n"
        self._send(ch, header.encode() + body)
        ch.closing = True

    def _read(self, ch):
        data = ch.sock.recv(65536)
        if not data:
            if ch is self.upstream:
                self._lost("trainer closed the connection")
            else:
                self._drop(ch)
            return
        ch.last_read = time.monotonic()
        if ch.kind == "http":
            if not ch.closing:
                self._http(ch, data)
            return
        counter = "trainer_rx_bytes" if ch is self.upstream else "client_rx_bytes"
        self.counters[counter] += len(data)
        was_partial = bool(ch.decoder.buffer)
        packets = ch.decoder.feed(data)
        if ch.decoder.buffer:
            if not was_partial or packets:
                ch.partial_since = time.monotonic()
        else:
            ch.partial_since = None
        for packet in packets:
            if ch not in self.channels:
                break
            if ch.kind == "sensor-client":
                endpoint = self.sensor_endpoints.get(ch.profile)
                if endpoint is None:
                    self._drop(ch)
                    break
                sensor = {'power': self.power_meter, 'hrm': self.hrm, 'moxy': self.moxy}[ch.profile]
                reply = endpoint['profile'].request(packet, ch.subscriptions, sensor)
                self._send(ch, reply)
            elif ch is self.upstream:
                if self.redundant_endpoints() and packet.op == 0:
                    from .redundancy import READY, STATUS
                    if packet.body.startswith(STATUS) and not packet.code:
                        previous = self.upstream_status
                        self.upstream_status = json.loads(packet.body[len(STATUS):])
                        serial = self.upstream_status.get("serial")
                        if serial and self.config.trainer_serial is None:
                            self.config = replace(self.config, trainer_serial=serial)
                            if self.config_path:
                                try:
                                    values = json.loads(self.config_path.read_text())
                                    values["trainer_serial"] = serial
                                    self._save_config(values)
                                except (OSError, ValueError) as exc:
                                    self.event(f"Could not save verified trainer serial: {exc}", logging.WARNING)
                        if previous and previous.get("telemetry_source") != self.upstream_status.get("telemetry_source"):
                            self.event("Trainer telemetry: " + str(self.upstream_status.get("last_switch")))
                        continue
                    if packet.code or packet.body != READY or not self.ble_waiting:
                        raise ProtocolError("Redundant upstream helper failed")
                    self.ble_waiting = False
                    self.counters["reconnects"] += 1
                    self.event("Verified trainer link connected; standby connects independently")
                    self._bootstrap()
                    continue
                if self.config.ble_address and packet.op == 0:
                    from .ble import READY
                    if packet.code or packet.body != READY or not self.ble_waiting:
                        raise ProtocolError("BLE helper: " + packet.body.decode(errors="replace"))
                    self.ble_waiting = False
                    self.counters["reconnects"] += 1
                    self.event("Connected to BLE trainer; discovering GATT services")
                    self._bootstrap()
                    continue
                self._trainer_packet(packet)
            else:
                self._client_packet(ch, packet)

    def _write(self, ch):
        if not ch.connected:
            error = ch.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if error:
                raise OSError(error, "trainer connect")
            ch.connected = True
            self.counters["reconnects"] += 1
            self.event("Connected to trainer; discovering FTMS capabilities")
            self._bootstrap()
        if ch.out:
            size = ch.sock.send(ch.out)
            if not size:
                raise OSError("socket write returned zero")
            del ch.out[:size]
            if ch.kind != "http":
                counter = "trainer_tx_bytes" if ch is self.upstream else "client_tx_bytes"
                self.counters[counter] += size
        if not ch.out and ch.closing:
            self._drop(ch)
        else:
            self._interest(ch)

    def _prediction_ready(self):
        return (self.ready and self.control_ready and self.active_profile=='kickr6' and
                self.zwift.mode=='SIM' and self.config.shift_mode=='circumference')

    def _sync_play_pipe(self):
        process=self.play_proxy.process
        fd=process.stdout.fileno() if process and process.poll() is None else None
        if fd==self.play_proxy_fd and process is self.play_proxy_process:return
        if self.play_proxy_fd is not None:
            try:self.selector.unregister(self.play_proxy_fd)
            except KeyError:pass
        self.play_proxy_fd=fd;self.play_proxy_process=process
        if fd is not None:self.selector.register(fd,selectors.EVENT_READ,'play-events')

    def _tick_play(self,now):
        self.play_proxy.tick()
        while self.play_proxy.events:
            event=self.play_proxy.events.popleft()
            if isinstance(event,dict) and event.get('diagnostic'):
                self.shift_diagnostics.note('controller-'+event['kind'],event=event)
                continue
            if (not isinstance(event,dict) or event.get('kind') not in ('press','cancel','preview','discard') or
                    event.get('side') not in ('left','right') or
                    type(event.get('id')) is not int or type(event.get('time')) not in (int,float) or
                    not math.isfinite(event['time']) or event.get('direction') not in (-1,1)):
                continue
            haptic_event=None
            if event['kind']=='preview':
                self.provisional_shifts.add(event)
                self.shift_diagnostics.note('shift-provisional',event=event)
                haptic_event=event
            elif event['kind']=='discard':
                self.provisional_shifts.discard(event['tokens'])
                self.shift_diagnostics.note('shift-discarded',event=event)
            elif event['kind']=='cancel':
                self.provisional_shifts.reset()
                self.prediction.cancel(event.get('reason','Controller reset'),now,cooldown=.15)
                self.shift_diagnostics.pending.clear()
                self.shift_diagnostics.expected=self.shift_diagnostics.actual
                self.shift_diagnostics.note('controller-cancel',event=event)
            else:
                self.shift_diagnostics.press(event,self.zwift.gearing,now)
                if event.get('token'):self.provisional_shifts.sent(event['token'])
                if self.prediction.press(event,self.zwift.gearing,now,ready=self._prediction_ready()):
                    haptic_event=event
            self.provisional_shifts.expire(now)
            if self._prediction_ready() and self.zwift.ratio is not None:
                self._apply_ratio(haptic_event=haptic_event if -.01<=now-event['time']<=.2 else None)
        if not self.play_proxy.process or not self._prediction_ready():
            self.prediction.cancel('Controller or trainer session unavailable',now)
        if self.prediction.expire(now):self.provisional_shifts.reset()
        self.provisional_shifts.expire(now)
        if not self.play_proxy.process or not self._prediction_ready():self.provisional_shifts.reset()
        if self._prediction_ready() and self.zwift.ratio is not None:self._apply_ratio()

    def step(self, timeout=.25):
        # Wake directly on controller IPC, rather than waiting for the next
        # trainer telemetry packet or one-second controller status report.
        self._sync_play_pipe()
        if self.prediction.pending:
            timeout=min(timeout,max(0,self.prediction.pending[0]["time"]+self.prediction.timeout-time.monotonic()))
        if self.config.power_meter_address or self.config.hrm_address or self.config.moxy_address:
            timeout = min(timeout, .02)
        for key, mask in self.selector.select(timeout):
            if self.stopping:
                return
            if key.data=='play-events':
                try:self._tick_play(time.monotonic())
                except (OSError,ProtocolError,ValueError) as exc:self._lost(f'Play shift dispatch: {exc}')
                continue
            ch = key.data
            if ch not in self.channels:
                continue
            try:
                if ch.kind.endswith("listener"):
                    self._accept(ch)
                    continue
                # Complete nonblocking connect before attempting recv().
                if mask & selectors.EVENT_WRITE:
                    self._write(ch)
                if ch in self.channels and ch.connected and mask & selectors.EVENT_READ:
                    self._read(ch)
            except (BlockingIOError, InterruptedError):
                pass
            except (OSError, ProtocolError, ValueError) as exc:
                if ch is self.upstream:
                    self._lost(f"trainer error: {exc}")
                else:
                    self.event(f"{ch.kind} error: {exc}", logging.WARNING)
                    self._drop(ch)
        if self.stopping:
            return
        now = time.monotonic()
        try:
            self.discovery.tick(now)
            self.power_discovery.tick(now)
            self.hrm_discovery.tick(now)
            self.moxy_discovery.tick(now)
            self.controller_discovery.tick(now)
            self._tick_play(now)
            self._tick_power(now)
            self._tick_hrm(now)
            self._tick_moxy(now)
            self._sync_sensor_endpoints(now)
            if self.coaching:
                self.coaching.publish(self, now)
            if self.discovery.completed and not self.backup_discovery_checked and not self.clients and not self.pending_upstream:
                self.backup_discovery_checked = True
                if not self.redundant_endpoints():
                    candidates = [d for d in self.trainer_selection()["devices"]
                                  if d["available"] and d.get("trainer_candidate", True) and d["transport"] != self.current_trainer()["transport"]]
                    if len(candidates) == 1:
                        self.select_trainer(self.current_trainer()["id"])
            if self.upstream is None and now >= self.next_connect:
                self._connect()
            if self.upstream and (not self.upstream.connected or self.ble_waiting) and now >= self.connect_deadline:
                self._lost("trainer connection timed out")
            if self.current and now >= self.current.deadline:
                self._lost("trainer request/FTMS indication timed out")
            if self.ready and now >= self.next_heartbeat:
                if not any(r.tag == "heartbeat" for r in self.queue) and not (self.current and self.current.tag == "heartbeat"):
                    def heartbeat_done(reply, _):
                        if reply.code:
                            raise ProtocolError("trainer rejected heartbeat request")

                    self._enqueue(Packet(READ, body=FEATURES) if self.feature_value else Packet(DISCOVER),
                                  callback=heartbeat_done, tag="heartbeat")
                self.next_heartbeat = now + self.config.heartbeat_interval
            if self.active_profile == "kickr6":
                if self.control_ready:
                    self._translate(now)
                _, watts = self.selected_power(now)
                if now - self.last_riding_data >= 1 and watts is not None:
                    cadence = self.telemetry.cadence if self.telemetry.cadence_updated is not None and now-self.telemetry.cadence_updated<=5 else 0
                    self._notify(Z_ASYNC, riding_data(watts, cadence or 0))
                    self.last_riding_data = now
            for publisher in self.publishers:
                error = publisher.tick(now)
                if error:
                    self.event(error, logging.WARNING)
            for ch in list(self.channels):
                if ch.kind == "http" and now - ch.opened > 5:
                    self._drop(ch)
                elif ch.kind in ("client", "sensor-client") and ch.partial_since is not None and now - ch.partial_since > 5:
                    self._drop(ch)
            self._pump(now)
        except (OSError, ProtocolError, ValueError) as exc:
            self._lost(f"session error: {exc}")

    def run(self):
        try:
            self.start()
            while not self.stopping:
                self.step()
        finally:
            self.sensor_shutdown = True
            # On a normal service stop, drain a baseline write before closing.
            # A network failure or abrupt process death cannot guarantee restoration.
            if (self.config.shift_mode == "circumference" and self.ready and
                    self.circumference_requested is not None):
                self.active_profile = None
                self._unpublish()
                clients, self.clients = self.clients, set()
                for ch in clients:
                    self._drop(ch)
                for ch in list(self.channels):
                    if ch.kind.endswith("-listener"):
                        self._drop(ch)
                self.queue.clear()
                self._restore_baseline()
                self.stopping = False
                deadline = time.monotonic() + min(self.config.request_timeout, 3)
                while self.upstream and (self.queue or self.current) and time.monotonic() < deadline:
                    self.step(.01)
                if (self.queue or self.current or
                        self.circumference_written != round(self.config.shift_baseline_circumference, 4)):
                    self.event("Baseline restoration not confirmed on shutdown", logging.WARNING)
            self.close()

    def close(self):
        if self.coaching:
            self.coaching.close()
            self.coaching = None
        self.shift_diagnostics.stop()
        self.stopping = True
        self.sensor_shutdown = True
        for kind in list(self.sensor_endpoints):
            self._close_sensor_endpoint(kind)
        self.discovery.close()
        self.power_discovery.close()
        self.moxy_discovery.close()
        if self.moxy:
            self.moxy.close()
            self.moxy = None
        self.hrm_discovery.close()
        if self.hrm:
            self.hrm.close()
            self.hrm = None
        self.controller_discovery.close()
        self.play_proxy.close()
        if self.power_meter:
            self.power_meter.close()
            self.power_meter = None
        self._unpublish()
        self.clients.clear()
        for ch in list(self.channels):
            self._drop(ch)
        if self.ble_worker:
            self.ble_worker.close()
            self.ble_worker = None
        self.selector.close()
        if self.trace:
            self.trace.close()
            self.trace = None
