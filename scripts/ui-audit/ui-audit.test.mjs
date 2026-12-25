// TW-512: Tests für die wiederholbare UI-Prüfung (reine Logik, ohne Browser/Backend).
// Aufruf aus frontend/: npm run audit:ui:test
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { VIEWPORTS, routeSlug, loadPatterns } from './browser-audit.mjs';
import {
  pathSegments, openApiOperations, checkApiCall, extractClientCalls, parseRoutes, routeExists,
  extractNavTargets, analyzeSource, settingsFields, unusedSettings,
} from './static-audit.mjs';
import { defaultClass, browserFindings, groupByWidth, applyClass, mobileOverflowPages, renderReport } from './report.mjs';
import { resolveStatic } from './serve.mjs';

test('prüft alle drei geforderten Breiten', () => {
  assert.deepEqual(VIEWPORTS.map((v) => `${v.width}x${v.height}`), ['375x812', '390x844', '1400x900']);
});

test('routeSlug ergibt stabile Dateinamen', () => {
  assert.equal(routeSlug('/'), 'start');
  assert.equal(routeSlug('/code-map'), 'code-map');
  assert.equal(routeSlug('/projects/:id/'), 'projects-id');
});

test('loadPatterns enthält immer private IP-Bereiche und liest Musterdatei ohne Kommentare', () => {
  const dir = mkdtempSync(join(tmpdir(), 'ui-audit-'));
  const file = join(dir, 'p.txt');
  writeFileSync(file, '# Kommentar\ngeheim-host\n\n');
  const patterns = loadPatterns(file);
  assert.ok(patterns.includes('geheim-host'));
  assert.ok(!patterns.some((p) => p.startsWith('#')));
  assert.ok(patterns.some((p) => new RegExp(p).test(['192', '168', '1', '5'].join('.'))));
  assert.equal(loadPatterns(join(dir, 'fehlt.txt')).length, 3);
});

test('API-Abgleich erkennt fehlende Pfade und falsche Methoden', () => {
  const ops = openApiOperations({ paths: {
    '/api/v1/tasks': { get: {}, post: {} },
    '/api/v1/tasks/{task_id}': { get: {}, patch: {} },
  } });
  assert.deepEqual(pathSegments('`/tasks/${id}`'), ['tasks', '{}']);
  assert.equal(checkApiCall({ method: 'GET', segments: ['tasks', '{}'] }, ops), null);
  assert.match(checkApiCall({ method: 'DELETE', segments: ['tasks', '{}'] }, ops), /Methode DELETE/);
  assert.match(checkApiCall({ method: 'GET', segments: ['gibtsnicht'] }, ops), /nicht registriert/);
});

test('extractClientCalls liest Pfad und Methode aus request()', () => {
  const src = "export const a = () => request<X>(`/tasks/${id}`, { method: 'PATCH' });\n";
  const [call] = extractClientCalls(src);
  assert.equal(call.method, 'PATCH');
  assert.deepEqual(call.segments, ['tasks', '{}']);
  assert.equal(call.line, 1);
});

test('Navigation auf nicht vorhandene Route wird erkannt', () => {
  const routes = parseRoutes('<Route path="/" element={<A />} /><Route path="/tasks/:id" element={<B />} />');
  assert.deepEqual(routes, ['/', '/tasks/:id']);
  const targets = extractNavTargets("navigate('/tasks/5'); <Link to=\"/gibtsnicht\" />", 'x.tsx');
  assert.deepEqual(targets.map((t) => [t.pathname, routeExists(t.pathname, routes)]), [['/tasks/5', true], ['/gibtsnicht', false]]);
});

test('analyzeSource meldet leere Handler, Buttons ohne Handler, Deaktivierung und Platzhalter', () => {
  const src = [
    '<Button label="A" onClick={() => {}} />',
    '<Button label="B" />',
    '<InputSwitch checked disabled />',
    '<span>Kommt bald</span>',
  ].join('\n');
  const kinds = analyzeSource(src, 'x.tsx').map((f) => `${f.kind}@${f.line}`);
  assert.ok(kinds.includes('empty-handler@1'));
  assert.ok(kinds.includes('button-without-handler@2'));
  assert.ok(kinds.includes('always-disabled@3'));
  assert.ok(kinds.includes('placeholder-text@4'));
});

test('Einstellungen ohne Leser werden als überflüssig gemeldet', () => {
  const models = 'class SystemSettings(models.Model):\n    used_a = models.IntegerField()\n    unused_b = models.TextField()\n';
  const fields = settingsFields(models);
  assert.deepEqual(fields, ['used_a', 'unused_b']);
  const res = unusedSettings(fields, 'used_a unused_b', [{ path: 'backend/apps/x/service.py', src: 'used_a' }], []);
  assert.deepEqual(res.map((r) => r.snippet), ['unused_b']);
  assert.equal(defaultClass('setting-unused'), 'überflüssig');
});

test('Einstufung: abgeschnittener Button-Text ist nur mobil kaputt, Umstufung per einstufung.json', () => {
  assert.equal(defaultClass('button-truncated', 375), 'kaputt');
  assert.equal(defaultClass('button-truncated', 1400), 'unklar');
  const f = applyClass({ kind: 'button-truncated', minWidth: 375, selector: 'button.x' }, [
    { match: { selector: 'button.x' }, einstufung: 'unklar', notiz: 'Icon-Button' },
  ]);
  assert.equal(f.einstufung, 'unklar');
  assert.equal(f.notiz, 'Icon-Button');
});

const sample = [
  { id: 'tasks', title: '/tasks', route: '/tasks', width: 375, opened: true, screenshot: 'tasks-375.jpg',
    metrics: { docOverflow: { overflow: true, scrollWidth: 420, clientWidth: 375 }, overflowing: [], cutOff: [] },
    consoleErrors: [], failedRequests: ['GET /api/v1/x – HTTP 500'] },
  { id: 'tasks', title: '/tasks', route: '/tasks', width: 390, opened: true, screenshot: 'tasks-390.jpg',
    metrics: { docOverflow: { overflow: true, scrollWidth: 420, clientWidth: 390 } }, consoleErrors: [], failedRequests: [] },
  { id: 'tasks', title: '/tasks', route: '/tasks', width: 1400, opened: true, screenshot: 'tasks-1400.jpg',
    metrics: {}, consoleErrors: [], failedRequests: [] },
];

test('Mobile-Überlauf: jede betroffene Seite wird mit Breiten aufgeführt', () => {
  const pages = mobileOverflowPages(sample);
  assert.equal(pages.length, 1);
  assert.deepEqual(pages[0].widths, [375, 390]);
  const grouped = groupByWidth(browserFindings(sample));
  assert.ok(grouped.some((g) => g.kind === 'failed-request'));
});

test('Bericht enthält Übersicht, Seitenabschnitt mit allen drei Screenshots und Einstufung', () => {
  const md = renderReport({ browser: { results: sample }, staticRes: { findings: [], routes: ['/tasks'] }, overrides: [], generatedAt: '2026-12-24' });
  assert.match(md, /## Übersicht nach Schwere/);
  for (const w of [375, 390, 1400]) assert.ok(md.includes(`screenshots/tasks-${w}.jpg`), `Screenshot ${w} fehlt`);
  assert.match(md, /kaputt/);
});

test('Static-Server liefert nichts außerhalb von dist aus', () => {
  const dist = mkdtempSync(join(tmpdir(), 'ui-dist-'));
  mkdirSync(join(dist, 'assets'));
  writeFileSync(join(dist, 'index.html'), '<html></html>');
  writeFileSync(join(dist, 'assets', 'a.js'), '');
  assert.equal(resolveStatic(dist, '/assets/a.js'), join(dist, 'assets', 'a.js'));
  assert.equal(resolveStatic(dist, '/tasks'), join(dist, 'index.html'));
  assert.equal(resolveStatic(dist, '/../../etc/passwd'), null);
});
