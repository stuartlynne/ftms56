"""Signed connection/heartbeat control messages. No workout telemetry yet."""
import base64
import json
import re
import urllib.request

from .coach.directory import NoRedirect, validate_url

INTERVAL = 5.0
STALE = 20.0


def split_code(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{8}-[0-9]{8}", value.strip()):
        raise ValueError("Paste the full coach/client code: 12345678-87654321")
    return tuple(value.strip().split("-"))


def new_identity():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    key = Ed25519PrivateKey.generate()
    return {"private_key": base64.b64encode(key.private_bytes(serialization.Encoding.Raw,
                serialization.PrivateFormat.Raw, serialization.NoEncryption())).decode(),
            "public_key": base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,
                serialization.PublicFormat.Raw)).decode()}


def sign(private, data):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if isinstance(private, str):
        private = base64.b64decode(private, validate=True)
    return base64.b64encode(Ed25519PrivateKey.from_private_bytes(private).sign(data)).decode()


def canonical(body):
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def signed(private, body):
    return {"body": body, "signature": sign(private, canonical(body))}


def verified(public, message, session):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature
    try:
        body = message["body"]
        if not isinstance(body, dict):
            raise ValueError("Invalid peer message")
        Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True)).verify(
            base64.b64decode(message["signature"], validate=True), canonical(body))
        if body.get("session") != session or body.get("type") not in ("welcome", "ping", "pong", "data-key", "encrypted"):
            raise ValueError("Unexpected signed control message")
        if body["type"] in ("ping", "pong") and (not isinstance(body.get("nonce"), str) or not 1 <= len(body["nonce"]) <= 64):
            raise ValueError("Invalid heartbeat nonce")
        return body
    except (KeyError, TypeError, InvalidSignature) as exc:
        raise ValueError("Invalid peer signature") from exc


def resolve(directory, code):
    directory = validate_url(directory)
    req = urllib.request.Request(directory + "/v1/resolve/" + code,
                                 headers={"User-Agent": "ftms56-remote/0.1"})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=10) as response:
        result = json.loads(response.read(8192))
    if result.get("coach_code") != code or not isinstance(result.get("coach_public_key"), str):
        raise ValueError("Invalid directory response")
    # Initial deployment routes both roles to this same trusted directory origin.
    # Do not follow an arbitrary relay URL from a response with credentials.
    expected = directory.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    if result.get("relay") != expected:
        raise ValueError("Relay migration requires explicit support")
    return result


def send(ws, message):
    ws.send(json.dumps(message, separators=(",", ":")))


def authenticate(ws, role, coach_code, identity, client_code=""):
    challenge = json.loads(ws.recv(timeout=10))
    if challenge.get("type") != "challenge" or challenge.get("role") != role:
        raise ValueError("Unexpected relay challenge")
    session, nonce = challenge["connection_id"], challenge["nonce"]
    text = f"ftms56:socket:v1\n{role}\n{coach_code}\n{session}\n{nonce}\n{client_code}\n{identity['public_key']}"
    send(ws, {"type": "auth", "public_key": identity["public_key"], "client_code": client_code,
              "signature": sign(identity["private_key"], text.encode())})
    response = json.loads(ws.recv(timeout=10))
    if response.get("type") not in ("ready", "waiting"):
        raise ValueError(response.get("error", "Relay authentication failed"))
    return session


def connect(url):
    from websockets.sync.client import connect as ws_connect
    return ws_connect(url, user_agent_header="ftms56-remote/0.1", open_timeout=10,
                      close_timeout=2, ping_interval=10, ping_timeout=10,
                      max_size=16384, max_queue=16, compression=None, proxy=None)
