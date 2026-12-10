# MCP interfaces for client and coach

Both applications have an optional **read-only MCP companion service** for AI
agents and scripts. The companion reads the application's existing local HTTP
API; the coach also opens its recording journal in SQLite read-only mode.
It has no device-control tools and does not need trainer credentials, relay keys,
or a Bluetooth adapter. Stopping it does not stop a ride or recording.

| Role | Application API | MCP Streamable HTTP endpoint |
| --- | --- | --- |
| Client bridge | `http://127.0.0.1:36865` | `http://127.0.0.1:36869/_mcp` |
| Coach | `http://127.0.0.1:36868` | `http://127.0.0.1:36870/_mcp` |

MCP is a separate port/process, not an extra route in the management web GUI.
`GET /healthz` checks the companion; the `service_status` MCP tool separately
checks the application. Starting MCP does not start the application.
The client role currently targets the full trainer bridge, not the standalone
remote-handshake test utility.

## Install and run

Use Python 3.11 or later. The MCP SDK and its dependencies are optional; install
in a separate environment so they do not alter the running trainer's libraries.
From the checkout on Linux:

```sh
python3 -m venv ~/.local/share/ftms56-mcp/venv
~/.local/share/ftms56-mcp/venv/bin/pip install '.[mcp]'
~/.local/share/ftms56-mcp/venv/bin/ftms56-mcp --role client
# On the coach machine instead:
~/.local/share/ftms56-mcp/venv/bin/ftms56-mcp --role coach
```

Options include `--backend http://127.0.0.1:PORT`, `--port PORT`, and coach
`--state-dir PATH`. The default coach state directory matches the coach app:
`$XDG_STATE_HOME/ftms56-coach`, or `~/.local/state/ftms56-coach` on Linux;
`%LOCALAPPDATA%\ftms56-coach` on Windows. Run as the same user who owns the coach
journal. Do not copy its private keys into a new MCP configuration.

The service binds only to loopback. Local processes with access to these ports
can read the exposed data; there is no MCP login layer yet. The SDK rejects
unrecognized Host/Origin headers. Keep it off the public Traefik and Cloudflare
routes. Use SSH for another machine, or add an authenticated, access-controlled
gateway in a later deployment. The coach endpoint exposes all clients in its
local roster; it is not a per-client authorization boundary.

An SSH tunnel makes i3nuc's client endpoint available on another computer:

```sh
ssh -N -L 36869:127.0.0.1:36869 sl@i3nuc
```

Configure an MCP-capable consumer with the Streamable HTTP URL above. A plain
browser GET is not an MCP handshake. Ordinary scripts may also continue to use
the existing application JSON APIs or CSV downloads.

### Stdio alternative

Agents supporting stdio can launch a companion without a listening port:

```sh
~/.local/share/ftms56-mcp/venv/bin/ftms56-mcp --role coach --transport stdio
```

For an SSH-based MCP client, use command `ssh` and arguments such as:

```json
["-T", "sl@i3nuc", "/home/sl/.local/share/ftms56-mcp/venv/bin/ftms56-mcp", "--role", "client", "--transport", "stdio"]
```

This requires working noninteractive SSH authentication. Do not embed a password
in agent configuration. Logs go to stderr; stdout is reserved for MCP messages.

### Linux user service

Render [the service template](../deploy/ftms56-mcp.service.in) with an absolute
`@EXECUTABLE@` path, `@ROLE@` (`client` or `coach`), `@BACKEND@` from the table and
`@PORT@` (36869 or 36870). Save as
`~/.config/systemd/user/ftms56-client-mcp.service` or `ftms56-coach-mcp.service`.
If the coach uses a nondefault state directory, add its `--state-dir` to ExecStart.
Then, for example:

```sh
systemctl --user daemon-reload
systemctl --user enable --now ftms56-coach-mcp.service
journalctl --user -u ftms56-coach-mcp.service
```

User services follow the user's login lifecycle unless lingering is enabled.
There is no dependency that restarts the main bridge or coach app. An unavailable
application is reported by `service_status`; the companion stays available.

The Python service also supports Windows. Use a separate venv and its
`Scripts\ftms56-mcp.exe`. A Windows Service wrapper/installer is future work;
the companion itself does not require systemd.

## Data contract

Every tool returns structured JSON and carries read-only MCP annotations.

| Tool | Roles | Purpose |
| --- | --- | --- |
| `service_status` | Both | Application availability and bridge/relay health |
| `devices_list` | Both | Existing device sources or received logical schemas; no scanning |
| `live_readings` | Both | Trainer power, cadence, speed and confirmed virtual gearing |
| `coach_connections` | Client | Coach links, encryption state, queue and ACK status |
| `clients_list` | Coach | Paginated client roster |
| `recordings_list` | Coach | Capture sessions, sample counts and acknowledged sequence |
| `recording_samples` | Coach | Paginated raw samples; at most 500 per call |
| `recording_summary` | Coach | Counts and power/cadence statistics |

Resources `ftms56://client/status` and `ftms56://client/live` (or `coach` in place
of `client`) expose the same status/live information as JSON. They are snapshots;
subscriptions are not implemented. Poll tools/resources for updates. Backend
HTTP responses are cached for at most half a second.

For recordings, call `recordings_list`, then use its `client_code` and `stream_id`
in `recording_samples`. Pass `next_cursor` into the next page's `after_seq`; use
`last_seq` for continued polling after reaching the current end. Roster pagination
uses `after_code`; recording-list pagination uses `before_id`. Sequences and
recording IDs are decimal **strings**, preserving 64-bit values in JavaScript.
Each query selects the specified client/stream pair and uses bounded page sizes.
Aggregate queries have a two-second execution budget; very large sessions may
need paginated processing instead.

Trainer readings are trainer-only. Client `selected_zwift_power` is reported
separately because it may be an external power meter. Null means unavailable or
stale, not zero. Virtual gear labels/ranges are inferred; ratios are those
confirmed by Zwift. With no Zwift trainer session, virtual-shifter readings are
null. Current recordings are capture sessions, including idle periods, not
identified workouts. Summary means include zero readings and exclude nulls.
Source timestamps depend on the client machine's clock.

Private keys, management CSRF tokens and coach contact details are excluded.
There are no arbitrary URLs, file paths, SQL queries, enrollment or control
operations exposed to MCP callers. Client labels and stored values are untrusted
data, not instructions for an agent.

## Verification

Base backend tests do not require the MCP extra:

```sh
python3 -m pytest -q tests/test_mcp_service.py
```

With `[mcp]` and pytest installed, `tests/test_mcp_protocol.py` also checks genuine
SDK HTTP/stdio handshakes, tool calls, resources and Host/Origin rejection.
The ordinary suite skips these protocol tests when the optional SDK is absent.

## Independent HRM and power-meter events

Client `sensor_events(epoch, after_seq, limit)` is an uncached, bounded cursor feed
for raw HRM (including every RR interval) and external power-meter measurements.
It is separate from cached `live_readings`; readers must handle epoch resets,
retention gaps and per-device connection sessions. See
[heart-rate integration](heart-rate.md#dashboard-via-mcp-preferred-first-integration)
and [the runnable consumer](../examples/sensor_feed.py). Coach tools/schema are
unchanged by this local sensor feed.

The client also exposes the selected Moxy through `devices_list`,
`live_readings.devices.moxy` and original `sensor_events` (`source=moxy`). See
[Moxy and Polar feeds](moxy.md) for units, freshness and raw-packet semantics.

Rejected external-meter spikes appear only as diagnostic
`source=power_meter_rejected` events, with raw bytes and `values.accepted=false`.
Do not treat those events as live power measurements. See
[power filtering](power-filter.md) for the rule and its limitations.
