import { DurableObject } from "cloudflare:workers";
import { CoachRoom } from "./connections";
export { CoachRoom } from "./connections";

interface Env {
  DIRECTORY: DurableObjectNamespace<Directory>;
  COACHES: DurableObjectNamespace<CoachRoom>;
  INFRA_TEST_TOKEN?: string;
  COACH_REGISTRATION_TOKEN?: string;
}

function json(value: unknown, status = 200): Response {
  return Response.json(value, {
    status,
    headers: { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" },
  });
}

// Registration and infrastructure checks. Telemetry forwarding is not enabled.
async function authorized(request: Request, token: string | undefined): Promise<boolean> {
  if (!token || token.length < 32) return false;
  const header = request.headers.get("Authorization");
  if (!header || header.length > 512) return false;
  const encoder = new TextEncoder();
  const [actual, expected] = await Promise.all([
    crypto.subtle.digest("SHA-256", encoder.encode(header)),
    crypto.subtle.digest("SHA-256", encoder.encode(`Bearer ${token}`)),
  ]);
  const a = new Uint8Array(actual), b = new Uint8Array(expected);
  let mismatch = 0;
  for (let i = 0; i < a.length; i++) mismatch |= a[i] ^ b[i];
  return mismatch === 0;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const path = new URL(request.url).pathname;
    if (path === "/healthz" && request.method === "GET") {
      return json({ service: "ftms56-relay", status: "trainer-data-ready", directory_ready: true, handshake_ready: true, relay_ready: true });
    }
    if (path === "/v1/coaches/register") {
      if (request.method !== "POST") return json({ error: "method_not_allowed" }, 405);
      if (!(await authorized(request, env.COACH_REGISTRATION_TOKEN))) return json({ error: "unauthorized" }, 401);
      return env.DIRECTORY.getByName("registry").fetch(request);
    }
    if (/^\/v1\/resolve\/[0-9]{8}$/.test(path)) {
      if (request.method !== "GET") return json({ error: "method_not_allowed" }, 405);
      return env.DIRECTORY.getByName("registry").fetch(request);
    }
    if (path.startsWith("/_infra/")) {
      if (!(await authorized(request, env.INFRA_TEST_TOKEN))) {
        return json({ error: "unauthorized" }, 401);
      }
      if (request.method !== "GET") return json({ error: "method_not_allowed" }, 405);
      if (path === "/_infra/directory") {
        return env.DIRECTORY.getByName("__infra_probe__").fetch(request);
      }
      if (path === "/_infra/coaches/ws") {
        return env.COACHES.getByName("__infra_probe__").fetch(request);
      }
      return json({ error: "not_found" }, 404);
    }
    if (/^\/v1\/(coach|client)\/[0-9]{8}$/.test(path)) {
      return env.COACHES.getByName(path.split("/").pop()!).fetch(request);
    }
    return json({ error: "not_found" }, 404);
  },
} satisfies ExportedHandler<Env>;

export class Directory extends DurableObject<Env> {
  async fetch(request: Request): Promise<Response> {
    const sql = this.ctx.storage.sql;
    const url = new URL(request.url);
    if (url.pathname === "/v1/coaches/register" || url.pathname.startsWith("/v1/resolve/")) {
      sql.exec("CREATE TABLE IF NOT EXISTS coaches (code TEXT PRIMARY KEY, public_key TEXT NOT NULL, created_at TEXT NOT NULL)");
      if (url.pathname === "/v1/coaches/register") {
        if (!request.body || request.headers.get("Content-Type")?.split(";")[0] !== "application/json") {
          return json({ error: "json_required" }, 415);
        }
        const reader = request.body.getReader();
        const chunks: Uint8Array[] = [];
        let length = 0;
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          length += value.length;
          if (length > 2048) { await reader.cancel(); return json({ error: "too_large" }, 413); }
          chunks.push(value);
        }
        const bytes = new Uint8Array(length);
        let offset = 0;
        for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.length; }
        let body: { coach_code: string; public_key: string; signature: string };
        try {
          body = JSON.parse(new TextDecoder().decode(bytes));
          if (typeof body?.coach_code !== "string" || !/^[0-9]{8}$/.test(body.coach_code) ||
              typeof body.public_key !== "string" || !/^[A-Za-z0-9+/]{43}=$/.test(body.public_key) ||
              typeof body.signature !== "string" || !/^[A-Za-z0-9+/]{86}==$/.test(body.signature)) {
            return json({ error: "invalid_identity" }, 400);
          }
          const raw = Uint8Array.from(atob(body.public_key), c => c.charCodeAt(0));
          if (btoa(String.fromCharCode(...raw)) !== body.public_key) return json({ error: "invalid_identity" }, 400);
          const key = await crypto.subtle.importKey("raw", raw, { name: "Ed25519" }, false, ["verify"]);
          const message = new TextEncoder().encode(`ftms56:register:v1\n${body.coach_code}\n${body.public_key}`);
          const signature = Uint8Array.from(atob(body.signature), c => c.charCodeAt(0));
          if (!(await crypto.subtle.verify("Ed25519", key, signature, message))) {
            return json({ error: "invalid_signature" }, 403);
          }
        } catch { return json({ error: "invalid_identity" }, 400); }
        // SQL below has no await between checking and insertion. Same-key retry
        // is idempotent, including after a successful but lost HTTP response.
        const existing = sql.exec<{ public_key: string }>("SELECT public_key FROM coaches WHERE code=?", body.coach_code).toArray();
        if (existing.length && existing[0].public_key !== body.public_key) return json({ error: "code_in_use" }, 409);
        sql.exec("INSERT OR IGNORE INTO coaches VALUES (?,?,?)", body.coach_code, body.public_key, new Date().toISOString());
        return json({ coach_code: body.coach_code, public_key: body.public_key }, existing.length ? 200 : 201);
      }
      const code = url.pathname.split("/").pop()!;
      const rows = sql.exec<{ public_key: string }>("SELECT public_key FROM coaches WHERE code=?", code).toArray();
      if (!rows.length) return json({ error: "unknown_coach" }, 404);
      return json({ coach_code: code, coach_public_key: rows[0].public_key,
        relay: url.origin.replace(/^http/, "ws"), protocol_versions: [1], routing_revision: 1,
        ttl_seconds: 3600, relay_ready: true, handshake_ready: true });
    }
    sql.exec("CREATE TABLE IF NOT EXISTS infra_probe (id INTEGER PRIMARY KEY, hits INTEGER NOT NULL)");
    const result = sql.exec<{ hits: number }>(
      "INSERT INTO infra_probe (id, hits) VALUES (1, 1) ON CONFLICT(id) DO UPDATE SET hits = hits + 1 RETURNING hits",
    ).one();
    return json({ component: "directory", storage: "sqlite", hits: result.hits });
  }
}
