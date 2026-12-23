#!/usr/bin/env node
// TW-205: Pflicht-Smoke-Test einer Container-Stage im Headless-Browser (Playwright/Chromium).
// Eingabe (stdin, JSON): { baseUrl, routes: ["/", "/aufgaben"] }
// Ausgabe: letzte Zeile JSON { findings: [{route, kind, detail}], consoleErrors, networkErrors,
//          screenshotRoute, screenshotB64, routes }
// Wird von imac_worker_container_routes.py über ~/bin/tw-container-smoke aufgerufen. Es wird nur gelesen
// (GET/Navigation), keine Formulare abgeschickt; Zugangsdaten werden nicht übergeben.
import { createRequire } from 'node:module';
import { allowedDestination, smokeAllowedHosts, startProxy } from './tw-smoke-destinations.mjs';

const require = createRequire(import.meta.url);
const OBSERVE_MS = Number(process.env.TW_BROWSER_OBSERVE_MS || 3000);

function readStdin() {
  return new Promise((resolve) => {
    let data = '';
    process.stdin.on('data', (c) => { data += c; });
    process.stdin.on('end', () => resolve(data));
  });
}

async function main() {
  const input = JSON.parse(await readStdin());
  const allowedHosts = smokeAllowedHosts();
  const base = allowedDestination(input.baseUrl, allowedHosts);
  const { chromium } = require(process.env.TW_PLAYWRIGHT_MODULE || 'playwright');
  const findings = [];
  const consoleErrors = [];
  const networkErrors = [];
  const activeDummySwitches = new Set();
  const inactiveValues = new Set(['', 'off', 'none', 'false', '0']);
  const isActiveSwitchValue = (val) => {
    const clean = String(val || '').trim();
    return Boolean(clean) && !inactiveValues.has(clean.toLowerCase());
  };
  let screenshotRoute = '';
  let screenshotB64 = '';
  let current = '/';
  let blocked = false;
  let browser;
  const block = (err) => {
    if (blocked) return;
    blocked = true;
    findings.push({ route: current, kind: 'security', detail: err.message });
    if (browser) void browser.close().catch(() => {});
  };
  const proxy = await startProxy(allowedHosts, block);
  try {
    browser = await chromium.launch({
      headless: true,
      proxy: { server: proxy.url, bypass: '<-loopback>' },
      args: ['--disable-quic', '--disable-http2', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp'],
    });
    const page = await browser.newPage({ serviceWorkers: 'block' });
    page.on('framenavigated', (frame) => {
      if (frame.url() === 'about:blank') return;
      try { allowedDestination(frame.url(), allowedHosts); } catch (err) { block(err); }
    });
    const routeDummySwitches = new Map();
    const recordRouteSwitch = (route, label) => {
      activeDummySwitches.add(label);
      if (!routeDummySwitches.has(route)) routeDummySwitches.set(route, new Set());
      routeDummySwitches.get(route).add(label);
    };
    page.on('pageerror', (err) => consoleErrors.push(`${current}: ${String((err && err.message) || err).slice(0, 200)}`));
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push(`${current}: ${msg.text().slice(0, 200)}`);
    });
    page.on('requestfailed', (req) => {
      networkErrors.push(`${current}: ${req.method()} ${new URL(req.url()).pathname} – ${(req.failure() || {}).errorText || 'fehlgeschlagen'}`);
    });
    page.on('response', (res) => {
      const url = new URL(res.url());
      if (url.origin === base.origin) {
        const headers = res.headers();
        for (const hName of ['x-tw-dummy-flags', 'x-tw-dummy-mode']) {
          if (isActiveSwitchValue(headers[hName])) {
            recordRouteSwitch(current, `${hName}=${String(headers[hName]).trim()}`);
          }
        }
        if (res.status() >= 400) {
          networkErrors.push(`${current}: ${res.request().method()} ${url.pathname} – HTTP ${res.status()}`);
        }
      }
    });
    for (const route of input.routes || ['/']) {
      if (blocked) break;
      current = route;
      const before = consoleErrors.length + networkErrors.length;
      let failed = false;
      try {
        let target;
        try { target = allowedDestination(new URL(route, base).href, allowedHosts); } catch (err) { block(err); break; }
        const res = await page.goto(target.href, { waitUntil: 'load', timeout: 60000 });
        if (blocked) break;
        await page.waitForTimeout(OBSERVE_MS);
        if (blocked) break;
        if (!res || res.status() >= 400) {
          findings.push({ route, kind: 'http', detail: `HTTP ${res ? res.status() : '–'}` });
          failed = true;
        } else {
          const domSwitches = await page.evaluate(() => {
            const found = [];
            document.querySelectorAll('[data-tw-story]').forEach((el) => {
              const val = (el.getAttribute('data-tw-story') || '').trim();
              if (val) found.push(`data-tw-story=${val}`);
            });
            const meta = document.querySelector('meta[name="tw-dummy-flags"]');
            if (meta) {
              const val = (meta.getAttribute('content') || '').trim();
              if (val) found.push(`meta-tw-dummy-flags=${val}`);
            }
            const winFlags = window.__TW_DUMMY_FLAGS__ ?? window.TW_DUMMY_FLAGS;
            if (typeof winFlags === 'string' && winFlags.trim()) {
              found.push(`window-tw-dummy-flags=${winFlags.trim()}`);
            }
            return found;
          });
          for (const item of domSwitches) {
            const [, rawVal = ''] = item.split('=');
            if (isActiveSwitchValue(rawVal)) {
              recordRouteSwitch(route, item);
            }
          }
        }
      } catch (err) {
        if (blocked) break;
        findings.push({ route, kind: 'browser', detail: `Seite lädt nicht: ${String(err.message || err).slice(0, 160)}` });
        failed = true;
      }
      if (blocked) break;
      if (input.forbidDummy && routeDummySwitches.has(route)) {
        const items = Array.from(routeDummySwitches.get(route));
        findings.push({ route, kind: 'dummy', detail: `Aktiver Klick-Dummy-Schalter erkannt: ${items.join(', ')}` });
        failed = true;
      }
      if (consoleErrors.length + networkErrors.length > before) {
        findings.push({ route, kind: 'js', detail: `${consoleErrors.length + networkErrors.length - before} Konsolen-/Netzwerkfehler` });
        failed = true;
      }
      if (failed && !screenshotB64) {
        try {
          screenshotRoute = route;
          screenshotB64 = (await page.screenshot({ type: 'png', fullPage: false })).toString('base64');
        } catch (err) { /* Seite weg */ }
      }
    }
  } finally {
    try { if (browser) await browser.close(); } finally { proxy.close(); }
  }
  console.log(JSON.stringify({
    destinationPolicy: 1, findings, consoleErrors: consoleErrors.slice(0, 30), networkErrors: networkErrors.slice(0, 30),
    activeDummySwitches: Array.from(activeDummySwitches).slice(0, 50),
    screenshotRoute, screenshotB64, routes: input.routes || ['/'],
  }));
}

main().catch((err) => {
  console.log(JSON.stringify({ destinationPolicy: 1, findings: [{ route: '-', kind: 'browser', detail: `Browser-Prüfung abgebrochen: ${String(err.message || err).slice(0, 200)}` }] }));
  process.exit(0);
});
