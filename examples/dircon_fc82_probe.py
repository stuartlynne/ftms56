"""Discovery/handshake probe only: no trainer controls or button forwarding.

Run with an installed ftms56 Python environment. Writes are recorded as metadata
and rejected until their protocol has been identified. No key material is logged.
"""

import argparse
import asyncio
import json
import signal
import time
from uuid import UUID

from ftms56.avahi import Publisher, SERVICE
from ftms56.protocol import (
    Packet, Decoder, ProtocolError, bluetooth_uuid, DISCOVER, CHARACTERISTICS,
    READ, WRITE, SUBSCRIBE, UNSUPPORTED, NO_SERVICE, NO_CHARACTERISTIC,
    Z_ASYNC, Z_RX, Z_TX,
)

FC82 = bluetooth_uuid(0xFC82)
INFO = bluetooth_uuid(0x180A)
BATTERY = bluetooth_uuid(0x180F)
BATTERY_VALUE = bluetooth_uuid(0x2A19)
VALUES = {
    bluetooth_uuid(0x2A24): b"KICKR BIKE PRO",
    bluetooth_uuid(0x2A25): b"244700181",
    bluetooth_uuid(0x2A29): b"ftms56",
    bluetooth_uuid(0x2A26): b"experimental-probe",
    BATTERY_VALUE: b"\x64",
}
SERVICES = {
    FC82: {Z_RX: 2, Z_ASYNC: 4, Z_TX: 5},
    INFO: {u: 1 for u in VALUES if u != BATTERY_VALUE},
    BATTERY: {BATTERY_VALUE: 5},
}


def record(event, **fields):
    print(json.dumps(dict(time=time.time(), event=event, **fields)), flush=True)


def respond(p):
    if p.code or p.op not in range(1, 6):
        return p.reply(b"", code=UNSUPPORTED)
    if p.op == DISCOVER:
        if p.body:
            raise ProtocolError("Nonempty discovery")
        return p.reply(b"".join(SERVICES))
    uuid = p.uuid
    if p.op in (CHARACTERISTICS, READ) and len(p.body) != 16:
        raise ProtocolError("Invalid read/discovery length")
    if p.op == CHARACTERISTICS:
        chars = SERVICES.get(uuid)
        if chars is None:
            return p.reply(code=NO_SERVICE)
        return p.reply(uuid + b"".join(u + bytes([f]) for u, f in chars.items()))
    flags = next((chars[uuid] for chars in SERVICES.values() if uuid in chars), None)
    if flags is None:
        return p.reply(code=NO_CHARACTERISTIC)
    if p.op == READ:
        if uuid in VALUES:
            return p.reply(uuid + VALUES[uuid])
        return p.reply(uuid) if flags & 1 else p.reply(code=UNSUPPORTED)
    if p.op == SUBSCRIBE:
        if p.value not in (b"\x00", b"\x01"):
            raise ProtocolError("Invalid subscription")
        return p.reply() if flags & 4 else p.reply(code=UNSUPPORTED)
    # Deliberately do not pretend a handshake or control operation succeeded.
    return p.reply(code=UNSUPPORTED)


async def run(args):
    peers = set()

    async def accept(reader, writer):
        if len(peers) >= 8:
            writer.close()
            return
        peers.add(writer)
        peer = str(writer.get_extra_info("peername"))
        record("connected", peer=peer)
        decoder = Decoder()
        partial_since = None
        try:
            while True:
                timeout = max(.01, 5 - (time.monotonic() - partial_since)) if partial_since else 120
                data = await asyncio.wait_for(reader.read(65536), timeout)
                if not data:
                    break
                packets = decoder.feed(data)
                if decoder.buffer:
                    if partial_since is None or packets:
                        partial_since = time.monotonic()
                else:
                    partial_since = None
                for p in packets:
                    fields = dict(peer=peer, op=p.op, seq=p.seq, bytes=len(p.body))
                    if len(p.body) >= 16:
                        fields['uuid'] = str(UUID(bytes=p.uuid))
                    if p.op == WRITE and len(p.body) >= 16:
                        fields['value_length'] = len(p.value)
                        if p.value.startswith(b'RideOn'):
                            # Only the public protocol header, never trailing keys.
                            fields['rideon_header'] = p.value[:8].hex()
                    reply = respond(p)
                    record("request", **fields, reply_code=reply.code)
                    writer.write(reply.encode())
                await asyncio.wait_for(writer.drain(), 5)
        except (OSError, ValueError, asyncio.TimeoutError) as exc:
            record("peer_error", peer=peer, error=type(exc).__name__)
        finally:
            peers.discard(writer)
            writer.close()
            record("disconnected", peer=peer)

    publisher = Publisher('KICKR BIKE PRO 0056', SERVICE, args.port, [
        'ble-service-uuids=FC82', 'mac-address=50-50-25-6C-66-9C',
        'serial-number=244700181',
    ])
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    server = await asyncio.start_server(accept, args.bind, args.port)
    record('listening', port=args.port, name='KICKR BIKE PRO 0056', mode='discovery-only')
    try:
        async with server:
            while not stop.is_set():
                error = publisher.tick(time.monotonic())
                if error:
                    record('advertisement_error', error=error)
                try:
                    await asyncio.wait_for(stop.wait(), .25)
                except asyncio.TimeoutError:
                    pass
    finally:
        for writer in peers:
            writer.close()
        await asyncio.to_thread(publisher.close)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=36875)
    parser.add_argument('--bind', default='0.0.0.0')
    asyncio.run(run(parser.parse_args()))
