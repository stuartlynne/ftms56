import argparse
import ipaddress
import logging
import os
from pathlib import Path
import signal
import sys
import threading


def default_state_dir():
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ftms56-coach"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "ftms56-coach"


def main(argv=None):
    parser = argparse.ArgumentParser(description="ftms56 coach: identity and client roster management")
    parser.add_argument("--state-dir", type=Path, default=default_state_dir())
    parser.add_argument("--bind", default="127.0.0.1", help="loopback IPv4 address (LAN authentication is not implemented yet)")
    parser.add_argument("--port", type=int, default=36868)
    parser.add_argument("--directory", default="https://ftms.wimsey.co")
    parser.add_argument("--public-origin", action="append", default=[],
                        help="trusted external HTTPS origin served by a reverse proxy; repeat for multiple origins")
    parser.add_argument("--registration-token-file", type=Path,
                        help="coach registration credential, NOT a Cloudflare API token")
    args = parser.parse_args(argv)
    try:
        loopback = ipaddress.IPv4Address(args.bind).is_loopback
    except ipaddress.AddressValueError:
        parser.error("Bind address must be a loopback IPv4 address")
    if not loopback:
        parser.error("Management currently binds only to loopback; use an SSH tunnel for remote access")
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        from .directory import Directory
        from .server import CoachServer
        from .store import Store

        store = Store(args.state_dir)
        token_file = args.registration_token_file or store.state_dir / "registration-token"
        directory = Directory(args.directory, token_file)
        existing = store.snapshot()["coach"]
        if existing and existing["directory"] != directory.url:
            raise ValueError("Use a separate state directory for a different coach directory service")
        server = CoachServer((args.bind, args.port), store, directory, args.public_origin)
    except ImportError:
        print("Install the coach dependencies: python -m pip install '.[coach]'", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"ftms56-coach: {exc}", file=sys.stderr)
        return 1

    def stop(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, stop)
    logging.info("Coach management at http://%s:%s; state: %s", args.bind, args.port, store.state_dir)
    server.link.start()
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.link.stop.set()
        server.link.join(timeout=3)
        server.server_close()
    return 0
