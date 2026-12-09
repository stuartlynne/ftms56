"""Read-only boundary and data semantics for the optional MCP companions."""

import json
import sqlite3
import uuid

import pytest

from ftms56.mcp_service import Backend, integer_string, loopback_url, main


@pytest.fixture
def archive(tmp_path):
    stream = str(uuid.uuid4())
    with sqlite3.connect(tmp_path / "coach.sqlite3") as db:
        db.executescript("""
            CREATE TABLE clients(code TEXT PRIMARY KEY,name TEXT,active INTEGER,created_at TEXT);
            CREATE TABLE streams(client_code TEXT,stream_id TEXT,workout_id TEXT,first_seq INTEGER,ack_seq INTEGER);
            CREATE TABLE events(client_code TEXT,stream_id TEXT,seq INTEGER,payload TEXT,
                PRIMARY KEY(client_code,stream_id,seq));
            CREATE TABLE coach(private_key TEXT);
            INSERT INTO coach VALUES ('must-not-appear');
            INSERT INTO clients VALUES ('11111111','Rider A',1,'2026-01-01'),('22222222','Rider B',1,'2026-01-02');
        """)
        for code in ("11111111", "22222222"):
            db.execute(
                "INSERT INTO streams VALUES (?,?,?,?,?)", (code, stream, stream, 1, 3)
            )
            for seq, power in enumerate((0, 200, None), 1):
                payload = {
                    "schema": 1,
                    "time": f"2026-01-01T00:00:0{seq}Z",
                    "secret": "must-not-appear",
                    "devices": {
                        "ftms": {"power_w": power, "cadence_rpm": None, "speed_mps": 0},
                        "vshifters": {"gear": None},
                    },
                }
                db.execute(
                    "INSERT INTO events VALUES (?,?,?,?)",
                    (code, stream, seq, json.dumps(payload)),
                )
    return Backend("coach", "http://127.0.0.1:36868", tmp_path), stream


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:36868",
        "http://example.org:36868",
        "http://127.0.0.1",
        "http://user:secret@127.0.0.1:36868",
        "http://127.0.0.1:36868/other",
        "http://127.0.0.1:36868/?query=1",
        "http://127.0.0.1:36868/#fragment",
    ],
)
def test_backend_cannot_point_outside_application(url):
    with pytest.raises(ValueError):
        loopback_url(url)


def test_explicit_zero_port_rejected():
    with pytest.raises(SystemExit):
        main(["--role", "client", "--port", "0"])


def test_pages_and_client_isolation(archive):
    backend, stream = archive
    page = backend.clients(limit=1)
    assert page["clients"][0]["code"] == "11111111"
    assert (
        backend.clients(after_code=page["next_cursor"])["clients"][0]["code"]
        == "22222222"
    )
    page = backend.recordings(limit=1)
    assert page["recordings"][0]["client_code"] == "22222222"
    assert (
        backend.recordings(before_id=page["next_cursor"])["recordings"][0][
            "client_code"
        ]
        == "11111111"
    )
    assert len(backend.recordings(code="11111111")["recordings"]) == 1
    page = backend.samples("11111111", stream, limit=2)
    assert [p["seq"] for p in page["samples"]] == ["1", "2"]
    page = backend.samples("11111111", stream, after_seq=page["next_cursor"])
    assert page["last_seq"] == "3" and page["next_cursor"] is None
    assert backend.samples("11111111", stream, after_seq="3")["samples"] == []
    assert "must-not-appear" not in json.dumps(page)
    with pytest.raises(ValueError, match="Unknown"):
        backend.samples("33333333", stream)
    with pytest.raises(ValueError, match="Unknown"):
        backend.summary("33333333", stream)


def test_summary_includes_zero_excludes_null(archive):
    backend, stream = archive
    result = backend.summary("11111111", stream)
    assert result["samples"] == 3 and result["power_samples"] == 2
    assert result["mean_power_w"] == 100 and result["max_power_w"] == 200
    assert result["mean_cadence_rpm"] is None


def test_sequence_64_bit_precision(archive):
    backend, stream = archive
    large = (1 << 63) - 1
    with sqlite3.connect(backend.database) as db:
        db.execute(
            "INSERT INTO events VALUES (?,?,?,?)", ("11111111", stream, large, "{}")
        )
    result = backend.samples("11111111", stream, after_seq=str(large - 1))
    assert result["last_seq"] == str(large)
    with pytest.raises(ValueError):
        integer_string(str(large + 1))


@pytest.mark.parametrize("limit", [0, -1, 501, True, "10"])
def test_sample_limit_cannot_be_bypassed(archive, limit):
    backend, stream = archive
    with pytest.raises(ValueError):
        backend.samples("11111111", stream, limit=limit)


def test_database_is_read_only_and_missing_database_not_created(archive, tmp_path):
    backend, _ = archive
    with backend.db() as db:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("DELETE FROM clients")
    missing = Backend("coach", "http://127.0.0.1:36868", tmp_path / "missing")
    with pytest.raises(sqlite3.OperationalError):
        missing.clients()
    assert not missing.database.exists()


def test_client_actual_trainer_power_and_stale_readings():
    backend = Backend("client", "http://127.0.0.1:36865")
    state = {
        "ready": True,
        "active_profile": None,
        "clients": 0,
        "ratio": 3.2,
        "telemetry": {
            "cadence": 90,
            "cadence_updated_age_s": 0.1,
            "speed_mps": 8,
            "speed_updated_age_s": 4,
        },
        "power_sources": {
            "trainer": {"power": 200, "connected": True, "age_s": 0.1},
            "active": "meter",
            "power": 210,
            "fallback": False,
        },
        "private_key": "must-not-appear",
    }
    backend.get = lambda path: state
    result = backend.live()
    assert result["devices"]["ftms"] == {
        "power_w": 200,
        "cadence_rpm": 90,
        "speed_mps": None,
    }
    assert result["selected_zwift_power"]["power"] == 210
    assert result["devices"]["vshifters"]["ratio"] is None
    state.update(
        active_profile="kickr6",
        clients=1,
        gear=8,
        gearing={"gear_label": "8", "preset": "mixed"},
    )
    assert backend.live()["devices"]["vshifters"]["ratio"] == 3.2
    state["power_sources"]["trainer"]["connected"] = False
    assert backend.live()["devices"]["ftms"]["power_w"] is None
    assert "must-not-appear" not in json.dumps(backend.status())


def test_offline_status_is_readable():
    backend = Backend("client", "http://127.0.0.1:36865")

    def unavailable(path):
        raise RuntimeError("offline")

    backend.get = unavailable
    assert backend.status()["backend_available"] is False


def test_sensor_events_validates_and_bypasses_snapshot_cache():
    backend = Backend("client", "http://127.0.0.1:36865")
    requests = []
    backend.get = lambda path, **kwargs: requests.append((path, kwargs)) or {
        "events": []
    }
    epoch = str(uuid.uuid4())
    backend.sensor_events(epoch, "9007199254740993", 10)
    assert requests == [
        (
            f"/api/sensor-events?after=9007199254740993&limit=10&epoch={epoch}",
            {"cache": False},
        )
    ]
    for args in [(None, "-1", 10), (None, "0", 513), ("evil&after=0", "0", 10)]:
        with pytest.raises(ValueError):
            backend.sensor_events(*args)
    with pytest.raises(ValueError):
        Backend("coach", "http://127.0.0.1:36868").sensor_events()


def test_raw_meter_and_hrm_do_not_use_selected_trainer_fallback():
    backend = Backend("client", "http://127.0.0.1:36865")
    state = dict(
        ready=True,
        telemetry={},
        power_sources=dict(
            trainer={},
            active="trainer",
            power=300,
            meter=dict(power=320, cadence=90, age_s=0.1, connected=True),
        ),
        heart_rate=dict(
            reading=dict(
                bpm=150, age_s=0.1, last_measurement=dict(contact=True, rr_ticks=[900])
            )
        ),
    )
    backend.get = lambda path: state
    devices = backend.live()["devices"]
    assert devices["power_meter"]["power_w"] == 320
    assert devices["hrm"]["bpm"] == 150 and "rr_ticks" not in devices["hrm"]
    state["power_sources"]["meter"]["connected"] = False
    assert backend.live()["devices"]["power_meter"]["power_w"] is None
    assert backend.live()["selected_zwift_power"]["power"] == 300
