import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { test } from 'node:test';

// Der Browser-Doppelgänger folgt echten HTTP-Weiterleitungen über den
// konfigurierten Chromium-Proxy. Kein Playwright-Download für diesen Test nötig.
const fakePlaywright = `
const http = require('node:http');
exports.chromium = { launch: async (options) => ({
  close: async () => {},
  newPage: async () => ({
    on: () => {},
    goto: async (url) => {
      for (let n = 0; n < 5; n++) {
        const response = await new Promise((resolve, reject) => {
          const proxy = options.proxy && new URL(options.proxy.server);
          if (proxy && url.startsWith('https:')) {
            // For a rejected HTTPS redirect, Chromium must first get a tunnel.
            const req = http.request(proxy, { method: 'CONNECT', path: new URL(url).host });
            req.on('connect', (res, socket) => { socket.destroy(); resolve(res); });
            req.on('error', reject);
            req.end();
          } else {
            const req = proxy ? http.get(proxy, { path: url, headers: { host: new URL(url).host } }, resolve)
                              : http.get(url, resolve);
            req.on('error', reject);
          }
        });
        response.resume();
        if (response.headers.location) url = new URL(response.headers.location, url).href;
        else return { status: () => response.statusCode };
      }
      throw new Error('redirect loop');
    },
    waitForTimeout: async () => {},
    evaluate: async () => [],
    screenshot: async () => Buffer.from(''),
  }),
}) };
`;

async function listen(t, host, handler) {
  const server = createServer(handler);
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, host, resolve);
  });
  t.after(() => new Promise((resolve) => server.close(resolve)));
  return `http://${host}:${server.address().port}`;
}

async function smoke(t, baseUrl, allowedHosts, routes) {
  const dir = await mkdtemp(join(tmpdir(), 'tw-smoke-test-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const module = join(dir, 'playwright.cjs');
  await writeFile(module, fakePlaywright);
  const script = fileURLToPath(new URL('./tw-container-smoke.mjs', import.meta.url));
  const child = spawn(process.execPath, [script], {
    env: { ...process.env, TW_PLAYWRIGHT_MODULE: module, TW_SMOKE_ALLOWED_HOSTS: allowedHosts },
    stdio: ['pipe', 'pipe', 'pipe'],
  });
  let out = '', err = '';
  child.stdout.on('data', (data) => { out += data; });
  child.stderr.on('data', (data) => { err += data; });
  child.stdin.end(JSON.stringify({ baseUrl, routes, allowedHosts: ['127.0.0.2'] }));
  const code = await new Promise((resolve, reject) => { child.on('error', reject); child.on('close', resolve); });
  assert.equal(code, 0, err);
  return JSON.parse(out.trim());
}

test('Smoke bricht vor einem fremden Host in einer Redirect-Kette ab', async (t) => {
  let foreignHits = 0;
  let nextRouteHits = 0;
  const foreign = await listen(t, '127.0.0.2', (req, res) => { foreignHits++; res.end('foreign'); });
  const allowed = await listen(t, '127.0.0.1', (req, res) => {
    if (req.url === '/') res.writeHead(302, { Location: '/second' });
    else if (req.url === '/second') res.writeHead(302, { Location: foreign });
    else nextRouteHits++;
    res.end('allowed');
  });
  const result = await smoke(t, allowed, '127.0.0.1', ['/', '/next']);
  assert.equal(foreignHits, 0, 'Der nicht freigegebene Host wurde kontaktiert');
  assert.equal(nextRouteHits, 0, 'Nach dem Verstoß darf kein weiterer Test laufen');
  assert.ok(result.findings.some((f) => f.kind === 'security'), JSON.stringify(result));
});

test('Smoke erlaubt Weiterleitungen innerhalb der Freigabeliste', async (t) => {
  let hits = 0;
  const allowed = await listen(t, '127.0.0.1', (req, res) => {
    if (req.url === '/') res.writeHead(302, { Location: '/second' });
    else hits++;
    res.end('allowed');
  });
  const result = await smoke(t, allowed, '127.0.0.1', ['/']);
  assert.equal(hits, 1);
  assert.deepEqual(result.findings, []);
});


test('Smoke blockiert HTTPS-Weiterleitung vor dem Aufbau des CONNECT-Tunnels', async (t) => {
  let foreignConnections = 0;
  const foreign = createServer();
  foreign.on('connection', (socket) => { foreignConnections++; socket.destroy(); });
  await new Promise((resolve, reject) => {
    foreign.once('error', reject);
    foreign.listen(0, '127.0.0.2', resolve);
  });
  t.after(() => new Promise((resolve) => foreign.close(resolve)));
  const allowed = await listen(t, '127.0.0.1', (req, res) => {
    res.writeHead(302, { Location: `https://127.0.0.2:${foreign.address().port}/` });
    res.end();
  });
  const result = await smoke(t, allowed, '127.0.0.1', ['/']);
  assert.equal(foreignConnections, 0);
  assert.ok(result.findings.some((f) => f.kind === 'security'), JSON.stringify(result));
});
