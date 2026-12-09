"""Exercise registration ownership against a local Wrangler instance."""
import base64
import json
import os
import secrets
import sys
import urllib.error
import urllib.request

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787"
token = os.environ["COACH_REGISTRATION_TOKEN"]
code = f"{secrets.randbelow(100_000_000):08d}"


def identity(key):
    public = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    signed = key.sign(f"ftms56:register:v1\n{code}\n{public}".encode())
    return {"coach_code": code, "public_key": public, "signature": base64.b64encode(signed).decode()}


def request(path, body=None, auth=False):
    headers = {"Content-Type": "application/json", "User-Agent": "ftms56-directory-test/0.1"}
    if auth:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=headers)
    try:
        response = urllib.request.urlopen(req, timeout=10)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        return response.status, json.load(response)


payload = identity(Ed25519PrivateKey.generate())
route = "/v1/coaches/register"
assert request(route, payload)[0] == 401
assert request(route, {**payload, "signature": base64.b64encode(bytes(64)).decode()}, True)[0] == 403
assert request(route, {"padding": "x" * 2200}, True)[0] == 413
assert request(route, payload, True)[0] == 201
assert request(route, payload, True)[0] == 200
assert request(route, identity(Ed25519PrivateKey.generate()), True)[0] == 409
status, resolved = request("/v1/resolve/" + code)
assert status == 200
assert resolved["coach_public_key"] == payload["public_key"]
assert resolved["relay_ready"] is True
assert request(route)[0] == 405
print("PASS: registration token, owner signature, size limit, reservation, idempotent retry, collision and public resolution.")
