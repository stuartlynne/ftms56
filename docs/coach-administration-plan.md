# Coach administration and controlled enrollment

8 December 2026 — planned; not implemented or deployed.

This extends the [remote coaching implementation plan](../ftms56-remote-bridge-implementation-plan.md).
The initial coach/client handshake rollout remains usable. Before distributing
coach installations, introduce an operator application, `ftms_manage`, and remove
coach-code generation from the distributed coach GUI.

## Responsibilities

| Component | Responsibility |
|---|---|
| `ftms_manage` | Operator web GUI: create codes, add/adopt existing coaches, approve installations, pause, start/resume and delete access. |
| Coach app | Enter an assigned coach code, request installation approval, retain its private identity, manage its own clients and archives. |
| Worker/directory | Authoritative ownership and access state; authenticate operator actions and coach installations. |
| Per-coach relay room | Enforce access state for new and already-connected coach/client sessions. |

The current app already requires a separate development registration token: a
copy of the executable/source and a coach code alone cannot register a coach.
That shared token must not be shipped with a public coach distribution. The
operator application should use a distinct application-admin credential, not a
Cloudflare deployment token. Coach installations receive neither credential.

The management app can run on the operator's Linux machine with a local web GUI,
using the same service model as the coach app. It is not required to stay running:
the directory and relay enforce saved policy while the GUI is closed. Remote
management requires an authenticated access path; Host/Origin checks alone are
not an operator login.

## Code-only enrollment experience

1. Operator creates/reserves a random eight-digit coach code, or adopts an
   existing registered coach without changing its code/public key.
2. Coach enters that assigned code. The installation generates and retains its
   own private identity and submits a signed approval request for its public key.
3. Operator approves the expected installation in `ftms_manage`, verifying the
   request with the coach through their existing contact channel. A request
   identifier/fingerprint lets both parties identify the same request.
4. The directory atomically binds the approved identity to the reserved code.
   The coach subsequently authenticates automatically by proving possession of
   its private key, as in the current handshake.

The eight-digit code is an identifier, not a secret that grants access. Merely
knowing it must not allow an attacker to claim a reserved code, replace an owner
or resume a paused coach. An unsolicited pending request must not lock out the
legitimate applicant. Bound and rate-limit enrollment attempts and pending
requests. If later desired, a separate short-lived, single-use activation grant
can replace manual approval; do not repurpose the public coach code as that grant.

A replacement installation needs explicit owner-key approval/recovery. Changing
the public key must continue to stop existing athlete connections until their
coach identity is deliberately re-established. Prefer restoring a protected
identity backup when possible.

## Access lifecycle

| Action/state | Effect |
|---|---|
| Create / reserved | Reserve a code; no installation or relay access yet. |
| Add existing | Adopt an existing code and owner key into management. No silent key replacement. |
| Approval pending | Installation request awaits an operator; no relay access. |
| Start / active | Permit the approved owner and its admitted clients to connect. Requires an approved identity. |
| Pause / paused | Terminate current relay sessions and reject new ones; preserve code, identity and roster ownership. |
| Start / resume | Restore access to the same approved identity; normal automatic reconnect applies. |
| Delete / deleted | Revoke access, terminate sessions and retire the code permanently. Require explicit confirmation in the admin GUI. |

Deletion is service-access deletion, not remote erasure of coach archives, athlete
spools or private keys. Retain a minimal code tombstone to prevent old invitation
codes being reassigned to another coach. Personal-data retention/deletion is a
separate policy and should not require retaining contact details in a tombstone.
Pause affects remote coaching only; local trainer operation continues. Once the
client spool is implemented, pause/offline handling must respect its retention
limits, while deletion stops that destination rather than retrying indefinitely.

## Enforcement and abuse controls

Persist access state, owner key, policy revision and operator audit records in
the directory. Operator operations must be authenticated, idempotent and checked
against current state. Use scoped application credentials with rotation/revocation;
never embed operator credentials in frontend JavaScript or a coach package.

Enforce policy in the relay, not just the coach GUI. Changing state must notify
active coach rooms to close their sessions and reject admissions. Because the
directory and coach room are separate Durable Objects, design explicitly for
failed notifications and concurrent handshakes: use monotonically increasing
policy revisions plus short-lived authorization leases/rechecks. Report a pause
or deletion as applied only after room enforcement is acknowledged; otherwise
show it as pending, with a documented maximum lease-expiry delay. Never silently
leave an existing socket authorized forever after its code is paused.

Use distinct status responses for pending approval, paused, deleted, wrong
identity and network failure. Applications must stop showing OK when authorization
is withdrawn. Paused installations may check status at a low rate; deleted ones
require a new deliberate setup. Apply per-coach connection/message limits and
bounded enrollment rate limits even for approved coaches. Administration reduces
unauthorized use; it does not by itself eliminate abuse by an approved user.

## Rollout and acceptance

1. Add authoritative access states and authenticated operator endpoints to the
   relay, including enforcement for existing sockets and audit records.
2. Add the `ftms_manage` web GUI and adopt the current test coach identity/code.
3. Replace Generate coach code in the coach GUI with Enter assigned coach code
   and approval status. Keep coach name/email/optional phone fields.
4. Retire the shared development registration endpoint/credential after migration;
   existing approved coach and athlete identities continue to work.
5. Verify code guessing cannot claim an installation, pause closes active peers,
   reconnect while paused fails, resume preserves identity, deletion prevents
   reconnection/code reuse, and neither an admin-app outage nor one coach's access
   changes interrupt other coaches or the local trainer bridge.

This is the next administration milestone, not a prerequisite for the current
controlled handshake tests. No existing coach is paused or deleted by this plan.
