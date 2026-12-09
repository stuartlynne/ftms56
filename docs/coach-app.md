# Initial ftms56 coach app

Implemented 8 December 2026. This implements management and idle connection testing from the
[remote coaching plan](../ftms56-remote-bridge-implementation-plan.md), separate
from the trainer bridge and its local GUI.

## Run from the checkout

```sh
# In a virtual environment, if dependencies are not already installed:
python -m pip install '.[coach]'
python -m ftms56.coach
```

Open **http://localhost:36868**. The bridge GUI normally uses 36865; the intervening
ports 36866 and 36867 are already trainer TCP listeners. The coach defaults to
loopback so it can run locally without exposing unauthenticated management to the
LAN. Use an SSH tunnel for remote management until authenticated LAN access is
implemented. The GUI includes Host/Origin validation and CSRF protection.

For an existing HTTPS reverse proxy, explicitly allow its public origin:

```sh
python -m ftms56.coach --public-origin https://ftms_coach.wimsey.dev
```

Traefik should keep `passHostHeader = true` and forward to
`http://127.0.0.1:36868`. The configured origin allows that external Host and its
HTTPS Origin on management POSTs; CSRF tokens are still required. Arbitrary
`X-Forwarded-Host`/`X-Forwarded-Proto` headers do not establish trust. Repeat
`--public-origin` for additional deliberate aliases. Include the argument in
the service's ExecStart when installing it. This is host/origin configuration,
not a login mechanism; access policy remains with the existing reverse proxy.

The development instance now runs with `https://ftms_coach.wimsey.dev` allowed.
Verified through Traefik with curl certificate verification enabled: HTML,
state API and an HTTPS Origin/CSRF management POST. Python's SSL hostname check
rejects this underscore-containing hostname against the wildcard certificate,
although curl accepts it; a hyphenated hostname is preferable for new aliases.

The installed entry point is `ftms56-coach`. It does not start BLE, Avahi, trainer
discovery or a Play proxy. The coach and remote-client extras use `cryptography` for identities/signatures and
`websockets` for persistent connections. HTTP management and SQLite use the standard library.

For another independent coach instance:

```sh
python -m ftms56.coach --port 36869 --state-dir ~/.local/state/ftms56-coach-b
```

Each instance needs its own state directory and registration credential file.
Run only one process against each state directory. Once registered, identities
are tied to their configured directory URL; choose a different state directory
when testing against a different directory deployment.

## What works now

- Generate an eight-digit coach code, create a persistent Ed25519 identity and
  atomically reserve the code in the Cloudflare directory.
- Retry after connectivity failure using the same identity/code. A previously
  successful registration with a lost response is idempotent. If another identity
  owns the proposed code, generate another code and retry.
- Add named clients and allocate unique eight-digit codes within this coach.
- Disable/re-enable roster entries while retaining their identities and history.
- Retain identity, roster and receive checkpoints across app restarts.
- Show stream checkpoints if the local journal has data.

## Coach contact details

The **Your coach code** box includes **Coach Name**, **Email** and optional **Phone**.
Choose **Save coach details** to persist them locally. Name and a valid email are
required; the phone field may be empty. Generating a code in the GUI first saves
these details. Existing registered codes and client pairings are preserved when
contact details change. Profile fields are not sent to the Cloudflare directory
or in the current heartbeat protocol.

## Client setup and live connection test

The roster displays one combined **`coach_code-client_code`**, preserving leading
zeros, with a **⧉ copy button**. Send that entire string to the athlete. In the
ftms56 bridge GUI, expand **Remote coach connections**, paste it into the single
field, and choose **Connect**. Install the optional dependencies with
`python -m pip install '.[remote]'` before using this feature.

One client can save up to 16 coach/client pairs and independently connect or
disconnect each. Each pair has its own device identity, worker and pinned coach
identity. Losing one coach does not interrupt the others or the trainer bridge.
Settings live beside the bridge configuration as `<config-stem>-coaches.json`,
or in the standard ftms56 state directory when no configuration path is supplied.

For a standalone test, including Windows with Python 3.11 or later:

```sh
python -m pip install '.[remote]'
python -m ftms56.remote_client
# Installed command: ftms56-remote-client
```

Open **http://localhost:36865**. Use `--port 36869` if another app uses 36865.
This uses the same page and connection manager as the bridge, without starting
trainer, BLE or mDNS services. The standalone connection test has no measurement
source; real telemetry comes from the integrated trainer bridge. When installing a supplied wheel instead of a
checkout, use `python -m pip install "ftms56-0.1.0-py3-none-any.whl[remote]"`.
Use a separate `--state-file PATH` for independent test installations. On Windows,
the default is `%LOCALAPPDATA%\ftms56\coaches.json`; on Linux,
`~/.local/state/ftms56/coaches.json` (respecting `XDG_STATE_HOME`).

On first connection, the coach sees **Approval needed**. Choose **Approve** once
to bind that roster entry to the device's public key. Subsequent connections are
automatic. Codes are identifiers, not bearer passwords. **Reset pairing** clears
the device binding for deliberate replacement; **Disable** immediately closes
that client's session and rejects reconnections until enabled again. A coach
identity change is blocked at the client rather than silently trusted.

Both GUIs show **OK** only after receiving a valid signed response to their own
heartbeat. Heartbeats run every **5 seconds** in this idle test. A missing response
expires OK within **20 seconds**; a socket closure clears it immediately. The coach
also shows its separate relay connection status. Both sides retry automatically,
with delay increasing from 1 to 15 seconds. No coach connection is needed for the
trainer bridge to continue operating. A new unapproved socket expires after two
minutes and the client retries; pending approval is not reported as OK.

### Trainer data and recording

The next milestone is now implemented: [encrypted trainer data](remote-trainer-data.md),
with 1 Hz FTMS measurements, a logical vshifters device, a bounded client disk queue,
durable replay/acknowledgements, live display and CSV downloads. That document
specifies source fields, freshness, encryption and recording limits. FIT export
and explicit workout boundaries remain later work.

## Planned coach administration

Before wider distribution, [ftms_manage](coach-administration-plan.md) will create
and control coach codes, approve installations and pause/resume/delete access.
The coach app will ask for an assigned code instead of generating one. This is
planned work; the current development registration flow remains in place.

## Coach registration credential

The directory currently restricts new coach registration with a separate
`COACH_REGISTRATION_TOKEN` Worker secret. The coach reads its matching value from
`<state-dir>/registration-token`, or `--registration-token-file PATH`. This is
only a development provisioning credential; it is not the Cloudflare deployment
API token, a coach code, or an athlete credential. Do not broadly distribute this
shared provisioning credential. Per-install enrollment grants can replace it
before public distribution.

Registration requires both that credential and proof of possession of the
proposed Ed25519 identity. The signature covers:

```text
ftms56:register:v1\n<coach_code>\n<base64_public_key>
```

The literal `\n` above represents newline bytes. The request is an HTTPS POST to
`/v1/coaches/register`; the signature/public key use standard base64. A registered
code cannot be overwritten with another key. Public GET `/v1/resolve/<code>`
returns the pinned public identity, relay URL and current protocol capability.
This registration signature is not the future telemetry encryption protocol.

The current development instance on whiskey uses:

- GUI: `http://localhost:36868`
- State: `~/.local/state/ftms56-coach`
- Database: `coach.sqlite3`
- Runtime log and PID: `coach.log`, `coach.pid`
- Directory: `https://ftms.wimsey.co`

The state directory is restricted to the user; the SQLite file contains private
identity material. Keep protected backups. For a consistent online backup use
SQLite's backup API; do not copy just the database while WAL writes are active.
Windows ACLs and credential-store integration need platform validation later.

## Offline delivery and receive checkpoint contract

Use the established sequence/acknowledgement model. The implemented local journal
uses the positive range of a **signed 64-bit integer**, `1..9223372036854775807`,
which fits SQLite directly. Wire sequence numbers are **decimal strings**, avoiding
JavaScript rounding above `2^53-1`. Zero is the initial checkpoint, not a data event.
The counter is per acquisition stream and is persisted by the future client spool.

The durable identity of a record is:

```text
(authenticated client, stream UUID, sequence)
```

A stream is bound to a workout UUID. Workout lifecycle and transport connections
are separate: reconnecting does not create a new workout or reset the counter.
If a restarted/reinstalled client cannot preserve its sequence/clock state, it
uses a new stream UUID. Reusing an existing stream with a different workout is
rejected. Each selected coach has an independent checkpoint in the client spool.

1. Client declares its stream/workout and the first authorized sequence. Normally
   this is 1; a coach added mid-workout can explicitly start at a later sequence.
2. Coach returns the **highest contiguous durably committed sequence**. If it has
   1, 2 and 4, it returns 2, not 4. The checkpoint initially equals `first_seq - 1`;
   this represents the subscription start, not receipt of earlier data.
3. Client starts replay at `checkpoint + 1`. Coach deduplicates identical events.
   A different payload for an existing sequence rejects and rolls back that batch.
4. Commit the events and updated checkpoint in one SQLite transaction with
   `synchronous=FULL`; only then return the acknowledgement. A lost acknowledgement
   causes harmless replay. A full disk must never produce a success acknowledgement.
5. Fresh events may arrive while a gap remains. Store them, but do not advance the
   contiguous checkpoint until the missing data arrives.

The journal API implements these rules and has restart, gap, rollback, duplicate,
isolation and large-number tests. The encrypted telemetry/replay protocol now uses this API; connection heartbeats
alone do not advance receive checkpoints.

The client, not Cloudflare, retains a bounded backlog while the coach is offline.
Bound its disk use and record permanent gaps if retention limits evict data. That
future protocol needs an explicit authenticated gap declaration, or a missing
event would stall the contiguous acknowledgement forever. Do not advance a
checkpoint simply because a client cannot resend. Track completed ranges/gaps
in addition to the simple contiguous cursor when implementing that extension.
Historical replay must feed archives without appearing as current live readings.

## Service packaging

For now run from the checkout in the foreground or as a detached user process.
The development process was started without installing or enabling a service.
`deploy/ftms56-coach.service.in` is a template for a future Linux **user** service:

- Render the absolute executable and state-directory paths, and select a GUI port.
- Install under `~/.config/systemd/user/`, reload, then enable/start when requested.
- Keep the coach independent of `ftms56.service`; restarting one must not restart
  the other. Retain its state directory through application upgrades.
- Automatic startup without login may require user lingering; that remains an
  explicit deployment choice, not an installer side effect.

The Python application avoids Linux-specific BLE/service dependencies and has
orderly signal shutdown. On Windows, the default state path is
`%LOCALAPPDATA%\ftms56-coach`. Windows execution, service account storage and ACLs
are untested. A future Windows service needs an SCM-compatible wrapper/adapter,
an explicit persistent state path and stop handling; a console script alone is
not a Windows service. No kernel driver is required for this management app.

## Validation

- 451 Python tests passed. Coach profile HTTP checks also verified required fields,
  optional phone, persistence and preservation of the registered identity/roster.
- TypeScript checking and Wrangler packaging passed.
- Local relay integration verified authorization, signature rejection, message
  size limits, atomic reservation, idempotent retries, collisions and resolution.
- Live Cloudflare registration and public-key resolution passed through the coach
  HTTP management API; demo client creation and disable/enable passed.
- Inline GUI JavaScript passes Node syntax checking.
- The built wheel includes the coach command, Python modules and HTML asset.
- The running development app shut down cleanly and retained its registered
  identity, roster and checkpoints after restart.
- Browser visual/interaction validation was blocked: the browser connector
  reported that the installed desktop app needs an update to attach. HTTP checks
  do not establish visual rendering or browser interaction correctness.

### Connection milestone validation (8 December 2026)

- Local Wrangler integration: one client connected to two coaches, manual first
  approval, signed peer heartbeats, wrong-owner rejection, coach offline isolation,
  automatic reconnect, roster disable/re-enable and client restart persistence.
- Live Cloudflare relay and whiskey coach: first approval, OK on both ends across
  several heartbeat intervals, disconnect and automatic reconnection passed.
- Demo/user roster entries were left unpaired; the automated live-test entry was
  disabled and its temporary device binding cleared afterward.
- No running trainer bridge was restarted for those checks. Windows runtime and
  browser interaction still require the user's test; SSH to Vulcan rejected the
  available keys.

## Agent and script access

The optional [MCP companion](mcp.md) exposes read-only live data and paginated
recordings on `http://127.0.0.1:36870/_mcp`, or over stdio. It runs independently
of the coach receiver; its installation does not restart the receiver.
