# ftms56 remote bridge for live coaching

**Design handoff for Codex · 8 December 2026 · Proposed protocol v1**

## 1. Goal and boundaries

Extend ftms56 so an athlete’s local training application and a coach’s offsite training application can use the same physical training devices simultaneously. The athlete continues riding as usual. The coach sees each athlete’s devices as a distinct group while coaching over Zoom. The existing coaching software handles immediate archiving, live display and later review.

**First milestone:** demonstrate that one simulated device can feed the existing local output and a remote ftms56 instance simultaneously. Disconnecting or slowing the remote side must have no effect on the local session. Then demonstrate two athletes with identical device models connected to one coach.

This is a design brief, not a description of verified repository internals. Inspect the repository before choosing modules, dependencies or formats. Hostnames, API paths, timing values and message fields below are proposals. No domain registration or deployment is assumed.

### Decisions to preserve

- Keep ftms56 as the bridge. Reuse its existing device handling and virtual-device outputs. Preserve the local virtual KICKR 6 behaviour and local control.
- Support an FTMS trainer, separate power meter, HRM, Moxy and VO2 Master as device support becomes available. Adding remote transport should not require implementing every sensor first.
- Many coaches can operate simultaneously. Each coach can receive many athletes on one persistent WebSocket. Each athlete can save several coach relationships and select one per live session in v1.
- Both ends initiate outbound secure WebSockets on TCP 443. Use Cloudflare Workers and Durable Objects. No Linode dependency, inbound listener at either site, port forwarding, VPN or DNS entry per coach.
- Keep the same two-code experience when moving a coach between relays or Cloudflare accounts. Generate both codes in the app.
- The first release forwards measurements and device state. Keep trainer writes, resistance, ERG and other physical control local. Zoom remains independent.
- Keep archives and analysis in the existing training software. Do not build a cloud telemetry database or a second coaching dashboard.

## 2. Where the extension fits

```mermaid
flowchart TD
    D[Physical devices] --> A[Athlete ftms56]
    A --> L[Local training app]
    L -->|Local control| A
    A -->|Independent subscriber| X[Remote export]
    X -->|WSS| R[Coach Durable Object]
    B[Other athlete exports] -->|WSS| R
    R -->|One multiplexed WSS| I[Coach ftms56 import]
    I --> V[Existing virtual device outputs]
    V --> C[Coach software and archive]
```

The arrows show measurement flow. Both WebSockets also carry admission and session messages in the reverse direction.

**Repository work first.** Trace one real measurement from acquisition through the bridge to a local subscriber. Find the existing representation of device identity, capabilities, connection state, timestamps, notifications and writes. Identify where a second subscriber can attach without taking ownership of the physical device. On the receiving side, find the matching source interface that can supply the existing output path. Record the actual modules and test fixtures in the implementation plan.

Prefer the highest-fidelity existing event representation that the receiving bridge can consume. If that representation is GATT-oriented, carry service and characteristic identifiers, instance identifiers where needed, and original value bytes. If ftms56 already has a transport-neutral device event format, reuse it. Avoid a second decoder per sensor. Verify how multiple virtual devices are advertised and distinguished by the coach’s actual software before committing to a particular BLE or network emulation strategy.

| Component | Responsibility |
|---|---|
| Athlete export, Windows or macOS | Subscribe locally, enumerate shared devices, timestamp and batch events, manage coach selection and stop sharing |
| Coach import, Windows or Linux | Maintain the coach connection, authorize clients locally, separate streams and expose remote sources to ftms56 |
| Directory | Reserve coach codes, bind each to an owner and resolve it to the current relay |
| Relay Worker | Validate route and protocol, dispatch WebSocket upgrades by canonical coach code |
| One Durable Object per coach | Authenticate the coach, manage pending and admitted sockets, multiplex messages, enforce isolation and limits |

The coach service can run unattended. A persistent connection indicates availability. It must not automatically start sharing from an athlete’s computer. Show the selected coach and sharing status, with a clear Stop action.

## 3. Identity, invitations and local state

### Code generation

Use eight characters selected uniformly from a 32-symbol alphabet. Omit `0`, `1`, `I` and `O`. Display as `K7WM-3X9P` and store as `K7WM3X9P`. Accept ASCII lowercase, spaces and hyphens on input. Reject other characters and incorrect lengths. Preserve leading characters. Do not offer user-selected codes.

```python
import secrets

ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

def new_code() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(8))

def normalize_code(value: str) -> str:
    if not value.isascii():
        raise ValueError("Expected an ASCII code")
    code = value.replace("-", "").replace(" ", "").upper()
    if len(code) != 8 or any(c not in ALPHABET for c in code):
        raise ValueError("Invalid code")
    return code
```

| Value | Scope | Lifetime and use |
|---|---|---|
| Coach code | Global within a directory | Public routing identifier. Reserve atomically before distribution. On conflict regenerate and retry. |
| Client code | One coach | Private invitation generated offline by that coach. Check uniqueness locally. Proposed use is one successful pairing with an expiry. |
| Coach identity key | Coach installation or restored backup | Proves ownership. A public coach code alone cannot grant the coach role. |
| Relationship ID and client key | One athlete–coach pairing | Persistent authorization after pairing. Allow revocation without changing coach code or other pairings. |
| Connection ID | One live connection within a coach session | Assigned by the relay. Never trust an athlete-supplied routing ID. |

There are `32^8 = 2^40 = 1,099,511,627,776` possibilities per namespace. With M coaches and n clients per coach, the approximate expected number of collisions before retries is `[M(M−1) + M·n(n−1)] / (2·32^8)`. For 1,000 coaches with 100 clients each, this is about a 0.000045% chance of a coach collision and a 0.00045% chance of any within-coach client collision. The same client code under two different coaches is valid. Collision resistance and authentication strength are separate questions.

### Persistent records

- **Coach:** own code, private identity key in OS-protected storage, local roster mapping relationship IDs to labels, authorized public keys, pending invitations and revocation state. Keep an encrypted, restorable backup of the key and roster.
- **Athlete:** local coach label, directory, coach code, expected coach public key, relationship ID and protected credential for each coach. A single saved relationship can be preselected.
- **Directory:** unique coach code, owner public key or key reference, enabled flag, relay address and routing revision. Enforce ownership on changes. Reserve codes transactionally across deployments, never by an uncoordinated check followed by a write.
- **Relay:** trusted coach registration or a verifiable directory assertion, current coach connection and temporary per-socket state. No central athlete roster required. Avoid storing athlete names, invitation secrets or sensor payloads.

**Security proposal for review:** keep the two codes as the user-facing setup, then replace the client secret with a device credential. Use short-lived, single-use invitations, rate limits and an atomic claim so two simultaneous enrollments cannot both succeed. Use a reviewed authentication protocol and library. Do not build a custom cipher or use the code directly as an encryption key. If the relay must be unable to read pairing secrets or measurements, use an authenticated end-to-end channel between the applications. WSS alone terminates at Cloudflare. Decide and document the trust model before transmitting real athlete data. Never put secrets in URLs, logs or analytics.

## 4. Discovery and matching

Both applications know one configurable HTTPS directory address. A lookup returns the same relay for both roles. It is independent of the location of either user.

```http
GET /v1/resolve/K7WM3X9P HTTP/1.1
Host: directory.ftms56.com
```

```json
{
  "coach_code": "K7WM3X9P",
  "relay": "wss://relay01.ftms56.com",
  "protocol_versions": [1],
  "routing_revision": 7,
  "ttl_seconds": 3600
}
```

Use a trusted HTTPS directory, validate the returned scheme and destination, and authenticate the expected coach. Support an explicit relay override for development and private deployments. A cached route is a hint. Re-resolve on expiry, a move response or repeated connection failure. Never silently accept a changed coach identity.

| Role | Proposed WebSocket upgrade path on the resolved relay |
|---|---|
| Coach | `/v1/coach/K7WM3X9P` |
| Athlete | `/v1/client/K7WM3X9P` |

The Worker parses and validates the path, canonicalizes the code, checks that the coach belongs on this relay, and dispatches **both roles to the same object**. The role is a request for access. Authenticate it separately.

```javascript
// Inside the Worker's fetch handler, after validation and route checks.
const room = env.COACHES.getByName(coachCode)
return room.fetch(request)
```

The key is the coach code alone. Including the role, athlete ID or client code in this key would separate connections that must meet. Named objects are scoped to the deployed namespace. The same name in a different deployment does not share sockets or state. A directory lookup prevents the two sides from choosing different deployments.

### First pairing and subsequent rides

```mermaid
sequenceDiagram
    participant A as Athlete
    participant D as Directory
    participant R as Coach relay
    participant C as Coach
    C->>D: Reserve or resolve coach code
    D-->>C: Relay address
    C->>R: Connect and prove ownership
    C-->>A: Give both codes privately
    A->>D: Resolve coach code
    D-->>A: Same relay address
    A->>R: Open pending client connection
    R->>C: Pending connection ID
    A->>R: Pairing exchange for coach
    R->>C: Relay pairing exchange
    C-->>R: Coach proof and pairing response
    R-->>A: Verify coach and save pairing
    C->>R: Admit connection ID
    R-->>A: Ready
    A->>R: Device inventory and events
    R->>C: Events tagged with connection ID
```

1. The coach creates the endpoint once. Authenticate coach registration and reconnects. Allow only one authenticated primary coach connection per code in v1. A failed login must never evict the current coach.
2. The coach generates an invitation for a particular athlete. The athlete enters the two codes once and saves a local label. The coach app checks the invitation against its local roster and authorizes the relationship.
3. Until admission, the relay allows only bounded handshake traffic for that pending connection. Reject telemetry, peer-to-peer forwarding and coach-only operations. Expire abandoned attempts.
4. On later rides the athlete selects a saved coach and starts sharing. Verify possession of the stored credentials with fresh session authentication. No code re-entry is required.
5. The coach associates the new connection ID with the authenticated relationship. Send a fresh inventory and current state before live updates. The coach may revoke one relationship and disconnect its active stream immediately.
6. If the coach is offline, return an unavailable status with bounded retry. If the coach disconnects, close dependent athlete streams and require fresh admission on reconnect. Never transfer an old admission to a replacement socket.

## 5. Proposed wire contract

Use a versioned envelope and a replaceable transport adapter. Start with JSON for inspection and tests. Binary WebSocket messages can carry the same data model later. Preserve original notification values and acquisition times. Define units and encoding for any normalized measurements. Examples below describe logical messages, before any end-to-end encryption.

| Message family | Direction | Contract |
|---|---|---|
| `hello`, `challenge`, `proof` | Both directions | Negotiate version, capabilities and authenticated role. Reject unsupported versions explicitly. |
| `pending`, `admit`, `reject` | Relay and coach | Bind a decision to a pending connection and current coach session. Only the authenticated coach can approve. |
| `inventory`, `device_state` | Athlete to coach | Complete snapshot on admission followed by changes, including sensor disconnects and removals |
| `samples` | Athlete to coach | Ordered batch of original events with sequence and source time |
| `status`, `error`, `close` | Both directions | Distinguish offline, expired, revoked, busy, moved, unsupported and transport failure where safe to disclose |

Example forwarded notification batch. The relay supplies `connection_id` on the coach-facing connection. The inner message belongs to the athlete. The characteristic identifiers are illustrative and the bytes are an example heart-rate measurement.

```json
{
  "connection_id": "c27",
  "message": {
    "v": 1,
    "type": "samples",
    "stream_id": "ride-71",
    "seq": 184,
    "events": [
      {
        "device_id": "hrm-1",
        "service": "180D",
        "characteristic": "2A37",
        "source_ms": 45750,
        "value_b64": "AI4="
      }
    ]
  }
}
```

- Use a stable identity such as `(relationship_id, device_id)` for virtual device mapping. A display name, BLE address, UUID or temporary connection ID alone is insufficient. Two athletes can both have `hrm-1`. A single athlete may have two Moxy sensors.
- Distinguish trainer power from power-meter power. Preserve individual devices, independent sample rates and repeated values. Keep the existing bridge’s selection rules for local outputs.
- Define `source_ms` as elapsed monotonic milliseconds since the source stream began. Send a UTC start anchor in the inventory if wall-clock alignment is needed. Use the receiver’s clock for arrival and staleness. Never subtract unrelated machine monotonic clocks.
- Increment `seq` per batch within a stream. Keep the stream ID across a transient reconnect if the same acquisition session continues. Start a new ID when the source clock or sequence resets. Detect duplicates and gaps.
- Keep athlete traffic isolated. The relay directs telemetry only to the authenticated coach and returns targeted protocol messages only to their intended socket. Reject remote trainer writes at both the protocol and local bridge boundaries.
- Negotiate payload and batch limits. Validate schema and size before allocation or forwarding. Tag socket roles and preserve connection metadata across Durable Object hibernation. Do not depend on an in-memory map surviving eviction.

## 6. Failure behaviour and data integrity

| Condition | Expected behaviour |
|---|---|
| No Internet, relay outage or account quota reached | Local training continues. Show remote status, back off with jitter and retry without a tight loop. |
| Coach not connected | Return unavailable. Keep the saved relationship. Never upload telemetry into an unattended queue. |
| Slow coach or WAN stall | Bound queues per athlete by time and bytes. Keep fresh state for live display, account for dropped batches and mark archive gaps. Do not silently discard device lifecycle changes. |
| One sensor vanishes | Mark it unavailable, clear stale readings and continue other devices. Send inventory changes when it returns. |
| Coach or athlete reconnects | Reauthenticate, allocate a fresh connection ID and refresh inventory. Discard old-session messages. Avoid duplicate virtual devices. |
| Revoked or invalid credentials | Stop retries that require operator action. Let the athlete remove or replace that pairing. |
| Relay migration | Reject new joins on the old route once drained. Refresh discovery and authenticate to the new relay with the same identities. |

The coaching software archives what reaches it. Reliable WebSocket delivery during a healthy connection does not guarantee a gap-free archive across outages. Confirm whether historical timestamps can be imported before offering backfill. If required later, design a separate bounded local spool with acknowledgements and deduplication. Never replay old measurements through a live simulated sensor as if they were current.

## 7. Deployment, scaling and cost

### Initial installation

Use one Cloudflare account and one relay Worker with a named Durable Object binding, e.g. `COACHES`. Use a SQLite-backed Durable Object class for Workers Free compatibility. The directory and relay can initially share a deployment, with separate logical interfaces. The directory can return a fixed relay for every registered coach. Keep the registry authoritative for ownership. A directory lookup alone does not authorize a WebSocket.

Keep relay code, configuration templates, protocol fixtures and deployment instructions under version control. Use Wrangler for local testing and deployment. Separate development and production namespaces and credentials. Use WebSocket hibernation for idle coaches and verify that socket attachments restore correctly. Collect counts, latency, dropped batches, reconnects and quota usage without logging credentials or physiological data.

### Moving a coach without changing the apps

1. Provision the same relay code and protocol on the destination. Register the existing coach public key or configure verification of the directory’s assertion.
2. Test with a synthetic coach. Schedule the move between rides where possible. Live sockets cannot be transferred to the new object.
3. Drain the old route, publish the new endpoint and increment the routing revision. Have the old endpoint signal a move so cached clients refresh promptly.
4. Reconnect the coach, then athletes. Verify the same relationships and virtual device mappings. Disable the obsolete route. Retain a rollback path using a new directory revision.

A club or coach can operate its own account and relay deployment. One shared deployment consumes the host account’s quotas. Creating additional Workers in that account does not create independent free allowances. Keep the directory stable, and keep the relay protocol portable to other WSS hosts.

### Capacity model

Planning figures from Cloudflare documentation reviewed 8 December 2026. Recheck pricing and measure actual usage before rollout. Assume one consolidated inbound batch per athlete every 250 ms and one outgoing message to the coach per batch. **Four batches per second across all devices** is the assumption. Sending every BLE notification separately changes the economics.

| Item | Planning value |
|---|---|
| Incoming messages per athlete-hour | 4 × 3,600 = 14,400 |
| Durable Object request equivalents | 14,400 / 20 = 720 per athlete-hour under the published billing ratio |
| Example class | 10 athletes × 2 hours = 288,000 inbound messages and 14,400 request equivalents |
| Workers Free, Durable Objects | 100,000 requests and 13,000 GB-s daily across the account |
| Duration if continuously active | 0.128 GB × 3,600 = 460.8 GB-s per coach-hour, shared by that coach’s sockets |
| Workers Paid | US$5/month minimum, including 1 million DO requests and 400,000 GB-s per month |
| Paid DO overages | US$0.15 per million requests and US$12.50 per million GB-s, subject to billing increments |

Cloudflare counts outgoing WebSocket messages at zero DO request cost. Connection upgrades, control messages and other operations add overhead. The 20:1 factor applies to request billing, while analytics show raw messages. The arithmetic gives about 139 athlete-hours/day by request budget alone and 28.2 continuously active coach-hours/day by duration alone. These are separate estimates, not a service guarantee. Free quotas have a hard cutoff and reset at 00:00 UTC. Test enforcement and hibernation under realistic traffic and leave headroom. Avoid writing each measurement to Durable Object storage.

For a large group, load-test the busiest single coach. Cloudflare documents a soft limit of 1,000 requests per second per object. Do not multiply a throughput limit by the billing discount. Measure event handling, queue depth, end-to-end delay and the coach’s ability to represent many devices. More coaches naturally use separate objects.

### Why a relay

STUN discovers an external UDP mapping. Direct UDP would also require rendezvous, connectivity checks, NAT traversal, authentication, encryption and a fallback for networks that block the path. For the estimated traffic, an outbound WSS relay is the simpler starting point. Keep a transport interface for future alternatives. No direct UDP, WireGuard, Tailscale or TURN implementation is planned for v1.

## 8. Implementation sequence and acceptance tests

1. **Inspect and isolate.** Document the existing acquisition, fan-out, virtual device and control paths. Build an in-process loopback using existing test devices. Assert local output and trainer writes are unchanged with export enabled, disabled and stalled.
2. **Prove remote device fidelity.** Connect two ftms56 instances through a local test relay with synthetic events. Compare source and imported notifications, timestamps, inventory and disconnects. Prove that the coach’s software can distinguish two athletes with identical devices and archive both correctly.
3. **Add discovery and matching.** Implement the directory contract, atomic code reservation, shared relay dispatch and per-connection routing. Test two coaches concurrently, each with two athletes. Reuse a client code across coaches. Force duplicate coach and same-roster client codes and verify regeneration.
4. **Complete authentication.** Test invalid, expired, replayed and concurrently claimed invitations, unauthorized coach replacement, identity mismatch on migration, forged connection IDs, client-to-client traffic, revocation and remote control attempts. Verify logs contain no secrets or samples.
5. **Exercise recovery and deployment.** Simulate a stalled coach, lost Wi-Fi, relay restart, hibernation, coach offline, sensor reconnect, outdated route and incompatible protocol. Migrate a coach to a second namespace without re-pairing. Load-test 10 synthetic athletes at 4 Hz for an hour and compare measured usage with the model.
6. **Pilot with real equipment.** Verify Windows/macOS athlete and Windows/Linux coach combinations as available. Record which combinations were tested. Confirm archive fidelity, consent and stop-sharing behaviour before expanding the pilot.

### Questions for the ftms56 implementation session

- Which existing source and output interfaces best preserve device behaviour? Can multiple virtual device groups coexist on each coach platform, and how does the target software bind them to athletes?
- Does the coaching archive require every original notification, or does it sample current values? Can it accept timestamped backfill? This determines buffering and loss policy.
- Which maintained authentication and encryption libraries fit the actual endpoints? Decide the relay trust boundary, enrollment expiry, key recovery and whether unattended admission is appropriate.
- Which domain, repository layout and deployment account should be used? Keep them configurable. Verify the directory and relay contracts locally before provisioning production infrastructure.

**Definition of done for the first end-to-end pilot:** a paired athlete selects a coach and starts sharing. The coach’s existing software receives and archives the correct devices. A second athlete joins without collisions. Either can leave independently. Removing network access or stopping the coach service leaves both local training sessions functional.

## References

- [Cloudflare Durable Object namespaces and getByName](https://developers.cloudflare.com/durable-objects/api/namespace/)
- [Worker bindings and deployment](https://developers.cloudflare.com/durable-objects/get-started/)
- [WebSocket hibernation and attachments](https://developers.cloudflare.com/durable-objects/best-practices/websockets/)
- [Durable Object socket tags and state](https://developers.cloudflare.com/durable-objects/api/state/)
- [Durable Object limits](https://developers.cloudflare.com/durable-objects/platform/limits/), [pricing](https://developers.cloudflare.com/durable-objects/platform/pricing/) and [Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/)
- [Python secrets](https://docs.python.org/3/library/secrets.html) and [OWASP WebSocket security guidance](https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html)
- [WebSocket protocol, RFC 6455](https://www.rfc-editor.org/rfc/rfc6455) and [STUN, RFC 8489](https://www.rfc-editor.org/rfc/rfc8489)
