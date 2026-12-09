import json
import threading
import urllib.error
import urllib.request
import uuid

import pytest

from ftms56.coach.directory import Directory, DirectoryError, validate_url
from ftms56.coach.server import CoachServer, public_origin
from ftms56.coach.store import MAX_SEQUENCE, Store, sequence


def event(n, watts=250):
    return {"seq": str(n), "payload": {"power_w": watts}}


@pytest.fixture
def journal(tmp_path):
    store = Store(tmp_path / "coach")
    client = store.add_client("Test rider")
    workout, stream = str(uuid.uuid4()), str(uuid.uuid4())
    store.begin_stream(client, workout, stream)
    return store, client, workout, stream


def test_checkpoint_survives_restart_and_lost_ack(journal):
    store, client, workout, stream = journal
    assert store.receive(client, stream, [event(1), event(2)]) == "2"
    restored = Store(store.state_dir)
    assert restored.begin_stream(client, workout, stream) == "2"
    assert restored.receive(client, stream, [event(1), event(2), event(3)]) == "3"
    assert restored.snapshot()["streams"][0]["event_count"] == 3


def test_gap_does_not_advance_checkpoint_and_late_fill_does(journal):
    store, client, _, stream = journal
    assert store.receive(client, stream, [event(1), event(3), event(4)]) == "1"
    assert store.receive(client, stream, [event(2)]) == "4"


def test_conflicting_replay_rolls_back_whole_batch(journal):
    store, client, _, stream = journal
    store.receive(client, stream, [event(1)])
    with pytest.raises(ValueError, match="Conflicting"):
        store.receive(client, stream, [event(2), event(1, 999)])
    snapshot = store.snapshot()["streams"][0]
    assert snapshot["ack_seq"] == "1"
    assert snapshot["event_count"] == 1


def test_client_and_stream_namespaces_are_independent(journal):
    store, client, workout, stream = journal
    another = store.add_client("Same-model bike")
    store.begin_stream(another, workout, stream)
    assert store.receive(client, stream, [event(1)]) == "1"
    assert store.receive(another, stream, [event(1, 600)]) == "1"
    with pytest.raises(ValueError, match="conflict"):
        store.begin_stream(client, str(uuid.uuid4()), stream)
    store.set_active(client, False)
    with pytest.raises(ValueError, match="disabled"):
        store.receive(client, stream, [event(2)])
    assert store.receive(another, stream, [event(2)]) == "2"


def test_late_subscription_and_large_sequences_are_exact(tmp_path):
    store = Store(tmp_path)
    client = store.add_client("Late joining coach")
    stream, workout = str(uuid.uuid4()), str(uuid.uuid4())
    first = (1 << 53) + 11
    assert store.begin_stream(client, workout, stream, str(first)) == str(first - 1)
    assert store.receive(client, stream, [event(first + 1)]) == str(first - 1)
    assert store.receive(client, stream, [event(first)]) == str(first + 1)
    with pytest.raises(ValueError, match="precedes"):
        store.receive(client, stream, [event(1)])
    assert sequence(str(MAX_SEQUENCE)) == MAX_SEQUENCE


@pytest.mark.parametrize("value", [1, True, "-1", "0", "01", "1.0", str(MAX_SEQUENCE + 1), "9" * 100])
def test_bad_sequences_are_rejected(value):
    with pytest.raises(ValueError):
        sequence(value)


def test_code_collision_retry_and_name_validation(tmp_path, monkeypatch):
    store = Store(tmp_path)
    choices = iter(["00000001", "00000001", "00000002"])
    monkeypatch.setattr("ftms56.coach.store.new_code", lambda: next(choices))
    assert store.add_client(" One ") == "00000001"
    assert store.add_client("Two") == "00000002"
    assert store.snapshot()["clients"][0]["name"] == "One"
    for value in (None, " ", "x" * 101):
        with pytest.raises(ValueError):
            store.add_client(value)


def test_identity_persists_and_public_snapshot_has_no_secret(tmp_path):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    import base64

    store = Store(tmp_path)
    payload = store.registration_payload("https://ftms.wimsey.co")
    Ed25519PublicKey.from_public_bytes(base64.b64decode(payload["public_key"])).verify(
        base64.b64decode(payload["signature"]),
        f"ftms56:register:v1\n{payload['coach_code']}\n{payload['public_key']}".encode())
    assert Store(tmp_path).registration_payload("https://ftms.wimsey.co") == payload
    assert "private_key" not in json.dumps(store.snapshot())
    store.registered()
    store.registration_collision()
    assert store.snapshot()["coach"]["code"] == payload["coach_code"]
    with pytest.raises(ValueError, match="another directory"):
        store.identity("https://example.com")


@pytest.mark.parametrize("url", ["http://example.com", "https://u:p@example.com", "https://example.com/path", "https://example.com?a=1"])
def test_directory_rejects_unsafe_url(url):
    with pytest.raises(ValueError):
        validate_url(url)


@pytest.fixture
def web(tmp_path):
    store = Store(tmp_path)
    directory = Directory("https://ftms.wimsey.co", None)
    server = CoachServer(("127.0.0.1", 0), store, directory, ["https://coach.example", "https://coach.example:8443"])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, "http://127.0.0.1:" + str(server.server_port)
    server.shutdown()
    server.server_close()
    thread.join()


def request(base, path, body=None, headers=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers=headers or {})
    try:
        response = urllib.request.urlopen(req, timeout=3)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, response.read()


def test_gui_api_csrf_host_and_roster(web):
    server, base = web
    status, body = request(base, "/api/state")
    assert status == 200
    state = json.loads(body)
    assert state["receiver_ready"]
    headers = {"Content-Type": "application/json", "X-Coach-CSRF": state["csrf"]}
    assert request(base, "/api/clients", {"name": "A"})[0] == 403
    assert request(base, "/api/clients", {"name": "A"}, dict(headers, Origin="https://evil.example"))[0] == 403
    assert request(base, "/api/state", headers={"Host": "evil.example"})[0] == 403
    status, body = request(base, "/api/clients", {"name": "<script>alert(1)</script>"}, headers)
    assert status == 201
    code = json.loads(body)["client_code"]
    assert len(code) == 8
    assert request(base, "/api/clients/active", {"code": code, "active": False}, headers)[0] == 200
    assert not server.store.snapshot()["clients"][0]["active"]
    assert request(base, "/api/coach/register", {}, headers)[0] == 502
    assert request(base, "/api/receive", {}, headers)[0] == 404


def test_bad_payload_and_nonfinite_values_leave_checkpoint_unchanged(journal):
    store, client, _, stream = journal
    with pytest.raises(ValueError):
        store.receive(client, stream, [event(1, float("nan"))])
    with pytest.raises(ValueError):
        store.receive(client, stream, [event(1), {"seq": "2", "payload": "bad"}])
    assert store.snapshot()["streams"][0]["ack_seq"] == "0"


def test_https_proxy_host_and_origin_with_csrf(web):
    server, base = web
    status, body = request(base, "/api/state", headers={"Host": "coach.example"})
    assert status == 200
    headers = {"Host": "coach.example", "Origin": "https://coach.example",
               "Content-Type": "application/json", "X-Coach-CSRF": json.loads(body)["csrf"]}
    assert request(base, "/api/clients", {"name": "Proxy client"}, headers)[0] == 201
    for origin in ("http://coach.example", "https://evil.example", base):
        assert request(base, "/api/clients", {"name": "Rejected"}, dict(headers, Origin=origin))[0] == 403
    assert request(base, "/api/clients", {"name": "Missing CSRF"},
                   {k:v for k,v in headers.items() if k != "X-Coach-CSRF"})[0] == 403
    forwarded = {"Host": "evil.example", "X-Forwarded-Host": "coach.example", "X-Forwarded-Proto": "https"}
    assert request(base, "/api/state", headers=forwarded)[0] == 403
    assert request(base, "/api/state", headers={"Host": "COACH.EXAMPLE:443"})[0] == 200
    headers.update(Host="coach.example:8443", Origin="https://coach.example:8443")
    assert request(base, "/api/clients", {"name": "Other port"}, headers)[0] == 201


@pytest.mark.parametrize("value", ["http://coach.example", "https://a:b@coach.example", "https://coach.example/path",
                                  "https://coach.example?x=1", "https://coach.example#x", "https://coach.example:bad",
                                  "https://coach.example:65536", "https://coach. example"])
def test_public_origin_rejects_ambiguous_or_unsafe_values(value):
    with pytest.raises(ValueError):
        public_origin(value)


def test_public_origin_normalizes_case_port_and_trailing_slash():
    assert public_origin("https://Coach.Example:443/") == "https://coach.example"
