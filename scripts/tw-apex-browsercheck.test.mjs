import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';

const script = fileURLToPath(new URL('./tw-apex-browsercheck.mjs', import.meta.url));
const baseUrl = 'https://stage.example.org/ords/r/w/a/';

async function check(input, env = {}) {
  const child = spawn(process.execPath, [script], {
    env: { ...process.env, FORGEJO_BASE_URL: '', TW_SMOKE_ALLOWED_HOSTS: 'stage.example.org',
      TW_PLAYWRIGHT_MODULE: '/nonexistent/playwright', ...env },
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  let out = '', err = '';
  child.stdout.on('data', (data) => { out += data; });
  child.stderr.on('data', (data) => { err += data; });
  child.stdin.end(JSON.stringify({ baseUrl, username: 'test', password: 'secret', pages: [], ...input }));
  const code = await new Promise((resolve, reject) => { child.on('error', reject); child.on('close', resolve); });
  assert.equal(code, 0, err);
  return JSON.parse(out.trim());
}

test('APEX-Browser prüft alle Eingabeziele vor dem Browserstart', async () => {
  for (const input of [
    { baseUrl: 'https://foreign.example.org/ords/r/w/a/', allowedHosts: ['foreign.example.org'] },
    { baseUrl: 'http://stage.example.org/ords/r/w/a/' },
    { baseUrl: 'https://user@stage.example.org/ords/r/w/a/' },
    { pages: ['https://foreign.example.org/ords/r/w/a/home'] },
  ]) {
    const result = await check(input);
    assert.match(result.findings[0].detail, /nicht freigegeben|Ungültige Ziel-URL/);
  }
  const result = await check({}, { TW_SMOKE_ALLOWED_HOSTS: '' });
  assert.match(result.findings[0].detail, /nicht freigegeben/);
});

// Der Test-Doppelgänger simuliert eine 307-Weiterleitung des Login-POSTs.
// Der CONNECT-Tunnel muss vor Weitergabe des Requests vom Prüfproxy abgewiesen werden.
const fakePlaywright = `
const http = require('node:http');
exports.devices = { 'iPhone 13': {} };
exports.chromium = { launch: async (options) => {
  const page = (mobile) => {
    let url;
    return {
      on: () => {}, goto: async (target) => { url = target; }, url: () => url,
      fill: async () => {}, waitForNavigation: async () => {},
      press: async () => {
        if (process.env.TEST_FOREIGN && mobile === (process.env.TEST_MOBILE === 'true')) {
          const proxy = new URL(options.proxy.server);
          const status = await new Promise((resolve, reject) => {
            const downgrade = process.env.TEST_FOREIGN.startsWith('http://');
            const req = http.request(proxy, { method: downgrade ? 'POST' : 'CONNECT', path: process.env.TEST_FOREIGN });
            if (downgrade) req.on('response', (res) => { res.resume(); resolve(res.statusCode); });
            else req.on('connect', (res, socket) => { socket.destroy(); resolve(res.statusCode); });
            req.on('error', reject);
            req.end(downgrade ? 'password=secret' : undefined);
          });
          if (status !== 200) throw new Error('redirect blocked');
        }
        url += 'home?session=123';
      },
    };
  };
  return { close: async () => {}, newPage: async () => page(false),
    newContext: async () => ({ close: async () => {}, newPage: async () => page(true) }) };
} };
`;

for (const mobile of [false, true]) {
  test(`APEX-Browser blockiert fremden Login-Redirect (${mobile ? 'mobil' : 'Desktop'})`, async (t) => {
    let connections = 0;
    const foreign = createServer((socket) => { connections++; socket.destroy(); });
    await new Promise((resolve, reject) => {
      foreign.once('error', reject);
      foreign.listen(0, '127.0.0.2', resolve);
    });
    t.after(() => new Promise((resolve) => foreign.close(resolve)));
    const dir = await mkdtemp(join(tmpdir(), 'tw-apex-smoke-test-'));
    t.after(() => rm(dir, { recursive: true, force: true }));
    const module = join(dir, 'playwright.cjs');
    await writeFile(module, fakePlaywright);
    const result = await check({}, { TW_PLAYWRIGHT_MODULE: module, TW_BROWSER_MOBILE: 'on',
      TEST_FOREIGN: `127.0.0.2:${foreign.address().port}`, TEST_MOBILE: String(mobile) });
    assert.equal(connections, 0);
    assert.ok(result.findings.some((f) => f.kind === 'security'), JSON.stringify(result));
  });
}

test('APEX-Browser lässt den lokalen Forgejo-Fallback zu', async (t) => {
  const dir = await mkdtemp(join(tmpdir(), 'tw-apex-smoke-test-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const module = join(dir, 'playwright.cjs');
  await writeFile(module, fakePlaywright);
  const result = await check({}, { TW_PLAYWRIGHT_MODULE: module, TW_SMOKE_ALLOWED_HOSTS: '',
    FORGEJO_BASE_URL: 'https://stage.example.org', TW_BROWSER_MOBILE: 'on', TEST_FOREIGN: '' });
  assert.deepEqual(result.findings, []);
});

test('APEX-Browser blockiert HTTP-POST auch an einem freigegebenen Host', async (t) => {
  let connections = 0;
  const server = createServer((socket) => { connections++; socket.destroy(); });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.2', resolve);
  });
  t.after(() => new Promise((resolve) => server.close(resolve)));
  const dir = await mkdtemp(join(tmpdir(), 'tw-apex-smoke-test-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const module = join(dir, 'playwright.cjs');
  await writeFile(module, fakePlaywright);
  const result = await check({}, { TW_PLAYWRIGHT_MODULE: module, TW_SMOKE_ALLOWED_HOSTS: 'stage.example.org,127.0.0.2',
    TEST_FOREIGN: `http://127.0.0.2:${server.address().port}/login`, TEST_MOBILE: 'false' });
  assert.equal(connections, 0);
  assert.ok(result.findings.some((f) => f.kind === 'security'), JSON.stringify(result));
});

test('APEX-Browser erlaubt http nur für freigegebene LAN-Hosts (TW_SMOKE_HTTP_HOSTS)', async () => {
  const { allowedDestination, smokeHttpHosts } = await import('./tw-smoke-destinations.mjs');
  const allowed = new Set(['192.0.2.183', 'stage.example.org']);
  const old = process.env.TW_SMOKE_HTTP_HOSTS;
  try {
    process.env.TW_SMOKE_HTTP_HOSTS = '192.0.2.183,fremd.example.org';
    const rule = smokeHttpHosts(allowed);
    assert.deepEqual([...rule], ['192.0.2.183']);
    assert.equal(allowedDestination('http://192.0.2.183:8181/ords/r/ws/app/', allowed, rule).port, '8181');
    assert.throws(() => allowedDestination('http://stage.example.org/ords/', allowed, rule), /nicht freigegeben/);
    assert.equal(allowedDestination('https://stage.example.org/ords/', allowed, rule).protocol, 'https:');
    assert.throws(() => allowedDestination('http://192.0.2.183:8181/ords/', allowed, true), /nicht freigegeben/);
  } finally {
    if (old === undefined) delete process.env.TW_SMOKE_HTTP_HOSTS; else process.env.TW_SMOKE_HTTP_HOSTS = old;
  }
});
