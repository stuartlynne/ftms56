# Cloudflare infrastructure deployment

Initial infrastructure verified 8 December 2026 at approximately 22:07 UTC.
Coach directory update deployed and verified at approximately 22:19 UTC, from whiskey.

## Deployed resources

| Resource | Value |
|---|---|
| Hostname | `ftms.wimsey.co` |
| Worker | `ftms56-relay` |
| Custom Domain environment | `production` (Cloudflare environment label; directory and management stage only) |
| Compatibility date | `2026-12-08` |
| Initial source version | `6302741b-1ba1-4243-89c5-efcc249ed073` |
| Initial version after diagnostic secret installation | `484cfaf2-fc7c-435c-af11-7dc40057b4f5` |
| Directory implementation version | `c159e558-7c26-4522-84de-a6fc6c20e8f8` |
| Version after registration secret installation | `68ab9eb5-a82e-4261-8a88-f8aa45da48b8` |
| Handshake implementation version | `8323bc51-8488-41bf-acd1-1eec78033fae` |
| Trainer-data implementation version | `bb9cc5e4-5f2c-4cfd-a30d-19edc9901886` |
| Directory namespace | `c87dfbb7c865443b83078a98f5d72ef3` |
| CoachRoom namespace | `81d51999d4db408c8f75e10f72eb73ac` |
| Migration | `v1`, both classes SQLite-backed |

Cloudflare created the Custom Domain DNS and serves HTTPS with a valid certificate.
Preflight found no existing DNS record, Worker domain attachment or `ftms56-relay`
Worker to replace. `workers.dev` and preview URLs are disabled by configuration.
No paid-plan enrollment or billing change was performed. The token did not permit
reading account subscriptions, so the current account plan was not independently
verified through that endpoint; deployment itself succeeded without an upgrade.

## Validation

- TypeScript check and Wrangler dry-run packaging passed before deployment.
- Cloudflare API confirmed the domain attachment and both SQLite-backed namespaces.
- HTTPS `/healthz` returns 200 with `directory_ready: true`, `handshake_ready: true`, `relay_ready: true` and `trainer-data-ready`.
- Anonymous diagnostic requests return 401.
- Protected directory requests successfully update/query SQLite state across calls.
- Protected WSS upgrade, two messages with per-socket state and clean closure passed.
- Client/coach routes require a WebSocket upgrade (426 for ordinary HTTP).
- Signed coach/client handshakes, first-device approval, peer heartbeats and
  automatic reconnect passed through the deployed Worker and running coach.
- Protected coach registration reserves a code and signed Ed25519 public identity;
  public directory resolution returns that identity. A live coach app registered
  successfully and verified the returned public key.
- Local directory tests passed for unauthorized registration, invalid signatures,
  oversized requests, code collisions and idempotent registration retries.

Python urllib's default User-Agent is rejected with HTTP 403 / Cloudflare 1010.
The descriptive `ftms56-infrastructure-check/0.1` User-Agent works. Client and coach
implementations must explicitly identify themselves on HTTP and WebSocket requests.
No zone security settings were changed.

These cover infrastructure and the idle athlete-to-coach control connection.
Encrypted sample forwarding and CSV recording are now implemented; FIT export and
hibernation across a verified object eviction remain unimplemented or untested. No running local trainer bridge was changed or restarted.

## Credential location and repeat checks

The user-supplied deployment file is `/home/sl/work26/ftms56/cloudflare.env`, outside
this Git repository, with permissions 600. Its account ID was discovered from the
authorized zone API and appended. A separate random `INFRA_TEST_TOKEN` was generated
and installed as a Worker secret; its local copy is in that same restricted file.
No credential values belong in this document or Git.

A separate `COACH_REGISTRATION_TOKEN` Worker secret now gates coach creation.
The deployment copy is in the same restricted file; the development coach gets
only this registration credential in `~/.local/state/ftms56-coach/registration-token`.
It does not get the Cloudflare deployment API token. This shared development
provisioning credential should not be distributed as a public application secret.

From `relay/`:

```sh
FTMS56_CLOUDFLARE_ENV=/home/sl/work26/ftms56/cloudflare.env \
  python3 scripts/with-cloudflare-env.py npm run smoke -- https://ftms.wimsey.co
```

The protected probes operate only on dedicated `__infra_probe__` objects. The
diagnostic secret can be deleted from the Worker to disable those endpoints.
Retain the namespace identifiers and migration history when implementing the
application. Consult [README.md](README.md) for deployment and rollback guidance.

## Durable Object update propagation

During the trainer-data rollout, the new Worker health endpoint was live while an
existing CoachRoom still rejected encrypted frames using its previous code.
Cloudflare [defers active-object code updates by default](https://developers.cloudflare.com/durable-objects/deployments/durable-objects-code-updates/)
for up to 300 seconds. Worker health alone therefore does not establish the code
version used by an existing room. Verify a real existing coach/client connection.

For this controlled update, the already uploaded version was applied immediately:

```sh
FTMS56_CLOUDFLARE_ENV=/home/sl/work26/ftms56/cloudflare.env \
  python3 scripts/with-cloudflare-env.py npm exec -- wrangler versions deploy \
  bb9cc5e4-5f2c-4cfd-a30d-19edc9901886@100% \
  --durable-objects-code-update-mode immediate --yes
```

Immediate updates can interrupt relay sessions. Clients reconnect and replay their
local queue. Prefer backward-compatible staged rollout when avoiding interruption
is more important than immediate new-protocol availability.
