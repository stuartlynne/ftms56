# Cloudflare relay infrastructure

Deployment foundation for the [remote coaching plan](../ftms56-remote-bridge-implementation-plan.md).
Coach identity registration and directory resolution are now implemented.
Coach-approved device pairing, signed connection handshakes and idle heartbeats
are implemented. Signed opaque encrypted telemetry envelopes are forwarded between
approved peers. Cloudflare can see control metadata but not measurement payloads.
See the [trainer-data milestone](../docs/remote-trainer-data.md).

## Hostname and resources

Use **ftms.wimsey.co** for all roles:

| URL | Purpose |
|---|---|
| `https://ftms.wimsey.co/healthz` | Public infrastructure status, explicitly not application readiness |
| `https://ftms.wimsey.co/v1/coaches/register` | Protected POST: reserve a coach code and signed public identity |
| `https://ftms.wimsey.co/v1/resolve/<coach_code>` | Public lookup of a registered coach identity |
| `wss://ftms.wimsey.co/v1/coach/<coach_code>` | Authenticated coach control connection |
| `wss://ftms.wimsey.co/v1/client/<coach_code>` | Coach-approved client control connection |

One Worker, `ftms56-relay`, exports `Directory` and `CoachRoom` Durable Object
classes. The `DIRECTORY` and `COACHES` bindings create instances on demand, not
one separately provisioned service per coach. Migration `v1` declares both as
SQLite-backed classes. No D1, KV, R2, Tunnel or inbound connection to a local
computer is needed for this foundation. App management GUIs remain local.

Attach `ftms.wimsey.co` as a Worker **Custom Domain**. Cloudflare manages its DNS
record and certificate. Do not manually add an A/CNAME record. Inspect existing
DNS and Worker domains before deployment so unrelated resources are preserved.
The zone must be active in the deployment account. `workers.dev` and preview
URLs are disabled; local development still works.

## Deployment token

Open [API Tokens](https://dash.cloudflare.com/profile/api-tokens), choose Create
Token, then Custom Token / Start from scratch. Name it `ftms56 deployment`.

| Scope | Permission | Access |
|---|---|---|
| Account | Workers Scripts | Edit |
| Account | Account Settings | Read |
| Zone | Zone | Read |
| Zone | DNS | Read |
| Zone | Workers Routes | Edit |

Scope account permissions to the account owning `wimsey.co`, and zone permissions
to that zone only. Workers Scripts Edit manages deployments and their Durable
Object bindings/migrations. DNS Read permits conflict inspection; Custom Domain
attachment manages the required record. Do not grant Global API Key access.
The account permission is broader than this single Worker: keep this token only
on the deployment machine, never in an athlete/coach installation.

Store these values outside Git in `~/.config/ftms56/cloudflare.env`, mode 600:

```text
CLOUDFLARE_API_TOKEN=<token shown once after creation>
CLOUDFLARE_ACCOUNT_ID=<account ID, not zone ID>
```

The account ID is available in the Cloudflare dashboard for the account/zone.
It can also be recovered through the authorized zone API once the token is saved.
The helper script reads simple KEY=value lines without executing them or printing
values. It also accepts `INFRA_TEST_TOKEN` for protected infrastructure checks.
It accepts `COACH_REGISTRATION_TOKEN` for controlled development provisioning.
That separate Worker secret gates coach registration; see [coach setup](../docs/coach-app.md).
To use a different private file, set `FTMS56_CLOUDFLARE_ENV` to its absolute path.
This installation uses `/home/sl/work26/ftms56/cloudflare.env`, supplied by the user.
Do not put Cloudflare credentials into `.dev.vars`, Worker bindings or frontend
code. They authorize deployment, not application access.

## Local build and checks

```sh
cd relay
npm ci
npm run check
npm run build
```

The package pins a project-local Node 22 binary because the installed system
Node 20 is below the current Wrangler requirement. npm scripts use the local
binary; there is no system Node upgrade. Lockfile versions are committed with
the project. `.wrangler`, dependencies, build products and local secrets are ignored.

For local diagnostics, generate a random `INFRA_TEST_TOKEN` with at least 32 bytes
of entropy, put it in ignored `.dev.vars` with mode 600, and start `npm run dev`.
Run `npm run smoke -- http://127.0.0.1:8787` with the same token in its environment.
Do not pass it as a command-line argument or URL parameter.

## Provision and verify

1. Verify token status, account ownership, active zone and absence of a conflicting
   hostname/Worker. Inspect the existing Workers plan; do not enable paid billing
   implicitly. SQLite-backed Durable Objects can use Workers Free, subject to
   current account availability and limits.
2. Run type checking and dry-run packaging above.
3. Deploy from this directory:

   ```sh
   python3 scripts/with-cloudflare-env.py npm run deploy
   ```

4. Create a separate random infrastructure-check secret and install it through
   `wrangler secret put INFRA_TEST_TOKEN`, supplying the value on stdin. Retain
   its local copy in the restricted credential file, not Git. Do not reuse the
   Cloudflare deployment token. Diagnostics fail closed before this secret exists.
5. Verify DNS and HTTPS, then run:

   ```sh
   python3 scripts/with-cloudflare-env.py npm run smoke -- https://ftms.wimsey.co
   ```

The smoke check verifies denied anonymous diagnostics; SQLite state across two
requests; a protected WebSocket upgrade, two messages and clean closure; and
unavailable application endpoints. It does not establish hibernation across an
eviction, relay admission, payload encryption, archive delivery or ride behavior.

Send a descriptive User-Agent on HTTP requests and WebSocket upgrades, such as
`ftms56-client/0.1` or `ftms56-coach/0.1`. The deployed hostname rejects Python
urllib's default user agent with Cloudflare error 1010, while the application
user agent succeeds. The smoke script explicitly identifies itself. There is
no need to impersonate a browser or disable zone-wide security settings. See
[Cloudflare error 1010](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1010/).

Protected diagnostic paths are `/_infra/directory` and `/_infra/coaches/ws`.
Both require `Authorization: Bearer <INFRA_TEST_TOKEN>`. They use a dedicated
`__infra_probe__` instance in each namespace. The WebSocket accepts only the
literal `probe`, with four connections/four messages maximum per connection.
Delete the infrastructure secret to disable these probes after testing.

Record the deployed Worker version, hostname, class migrations and checks in
deployment notes. Roll back code with Wrangler's deployment rollback command
after inspecting versions; Durable Object data/schema changes need separate
compatibility review. Do not delete the Worker or namespaces as a routine rollback.

## References

- [Custom Domains and automatic DNS/TLS](https://developers.cloudflare.com/workers/configuration/routing/custom-domains/)
- [Create a scoped API token](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/)
- [Custom Domain API permissions](https://developers.cloudflare.com/api/workers/domains/methods/update/)
- [Durable Objects setup](https://developers.cloudflare.com/durable-objects/get-started/)
- [WebSocket hibernation](https://developers.cloudflare.com/durable-objects/best-practices/websockets/)
