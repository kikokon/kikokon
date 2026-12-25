#!/usr/bin/env node
// TW-512: Mobile-Prüfung der Oberfläche im Headless-Browser (Playwright/Chromium).
// Ruft jede Route und die wichtigsten Dialoge je Breite auf, misst Überlauf, abgeschnittene Buttons,
// Wortumbrüche und Touch-Ziele, sammelt Konsolenfehler und fehlgeschlagene Requests und legt Screenshots ab.
// Es wird nur gelesen (Navigation, Öffnen von Dialogen), nichts gespeichert oder abgeschickt.
//
// Umgebung: UI_AUDIT_BASE_URL (z. B. http://127.0.0.1:18513), UI_AUDIT_ROUTES (JSON-Liste),
//           UI_AUDIT_SHOTS (Screenshot-Ordner), UI_AUDIT_RESULT (JSON-Datei),
//           UI_AUDIT_PATTERNS (optional: Datei mit privaten Prüfmustern, Treffer werden im Bild verdeckt),
//           TW_PLAYWRIGHT_MODULE (Pfad zum Playwright-Paket, Standard „playwright“).
import { createRequire } from 'node:module';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const require = createRequire(import.meta.url);

export const VIEWPORTS = [
  { width: 375, height: 812, mobile: true },
  { width: 390, height: 844, mobile: true },
  { width: 1400, height: 900, mobile: false },
];
export const MIN_TOUCH = 44;
const MAX_SHOT_HEIGHT = 4000;

export function routeSlug(route) {
  if (route === '/') return 'start';
  return route.replace(/^\//, '').replace(/[^a-z0-9]+/gi, '-').replace(/-+$/, '').toLowerCase();
}

// Generischer Schutz für Bilder: private Adressbereiche zusätzlich zu den Prüfmustern des Repositories.
export const GENERIC_PRIVATE = [
  '\\b(?:10|127)\\.\\d{1,3}\\.\\d{1,3}\\.\\d{1,3}\\b',
  '\\b192\\.168\\.\\d{1,3}\\.\\d{1,3}\\b',
  '\\b172\\.(?:1[6-9]|2\\d|3[01])\\.\\d{1,3}\\.\\d{1,3}\\b',
];

export function loadPatterns(file) {
  const lines = file && existsSync(file) ? readFileSync(file, 'utf-8').split('\n') : [];
  return [...GENERIC_PRIVATE, ...lines.map((l) => l.trim()).filter((l) => l && !l.startsWith('#'))];
}

// Läuft im Browser: misst innerhalb von `scopeSelector` (letztes sichtbares Element) oder der ganzen Seite.
function measure({ scopeSelector, minTouch }) {
  const vw = document.documentElement.clientWidth;
  const isVisible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    for (let e = el; e; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) return false;
      if (e.classList.contains('p-hidden-accessible')) return false;
    }
    return true;
  };
  const describe = (el) => {
    const parts = [];
    for (let e = el, depth = 0; e && e !== document.body && depth < 3; e = e.parentElement, depth += 1) {
      let s = e.tagName.toLowerCase();
      if (e.id) { parts.unshift(`${s}#${e.id}`); break; }
      const classes = [...e.classList].filter((c) => !/^(p-[a-z]+-[a-z0-9]+$|flex|gap-|align-|justify-|m[trblxy]?-|p[trblxy]?-\d|w-|h-|text-|font-|border|surface|shadow|col|sm:|md:|lg:|xl:)/.test(c)).slice(0, 2);
      if (classes.length) s += `.${classes.join('.')}`;
      const aria = e.getAttribute('aria-label');
      if (aria && depth === 0) s += `[aria-label="${aria.slice(0, 40)}"]`;
      parts.unshift(s);
    }
    return parts.join(' > ');
  };
  const label = (el) => (el.getAttribute('aria-label') || el.innerText || el.value || el.title || '').trim().replace(/\s+/g, ' ').slice(0, 60);
  const scopes = scopeSelector ? [...document.querySelectorAll(scopeSelector)].filter(isVisible) : [document.body];
  const scope = scopes[scopes.length - 1];
  if (!scope) return { scopeMissing: true };
  const all = [scope, ...scope.querySelectorAll('*')].filter(isVisible);

  // 1. Elemente, die über den rechten Rand ragen (nur das äußerste, nicht innerhalb scrollbarer Container)
  const clipped = (el) => {
    for (let e = el.parentElement; e && e !== document.documentElement; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (/(auto|scroll|hidden|clip)/.test(cs.overflowX) && e.getBoundingClientRect().right <= vw + 1) return true;
    }
    return false;
  };
  const overflowSet = new Set(all.filter((el) => {
    const r = el.getBoundingClientRect();
    return (r.right > vw + 1 || r.left < -1) && !clipped(el);
  }));
  const overflowing = [...overflowSet]
    .filter((el) => !overflowSet.has(el.parentElement))
    .slice(0, 25)
    .map((el) => {
      const r = el.getBoundingClientRect();
      return { selector: describe(el), text: label(el), right: Math.round(r.right), left: Math.round(r.left), width: Math.round(r.width) };
    });

  // 2. Buttons mit abgeschnittenem Text oder Umbruch mitten im Wort
  const buttons = all.filter((el) => el.matches('button, .p-button, [role="button"], a.p-button'));
  const truncated = [];
  const brokenWord = [];
  for (const btn of buttons) {
    const labelEl = btn.querySelector('.p-button-label') || btn;
    const cut = [btn, labelEl].some((e) => e.scrollWidth > e.clientWidth + 1 && /(hidden|clip)/.test(getComputedStyle(e).overflowX));
    if (cut) truncated.push({ selector: describe(btn), text: label(btn), width: Math.round(btn.getBoundingClientRect().width) });
    const walker = document.createTreeWalker(btn, NodeFilter.SHOW_TEXT);
    let broken = '';
    for (let node = walker.nextNode(); node && !broken; node = walker.nextNode()) {
      const re = /[^\s\-/·–]{2,}/g;
      let m;
      while ((m = re.exec(node.data))) {
        const range = document.createRange();
        range.setStart(node, m.index);
        range.setEnd(node, m.index + m[0].length);
        const tops = new Set([...range.getClientRects()].filter((r) => r.width > 0).map((r) => Math.round(r.top)));
        if (tops.size > 1) { broken = m[0]; break; }
      }
    }
    if (broken) brokenWord.push({ selector: describe(btn), text: label(btn), word: broken });
  }

  // 3. Touch-Ziele unter minTouch × minTouch
  const interactive = all.filter((el) => el.matches(
    'a[href], button, input:not([type="hidden"]), select, textarea, [role="button"], [role="tab"], [role="menuitem"], '
    + '[role="checkbox"], [role="switch"], [role="option"], .p-checkbox-box, .p-inputswitch, .p-radiobutton-box, .p-dropdown, '
    + '.p-chips, .p-multiselect, .p-calendar, .p-inputnumber',
  ));
  const outer = interactive.filter((el) => !interactive.some((o) => o !== el && o.contains(el)));
  const small = outer
    .map((el) => ({ el, r: el.getBoundingClientRect() }))
    .filter(({ r }) => r.width < minTouch || r.height < minTouch)
    .map(({ el, r }) => ({ selector: describe(el), text: label(el), width: Math.round(r.width), height: Math.round(r.height) }));

  // 4. Bedienelemente, die ein Elternelement mit overflow hidden/clip oder der Bildschirmrand abschneidet
  const visibleWidth = (el) => {
    const r = el.getBoundingClientRect();
    let left = r.left;
    let right = r.right;
    let scrollable = false;
    for (let e = el.parentElement; e && e !== document.documentElement; e = e.parentElement) {
      const ox = getComputedStyle(e).overflowX;
      // Inhalt in scrollbaren Bereichen ist per Wischen erreichbar (eigener Fund „scroll-area“)
      if (/(auto|scroll)/.test(ox)) { scrollable = true; break; }
      if (/(hidden|clip)/.test(ox)) {
        const pr = e.getBoundingClientRect();
        left = Math.max(left, pr.left);
        right = Math.min(right, pr.right);
      }
    }
    if (!scrollable) { left = Math.max(left, 0); right = Math.min(right, vw); }
    return Math.max(0, right - left);
  };
  const cutOff = outer
    .filter((el) => el.matches('button, .p-button, a[href], input, select, textarea, .p-dropdown, [role="button"], [role="tab"]'))
    .map((el) => ({ el, r: el.getBoundingClientRect(), vis: visibleWidth(el) }))
    .filter(({ r, vis }) => vis < r.width - 2)
    .map(({ el, r, vis }) => ({ selector: describe(el), text: label(el), width: Math.round(r.width), visible: Math.round(vis) }));

  // 5. Gestauchte Eingabefelder (schmaler als 80 px)
  const squashed = outer
    .filter((el) => el.matches('input:not([type="checkbox"]):not([type="radio"]), textarea, .p-dropdown, select'))
    .map((el) => ({ el, r: el.getBoundingClientRect() }))
    .filter(({ r }) => r.width < 80)
    .map(({ el, r }) => ({ selector: describe(el), text: (el.getAttribute('placeholder') || label(el)).slice(0, 60), width: Math.round(r.width) }));

  // 6. Horizontal scrollbare Bereiche (Inhalt nur per Wischen erreichbar)
  const scrollAreas = all
    .filter((el) => el !== scope && /(auto|scroll)/.test(getComputedStyle(el).overflowX) && el.scrollWidth > el.clientWidth + 1)
    .slice(0, 15)
    .map((el) => ({
      selector: describe(el), scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
      // Tabellen, Reiterleisten und das Board sind bewusst horizontal scrollbar
      intended: el.matches('.p-datatable-wrapper, .p-datatable-wrapper *, .p-tabview-nav-content, .p-tabmenu-nav-content, .overflow-x-auto, pre, code')
        || Boolean(el.closest('.p-datatable')),
    }));

  const doc = document.documentElement;
  return {
    cutOff: cutOff.slice(0, 25),
    squashed: squashed.slice(0, 25),
    scrollAreas,
    docOverflow: { scrollWidth: doc.scrollWidth, clientWidth: doc.clientWidth, overflow: doc.scrollWidth > doc.clientWidth + 1 },
    overflowing,
    overflowCount: overflowSet.size,
    buttonsTruncated: truncated.slice(0, 25),
    buttonsBrokenWord: brokenWord.slice(0, 25),
    interactiveCount: outer.length,
    smallTargetCount: small.length,
    smallTargets: small.slice(0, 30),
  };
}

// Läuft im Browser: verdeckt Texte und Eingabewerte mit privaten Bezügen, bevor ein Bild entsteht.
function maskPrivate(patterns) {
  const regs = patterns.map((p) => { try { return new RegExp(p, 'i'); } catch { return null; } }).filter(Boolean);
  const hit = (text) => regs.some((r) => r.test(text || ''));
  let count = 0;
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (hit(node.data) && node.parentElement) { node.parentElement.style.filter = 'blur(8px)'; count += 1; }
  }
  for (const input of document.querySelectorAll('input, textarea')) {
    if (hit(input.value)) { input.style.filter = 'blur(8px)'; count += 1; }
  }
  for (const el of document.querySelectorAll('[title], img[alt]')) {
    if (hit(el.getAttribute('title')) || hit(el.getAttribute('alt'))) { el.style.filter = 'blur(8px)'; count += 1; }
  }
  return count;
}

async function settle(page) {
  await page.waitForLoadState('networkidle', { timeout: 8000 }).catch(() => {});
  await page.waitForTimeout(700);
}

export function scenarios(routes, demo) {
  const list = routes.map((route) => ({ id: routeSlug(route), title: route, route, kind: 'page' }));
  const dialog = '.p-dialog, .p-sidebar, .p-menu-overlay, .p-overlaypanel';
  list.push(
    { id: 'dialog-navigation', title: 'Mobile Navigation (Seitenleiste)', route: '/', kind: 'dialog', scope: '.p-sidebar',
      open: async (page) => page.locator('[aria-label="Navigation öffnen"]:visible').click() , mobileOnly: true },
    { id: 'dialog-suche', title: 'Suche (Befehlspalette)', route: '/', kind: 'dialog', scope: '.p-dialog',
      open: async (page) => page.locator('button:visible', { has: page.locator('.pi-search') }).first().click() },
    { id: 'dialog-benutzermenue', title: 'Benutzermenü', route: '/', kind: 'dialog', scope: '.p-menu-overlay', desktopOnly: true,
      open: async (page) => page.locator('.tw-user-btn:visible').first().click() },
  );
  if (demo.taskId) {
    list.push(
      { id: 'dialog-task-detail', title: 'Task-Detail', route: `/tasks?task=${demo.taskId}`, kind: 'dialog', scope: '.p-dialog',
        open: async (page) => page.locator('.p-dialog').first().waitFor({ timeout: 10000 }) },
      { id: 'dialog-automatiklauf', title: 'Automatiklauf (im Task-Detail)', route: `/tasks?task=${demo.taskId}`, kind: 'dialog', scope: '.p-dialog',
        open: async (page) => {
          await page.locator('.p-dialog').first().waitFor({ timeout: 10000 });
          await page.locator('.p-dialog').getByText('Automatiklauf', { exact: true }).first().scrollIntoViewIfNeeded({ timeout: 10000 });
        } },
    );
    if (demo.projectId) {
      list.push({ id: 'dialog-releaseplan', title: 'Releaseplan', kind: 'dialog', scope: '.p-dialog',
        route: `/projects?releasePlanTask=${demo.taskId}&project=${demo.projectId}`,
        open: async (page) => page.locator('.p-dialog').first().waitFor({ timeout: 10000 }) });
    }
  }
  list.push({ id: 'dialog-einstellungen-rollenprofil', title: 'Einstellungen: Rollenprofil bearbeiten', route: '/settings', kind: 'dialog',
    scope: '.p-dialog', open: async (page) => {
      const edit = page.getByRole('button', { name: 'Bearbeiten' }).first();
      await edit.scrollIntoViewIfNeeded({ timeout: 10000 });
      await edit.click();
      await page.locator('.p-dialog').first().waitFor({ timeout: 10000 });
    } });
  return list.map((s) => ({ ...s, dialogSelector: dialog }));
}

async function demoIds(baseUrl) {
  const get = async (path) => {
    try { const r = await fetch(new URL(path, baseUrl)); return r.ok ? r.json() : null; } catch { return null; }
  };
  const tasks = await get('/api/v1/tasks');
  const list = Array.isArray(tasks) ? tasks : tasks?.items || [];
  const task = list.find((t) => t.project_id || t.project) || list[0];
  return { taskId: task?.id || '', projectId: task?.project_id || task?.project || '' };
}

export async function runBrowserAudit({ baseUrl, routes, shotsDir, patterns }) {
  const { chromium } = require(process.env.TW_PLAYWRIGHT_MODULE || 'playwright');
  mkdirSync(shotsDir, { recursive: true });
  const demo = await demoIds(baseUrl);
  const browser = await chromium.launch({ headless: true });
  const results = [];
  try {
    for (const vp of VIEWPORTS) {
      const context = await browser.newContext({
        viewport: { width: vp.width, height: vp.height }, deviceScaleFactor: 1,
        isMobile: vp.mobile, hasTouch: vp.mobile, locale: 'de-DE', serviceWorkers: 'block',
      });
      for (const sc of scenarios(routes, demo)) {
        if ((sc.mobileOnly && !vp.mobile) || (sc.desktopOnly && vp.mobile)) continue;
        const page = await context.newPage();
        const consoleErrors = [];
        const failedRequests = [];
        page.on('pageerror', (e) => consoleErrors.push(String(e?.message || e).slice(0, 200)));
        page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 200)); });
        page.on('requestfailed', (r) => failedRequests.push(`${r.method()} ${new URL(r.url()).pathname} – ${r.failure()?.errorText || 'fehlgeschlagen'}`));
        page.on('response', (r) => {
          const u = new URL(r.url());
          if (r.status() >= 400 && u.pathname.startsWith('/api/')) failedRequests.push(`${r.request().method()} ${u.pathname} – HTTP ${r.status()}`);
        });
        const entry = { id: sc.id, title: sc.title, route: sc.route, kind: sc.kind, viewport: `${vp.width}x${vp.height}`, width: vp.width };
        try {
          await page.goto(new URL(sc.route, baseUrl).toString(), { waitUntil: 'load', timeout: 30000 });
          await settle(page);
          if (sc.open) { await sc.open(page); await settle(page); }
          entry.opened = true;
          entry.metrics = await page.evaluate(measure, { scopeSelector: sc.kind === 'dialog' ? sc.scope : '', minTouch: MIN_TOUCH });
          entry.masked = await page.evaluate(maskPrivate, patterns);
          const file = `${sc.id}-${vp.width}.jpg`;
          const height = await page.evaluate(() => document.documentElement.scrollHeight);
          await page.screenshot({
            path: join(shotsDir, file), type: 'jpeg', quality: 60,
            ...(sc.kind === 'page'
              ? { fullPage: true, clip: { x: 0, y: 0, width: vp.width, height: Math.min(height, MAX_SHOT_HEIGHT) } }
              : {}),
          });
          entry.screenshot = file;
          entry.screenshotCut = sc.kind === 'page' && height > MAX_SHOT_HEIGHT;
        } catch (err) {
          entry.opened = false;
          entry.error = String(err?.message || err).split('\n')[0].slice(0, 200);
        }
        entry.consoleErrors = [...new Set(consoleErrors)];
        entry.failedRequests = [...new Set(failedRequests)];
        results.push(entry);
        console.log(`${entry.viewport} ${sc.id}: ${entry.opened ? 'ok' : `FEHLER ${entry.error}`}`);
        await page.close();
      }
      await context.close();
    }
  } finally {
    await browser.close();
  }
  return { demo: { hasTask: Boolean(demo.taskId), hasProject: Boolean(demo.projectId) }, viewports: VIEWPORTS, results };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const out = await runBrowserAudit({
    baseUrl: process.env.UI_AUDIT_BASE_URL || 'http://127.0.0.1:3000',
    routes: JSON.parse(process.env.UI_AUDIT_ROUTES || '["/"]'),
    shotsDir: process.env.UI_AUDIT_SHOTS || 'screenshots',
    patterns: loadPatterns(process.env.UI_AUDIT_PATTERNS),
  });
  writeFileSync(process.env.UI_AUDIT_RESULT || 'browser.json', JSON.stringify(out, null, 2));
}
