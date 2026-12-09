"""Optional protocol tests: run with the project's [mcp] extra installed."""

import asyncio
import importlib.metadata
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

try:
    if int(importlib.metadata.version("mcp").split(".")[0]) < 2:
        pytest.skip("MCP 2 extra not installed", allow_module_level=True)
except importlib.metadata.PackageNotFoundError:
    pytest.skip("MCP extra not installed", allow_module_level=True)

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]


def args(role, state_dir):
    return [
        "-m",
        "ftms56.mcp_service",
        "--role",
        role,
        "--backend",
        "http://127.0.0.1:1",
        "--state-dir",
        str(state_dir),
    ]


@pytest.fixture
def http_server(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with (tmp_path / "server.log").open("w+") as log:
        process = subprocess.Popen(
            [sys.executable, *args("coach", tmp_path), "--port", str(port)],
            cwd=ROOT,
            stdout=log,
            stderr=log,
        )
        origin = f"http://127.0.0.1:{port}"
        try:
            for _ in range(100):
                if process.poll() is not None:
                    log.seek(0)
                    pytest.fail(log.read())
                try:
                    with urllib.request.urlopen(
                        origin + "/healthz", timeout=0.2
                    ) as response:
                        assert json.load(response)["read_only"] is True
                    break
                except (OSError, urllib.error.URLError):
                    time.sleep(0.05)
            else:
                pytest.fail("MCP did not start")
            yield origin
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def test_http_handshake_tools_resources_and_bounds(http_server):
    async def run():
        async with streamable_http_client(http_server + "/_mcp") as (reader, writer):
            async with ClientSession(reader, writer) as session:
                assert (await session.initialize()).server_info.name == "ftms56-coach"
                tools = (await session.list_tools()).tools
                assert {t.name for t in tools} == {
                    "service_status",
                    "devices_list",
                    "live_readings",
                    "clients_list",
                    "recordings_list",
                    "recording_samples",
                    "recording_summary",
                }
                assert all(
                    t.annotations.read_only_hint and not t.annotations.destructive_hint
                    for t in tools
                )
                result = await session.call_tool("service_status", {})
                assert (
                    not result.is_error
                    and result.structured_content["backend_available"] is False
                )
                assert (
                    await session.call_tool(
                        "recording_samples",
                        {
                            "client_code": "../../secret",
                            "stream_id": "invalid",
                            "limit": 100000,
                        },
                    )
                ).is_error
                assert (await session.call_tool("delete_client", {})).is_error
                resources = (await session.list_resources()).resources
                assert len(resources) == 2
                resource = await session.read_resource("ftms56://coach/status")
                assert json.loads(resource.contents[0].text)["read_only"] is True

    asyncio.run(run())


@pytest.mark.parametrize(
    "header", [{"Host": "untrusted.example"}, {"Origin": "https://untrusted.example"}]
)
def test_http_rejects_foreign_host_and_origin(http_server, header):
    request = urllib.request.Request(
        http_server + "/_mcp",
        data=b"{}",
        headers=dict(header, **{"Content-Type": "application/json"}),
    )
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=2)
    assert error.value.code in (403, 421)


def test_client_stdio_handshake(tmp_path):
    async def run():
        parameters = StdioServerParameters(
            command=sys.executable,
            args=args("client", tmp_path) + ["--transport", "stdio"],
            cwd=str(ROOT),
        )
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                assert (await session.initialize()).server_info.name == "ftms56-client"
                assert {t.name for t in (await session.list_tools()).tools} == {
                    "service_status",
                    "devices_list",
                    "live_readings",
                    "coach_connections",
                    "sensor_events",
                }
                assert (
                    await session.call_tool("service_status", {})
                ).structured_content["read_only"] is True

    asyncio.run(run())


def test_client_sensor_events_over_actual_mcp_and_http(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    from urllib.parse import parse_qs, urlsplit
    from ftms56.sensor_events import SensorEvents
    from ftms56.protocol import HEART_DATA
    from ftms56.heart_rate import heart_rate
    import statistics

    events = SensorEvents()

    class API(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            if "limit" in query:
                query["limit"] = int(query["limit"])
            raw = json.dumps(events.read(**query)).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    api = ThreadingHTTPServer(("127.0.0.1", 0), API)
    thread = Thread(target=api.serve_forever, daemon=True)
    thread.start()

    async def run():
        parameters = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "ftms56.mcp_service",
                "--role",
                "client",
                "--backend",
                f"http://127.0.0.1:{api.server_port}",
                "--transport",
                "stdio",
            ],
            cwd=str(ROOT),
        )
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                previous = (
                    await session.call_tool("sensor_events", {})
                ).structured_content
                latencies = []
                for n in range(30):
                    raw = b"\x16\x80\x01\x04\xff\x03"
                    start = time.monotonic()
                    events.append(
                        "hrm",
                        "test-strap",
                        "test-session",
                        HEART_DATA,
                        raw,
                        heart_rate(raw),
                        start,
                    )
                    result = await session.call_tool(
                        "sensor_events",
                        dict(epoch=previous["epoch"], after_seq=previous["last_seq"]),
                    )
                    assert not result.is_error
                    current = result.structured_content
                    assert len(current["events"]) == 1
                    assert current["events"][0]["values"]["rr_ticks"] == [1025, 1023]
                    assert current["events"][0]["seq"] == str(n + 1)
                    assert not current["reset"] and not current["dropped"]
                    latencies.append((time.monotonic() - start) * 1000)
                    previous = current
                # No snapshot cache delay or redelivery on the next call.
                assert not (
                    await session.call_tool(
                        "sensor_events",
                        dict(epoch=previous["epoch"], after_seq=previous["last_seq"]),
                    )
                ).structured_content["events"]
                assert (
                    await session.call_tool("sensor_events", dict(limit=999999))
                ).is_error
                print(
                    f"Synthetic local HTTP+MCP/stdIO delivery: median {statistics.median(latencies):.2f} ms, max {max(latencies):.2f} ms"
                )

    try:
        asyncio.run(run())
    finally:
        api.shutdown()
        api.server_close()
        thread.join()
