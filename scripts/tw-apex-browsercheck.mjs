#!/usr/bin/env node
// TW-202: Headless-Browser-Prüfung einer APEX-App (Reload-Schleifen, JavaScript-Fehler).
// Eingabe (stdin, JSON): { baseUrl, username, password, pages: [vollständige Seiten-URLs ohne Parameter] }
// Ausgabe: letzte Zeile JSON { findings: [{page, kind, detail}], note }
// Wird von imac_worker_apex_smoke.py über ~/bin/tw-apex-browsercheck aufgerufen; Zugangsdaten nur über stdin.
import { createRequire } from 'node:module';
import { allowedDestination, smokeAllowedHosts, smokeHttpHosts, startProxy } from './tw-smoke-destinations.mjs';

const require = createRequire(import.meta.url);
const OBSERVE_MS = Number(process.env.TW_BROWSER_OBSERVE_MS || 5000);
const MOBILE_DEVICE = process.env.TW_BROWSER_MOBILE_DEVICE || 'iPhone 13';

function readStdin() {
  return new Promise((resolve) => {
    let data = '';
    process.stdin.on('data', (c) => { data += c; });
    process.stdin.on('end', () => resolve(data));
  });
}

async function login(page, input, validate) {
  await page.goto(input.baseUrl, { waitUntil: 'load', timeout: 60000 });
  validate(page.url());
  await page.fill('input[id$="_USERNAME"]', input.username);
  await page.fill('input[id$="_PASSWORD"]', input.password);
  await Promise.all([
    page.waitForNavigation({ waitUntil: 'load', timeout: 60000 }).catch(() => null),
    page.press('input[id$="_PASSWORD"]', 'Enter'),
  ]);
  validate(page.url());
  const session = new URL(page.url()).searchParams.get('session');
  return session && !/\/login(\?|$)/.test(page.url()) ? session : '';
}

// Handy-Breite: Navigationsmenü antippen und prüfen, dass es offen bleibt (Universal Theme: body.js-navExpanded).
// Anlass: eine APEX-Anwendung (0.1.2) – das Menü klappte nach 0,1 s wieder zu (Resize-Ereignis aus dem Titelbereich).
async function mobileNavCheck(browser, input, findings, validate, guardPage, isBlocked) {
  const { devices } = require(process.env.TW_PLAYWRIGHT_MODULE || 'playwright');
  const ctx = await browser.newContext({ ...devices[MOBILE_DEVICE], serviceWorkers: 'block' });
  try {
    const page = await ctx.newPage();
    guardPage(page);
    const session = await login(page, input, validate);
    if (!session) {
      findings.push({ page: 'login', kind: 'mobile', detail: `Anmeldung in Handy-Breite (${MOBILE_DEVICE}) fehlgeschlagen` });
      return;
    }
    for (const url of input.pages || []) {
      if (isBlocked()) break;
      const name = new URL(url).pathname.split('/').pop() || url;
      try {
        await page.goto(`${url}${url.includes('?') ? '&' : '?'}session=${session}`, { waitUntil: 'load', timeout: 60000 });
        if (isBlocked()) break;
        const toggle = page.locator('#t_Button_navControl');
        if (!(await toggle.count()) || !(await toggle.isVisible())) continue;
        await toggle.tap();
        await page.waitForTimeout(1500);
        const expanded = await page.evaluate(() => document.body.classList.contains('js-navExpanded'));
        if (!expanded) {
          findings.push({ page: name, kind: 'mobile', detail: `Navigationsmenü bleibt in Handy-Breite (${MOBILE_DEVICE}) nicht offen` });
        }
      } catch (err) {
        findings.push({ page: name, kind: 'mobile', detail: `Handy-Prüfung nicht möglich: ${String(err.message || err).slice(0, 160)}` });
      }
    }
  } finally {
    await ctx.close();
  }
}

async function main() {
  const input = JSON.parse(await readStdin());
  const allowedHosts = smokeAllowedHosts();
  const httpsRule = smokeHttpHosts(allowedHosts); // leer = nur https
  const validate = (url) => allowedDestination(url, allowedHosts, httpsRule);
  const base = validate(input.baseUrl);
  if (!base.pathname.includes('/ords/')) throw new Error('Ziel-URL der Stage muss eine HTTPS-ORDS-Adresse sein.');
  for (const url of input.pages || []) validate(url);
  const { chromium } = require(process.env.TW_PLAYWRIGHT_MODULE || 'playwright');
  const findings = [];
  let browser;
  let blocked = false;
  const block = (err) => {
    if (blocked) return;
    blocked = true;
    findings.push({ page: '-', kind: 'security', detail: err.message });
    if (browser) void browser.close().catch(() => {});
  };
  const proxy = await startProxy(allowedHosts, block, httpsRule);
  const guardPage = (page) => page.on('framenavigated', (frame) => {
    if (frame.url() === 'about:blank') return;
    try { validate(frame.url()); } catch (err) { block(err); }
  });
  try {
    browser = await chromium.launch({
      headless: true,
      proxy: { server: proxy.url, bypass: '<-loopback>' },
      args: ['--disable-quic', '--disable-http2', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp'],
    });
    if (blocked) throw new Error('Browser-Ziel nicht freigegeben.');
    const page = await browser.newPage({ serviceWorkers: 'block' });
    guardPage(page);
    const jsErrors = [];
    page.on('pageerror', (err) => jsErrors.push(String(err && err.message || err).slice(0, 200)));
    // Netzwerkmeldungen („Failed to load resource“) zählen nicht – z. B. Dialogseiten, die hier ohne Dialog geöffnet werden
    page.on('console', (msg) => {
      if (msg.type() === 'error' && !/Failed to load resource/i.test(msg.text())) jsErrors.push(msg.text().slice(0, 200));
    });

    const session = await login(page, input, validate);
    if (!session) {
      findings.push({ page: 'login', kind: 'browser', detail: 'Anmeldung im Browser fehlgeschlagen' });
      console.log(JSON.stringify({ findings, note: '' }));
      return;
    }

    for (const url of input.pages || []) {
      if (blocked) break;
      const name = new URL(url).pathname.split('/').pop() || url;
      const target = `${url}${url.includes('?') ? '&' : '?'}session=${session}`;
      jsErrors.length = 0;
      let navigations = 0;
      const onNav = (frame) => { if (frame === page.mainFrame()) navigations += 1; };
      page.on('framenavigated', onNav);
      try {
        await page.goto(target, { waitUntil: 'load', timeout: 60000 });
        navigations = 0; // nur Navigationen NACH dem Laden zählen
        await page.waitForTimeout(OBSERVE_MS);
      } catch (err) {
        if (!blocked) findings.push({ page: name, kind: 'browser', detail: `Seite lädt nicht: ${String(err.message || err).slice(0, 160)}` });
      }
      page.off('framenavigated', onNav);
      if (blocked) break;
      if (navigations >= 2) {
        findings.push({ page: name, kind: 'reload', detail: `Seite lädt sich ohne Zutun neu (${navigations}× in ${OBSERVE_MS / 1000} s)` });
      }
      // TW-219: Grids/Berichte mit Daten, aber ohne sichtbare Spalten (z. B. gespeicherter Bericht ohne displayColumn)
      try {
        const grids = await page.evaluate(() => [...document.querySelectorAll('.a-GV')].map((g) => {
          const region = g.closest('[id]') ? g.closest('.t-Region, .a-IG, [id]').id : '';
          const rows = g.querySelectorAll('.a-GV-row').length;
          const total = Number(((g.closest('.a-IG') || g).querySelector('.a-GV-footer') || {}).textContent?.replace(/\D+/g, '') || 0);
          const cells = [...g.querySelectorAll('.a-GV-cell, .a-GV-header')].filter((c) => c.offsetWidth > 0).length;
          return { region, rows, total, cells };
        }));
        for (const g of grids) {
          if ((g.rows > 0 || g.total > 0) && g.cells === 0) {
            findings.push({ page: name, kind: 'report', detail: `Grid${g.region ? ' ' + g.region : ''} hat ${g.total || g.rows} Zeilen, aber keine sichtbaren Spalten` });
          }
        }
      } catch (err) { /* Seite ohne Grid oder bereits weg */ }
      for (const err of [...new Set(jsErrors)].slice(0, 3)) {
        findings.push({ page: name, kind: 'js', detail: `JavaScript-Fehler: ${err}` });
      }
    }
    if (!blocked && process.env.TW_BROWSER_MOBILE !== 'off') {
      await mobileNavCheck(browser, input, findings, validate, guardPage, () => blocked);
    }
  } catch (err) {
    if (!blocked) throw err;
  } finally {
    try { if (browser) await browser.close(); } finally { proxy.close(); }
  }
  console.log(JSON.stringify({ findings, note: '' }));
}

if (process.argv[2] === '--destination-policy') {
  console.log('1');
} else main().catch((err) => {
  console.log(JSON.stringify({ findings: [{ page: '-', kind: 'browser', detail: `Browser-Prüfung abgebrochen: ${String(err && err.message || err).slice(0, 200)}` }], note: '' }));
});
