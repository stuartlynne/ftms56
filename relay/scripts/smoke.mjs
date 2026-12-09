import assert from 'node:assert/strict';
import WebSocket from 'ws';

const base = process.argv[2] || 'http://127.0.0.1:8787';
const token = process.env.INFRA_TEST_TOKEN;
assert(token?.length >= 32, 'Set INFRA_TEST_TOKEN through the private environment.');
const publicHeaders = { 'User-Agent': 'ftms56-infrastructure-check/0.1' };
const headers = { ...publicHeaders, Authorization: `Bearer ${token}` };
async function get(path, authenticated = false) {
  return fetch(new URL(path, base), {
    headers: authenticated ? headers : publicHeaders, signal: AbortSignal.timeout(10000), redirect: 'error',
  });
}

assert.equal((await (await get('/healthz')).json()).relay_ready, true);
assert.equal((await get('/_infra/directory')).status, 401);
assert.equal((await get('/_infra/coaches/ws')).status, 401);
for (const role of ['coach', 'client']) {
  assert.equal((await get(`/v1/${role}/12345678`)).status, 426);
}
const first = await (await get('/_infra/directory', true)).json();
const second = await (await get('/_infra/directory', true)).json();
assert.equal(first.storage, 'sqlite');
assert.equal(second.hits, first.hits + 1);
const endpoint = new URL('/_infra/coaches/ws', base);
endpoint.protocol = endpoint.protocol === 'https:' ? 'wss:' : 'ws:';
await new Promise((resolve, reject) => {
  const ws = new WebSocket(endpoint, { headers, handshakeTimeout: 10000 });
  const timer = setTimeout(() => { ws.terminate(); reject(new Error('WebSocket timed out')); }, 15000);
  let count = 0;
  ws.on('error', reject);
  ws.on('open', () => ws.send('probe'));
  ws.on('message', data => {
    try {
      const result = JSON.parse(data.toString());
      assert.equal(result.component, 'coach-room');
      assert.equal(result.messages, ++count);
      if (count < 2) ws.send('probe');
      else ws.close(1000);
    } catch (error) { ws.terminate(); reject(error); }
  });
  ws.on('close', code => {
    clearTimeout(timer);
    try { assert.equal(code, 1000); assert.equal(count, 2); resolve(); }
    catch (error) { reject(error); }
  });
});
console.log('PASS: health, protected diagnostics, SQLite persistence, WebSocket exchange and required WebSocket upgrades.');
