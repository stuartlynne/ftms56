"""Bounded live experiment: supplement Avahi with complete per-device packets.

Run on the bridge host. Avahi remains authoritative and keeps its normal
announcements; this does not withdraw services or restart any connections.
Only existing DIRCON records for the explicitly supplied IPv4 address and
interface are repeated. No extra Python packages required.
"""

import argparse
import ipaddress
import json
import re
import shlex
import socket
import struct
import subprocess
import time

SERVICE = '_wahoo-fitness-tnp._tcp'


def unescape(value):
    return re.sub(r'\\(\d{3})', lambda m: chr(int(m[1])), value)


def name(labels):
    encoded = [label.encode('utf-8') for label in labels]
    if any(not x or len(x) > 63 for x in encoded):
        raise ValueError('Invalid DNS label')
    result = b''.join(bytes([len(x)]) + x for x in encoded) + b'\0'
    if len(result) > 255:
        raise ValueError('DNS name too long')
    return result


def announcement(row):
    service = name([*SERVICE.split('.'), 'local'])
    instance = name([row['name'], *SERVICE.split('.'), 'local'])
    host = name(row['host'].rstrip('.').split('.'))
    txt = [x.encode('utf-8') for x in row['txt']]
    if any(len(x) > 255 for x in txt):
        raise ValueError('TXT string too long')
    # No cache-flush: do not evict Avahi's other address records. Keep the
    # original values, and use a short lifetime for this bounded experiment.
    def rr(owner, kind, value):
        return owner + struct.pack('!HHIH', kind, 1, 120, len(value)) + value
    result = struct.pack('!6H', 0, 0x8400, 0, 4, 0, 0)
    result += rr(service, 12, instance)
    result += rr(instance, 33, struct.pack('!HHH', 0, 0, row['port']) + host)
    result += rr(instance, 16, b''.join(bytes([len(x)]) + x for x in txt))
    result += rr(host, 1, ipaddress.IPv4Address(row['address']).packed)
    if len(result) > 900:
        raise ValueError('Single device exceeds experiment packet budget')
    return result


def discover(address, interface):
    proc = subprocess.run(['avahi-browse', '-rtp', SERVICE], capture_output=True,
                          text=True, timeout=5, check=True)
    rows = {}
    for line in proc.stdout.splitlines():
        fields = line.split(';', 9)
        if len(fields) != 10:
            continue
        mark, iface, family, instance, service, domain, host, addr, port, txt = fields
        if (mark, iface, family, service, domain, addr) != (
                '=', interface, 'IPv4', SERVICE, 'local', address):
            continue
        row = dict(name=unescape(instance), host=unescape(host), address=addr,
                   port=int(port), txt=shlex.split(txt))
        rows[row['name']] = row
    return list(rows.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--address', required=True)
    parser.add_argument('--interface', required=True)
    parser.add_argument('--duration', type=float, default=600)
    parser.add_argument('--interval', type=float, default=5)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    ipaddress.IPv4Address(args.address)
    if not 1 <= args.interval <= 60 or not 1 <= args.duration <= 1800:
        parser.error('Use interval 1..60 and duration 1..1800 seconds')
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(('', 5353))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                        socket.inet_aton(args.address))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        deadline = time.monotonic() + args.duration
        while time.monotonic() < deadline:
            # Refresh before every round: never keep announcing a stopped
            # endpoint from a snapshot taken at the beginning of the test.
            rows = discover(args.address, args.interface)
            for row in rows:
                payload = announcement(row)
                print(json.dumps(dict(name=row['name'], port=row['port'],
                                      bytes=len(payload), dry_run=args.dry_run)), flush=True)
                if not args.dry_run:
                    sock.sendto(payload, ('224.0.0.251', 5353))
                    time.sleep(.05)
            if args.dry_run:
                return
            time.sleep(min(args.interval, max(0, deadline - time.monotonic())))


if __name__ == '__main__':
    main()
