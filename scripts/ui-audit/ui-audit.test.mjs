// TW-512: Tests für die wiederholbare UI-Prüfung (reine Logik, ohne Browser/Backend).
// Aufruf aus frontend/: npm run audit:ui:test
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  VIEWPORTS, routeSlug, loadPatterns, scenarios, selectViewports, selectScenarios, buttonTextCut, buttonHasName,
  forwardToSocket,
} from './browser-audit.mjs';
import {
  pathSegments, openApiOperations, checkApiCall, extractClientCalls, parseRoutes, routeExists,
  expandSettingsRoutes, extractNavTargets, analyzeSource, settingsFields, unusedSettings, runStaticAudit,
} from './static-audit.mjs';
import { defaultClass, browserFindings, groupByWidth, applyClass, mobileOverflowPages, renderReport, OVERRIDE_CLASSES } from './report.mjs';
import { resolveStatic, startServer } from './serve.mjs';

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

test('Einstellungen: Unterseiten gelten als Route und werden einzeln geprüft (TW-726)', () => {
  const routes = ['/tasks', '/settings/*'];
  assert.equal(routeExists('/settings', routes), true);
  assert.equal(routeExists('/settings/meine/geraete', routes), true);
  assert.equal(routeExists('/settingsx', routes), false);
  assert.deepEqual(expandSettingsRoutes(routes, "{ path: 'meine/geraete' }, { path: 'anwendung/ki' }"),
    ['/tasks', '/settings/meine/geraete', '/settings/anwendung/ki']);
  assert.deepEqual(expandSettingsRoutes(routes, ''), ['/tasks', '/settings']);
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

// TW-517: Filter für Seiten und Breiten, Zuordnung und Begründung in einstufung.json.
test('selectViewports: ohne Filter alle Breiten, sonst nur die gewählten (auch freie Breiten)', () => {
  assert.deepEqual(selectViewports(''), VIEWPORTS);
  assert.deepEqual(selectViewports(undefined), VIEWPORTS);
  assert.deepEqual(selectViewports('390, 375').map((v) => v.width), [375, 390]);
  assert.deepEqual(selectViewports('768'), [{ width: 768, height: 900, mobile: false }]);
  assert.throws(() => selectViewports('abc'), /Ungültige Breite/);
});

// TW-563: Das Automatiklauf-Szenario misst nur das Automatiklauf-Panel, nicht den ganzen Task-Dialog.
test('scenarios: Automatiklauf misst das Panel im Task-Detail, Task-Detail den ganzen Dialog', () => {
  const list = scenarios(['/'], { taskId: '7', projectId: '' });
  const detail = list.find((s) => s.id === 'dialog-task-detail');
  const auto = list.find((s) => s.id === 'dialog-automatiklauf');
  assert.equal(detail.scope, '.p-dialog');
  assert.equal(auto.scope, '.p-dialog [data-testid="automation-panel"]');
  assert.equal(auto.route, detail.route);
});

test('selectScenarios: ohne Filter alle, sonst per Route (inkl. Dialoge der Route) oder Szenario-ID', () => {
  const list = scenarios(['/', '/tasks', '/docs'], { taskId: '7', projectId: '' });
  assert.deepEqual(selectScenarios(list, ''), list);
  const ids = selectScenarios(list, '/tasks').map((s) => s.id);
  assert.deepEqual(ids, ['tasks', 'dialog-task-detail', 'dialog-automatiklauf']);
  const ids2 = selectScenarios(list, 'docs,dialog-suche').map((s) => s.id);
  assert.deepEqual(ids2, ['docs', 'dialog-suche']);
});

test('applyClass: Breite trifft jede Breite einer Gruppe, Begründung wird übernommen', () => {
  const f = { kind: 'touch-tiny', scenario: 'tasks', selector: 'button.x', width: 375, widths: [375, 390], minWidth: 375 };
  const hit = applyClass(f, [{ match: { scenario: 'tasks', selector: 'button.x', width: 390 }, einstufung: 'ok', begruendung: 'bewusst klein' }]);
  assert.equal(hit.einstufung, 'ok');
  assert.equal(hit.notiz, 'bewusst klein');
  assert.equal(applyClass(f, [{ match: { width: 1400 }, einstufung: 'ok' }]).einstufung, 'kaputt');
  assert.equal(applyClass(f, [{ match: { width: 37 }, einstufung: 'ok' }]).einstufung, 'kaputt');
  // ungültige Einstufung fällt auf die Regel zurück, alte Einträge mit notiz bleiben gültig
  assert.equal(applyClass(f, [{ match: { selector: 'button.x' }, einstufung: 'egal' }]).einstufung, 'kaputt');
  assert.equal(applyClass(f, [{ match: { selector: 'button.x' }, einstufung: 'unklar', notiz: 'alt' }]).notiz, 'alt');
});

test('Bericht: als ok eingestufte Funde zählen als ok, nicht als kaputt; ohne Einträge unverändert', () => {
  const plain = renderReport({ browser: { results: sample }, staticRes: { findings: [] }, overrides: [], generatedAt: 'x' });
  assert.doesNotMatch(plain, /\| \*\*ok\*\* \|/);
  const md = renderReport({ browser: { results: sample }, staticRes: { findings: [] }, generatedAt: 'x',
    overrides: [{ match: { kind: 'doc-overflow', scenario: 'tasks', width: 390 }, einstufung: 'ok', begruendung: 'Board scrollt absichtlich' }] });
  // ohne Einträge: 2 × Überlauf (375/390) + 1 fehlgeschlagener Request = 3 kaputt
  assert.match(plain, /\| \*\*kaputt\*\* \| 3 \|/);
  assert.match(md, /\| \*\*ok\*\* \| 1 \|/);
  assert.match(md, /\| \*\*kaputt\*\* \| 2 \|/);
  assert.match(md, /Board scrollt absichtlich/);
});

test('Bericht mit Seitenfilter: statische Funde nur für gewählte Seiten und Komponenten', () => {
  const staticRes = { pages: { 'a.tsx': ['/tasks'], 'b.tsx': ['/docs'] }, findings: [
    { kind: 'empty-handler', file: 'a.tsx', line: 1, detail: 'A' },
    { kind: 'empty-handler', file: 'b.tsx', line: 1, detail: 'B' },
    { kind: 'empty-handler', file: 'c.tsx', line: 1, detail: 'C' },
  ] };
  const md = renderReport({ browser: { results: sample, filter: { pages: '/tasks', widths: '375,390' } }, staticRes, overrides: [], generatedAt: 'x' });
  assert.match(md, /`a\.tsx:1`/);
  assert.match(md, /`c\.tsx:1`/);
  assert.doesNotMatch(md, /`b\.tsx:1`/);
  assert.match(md, /Filter: Seiten `\/tasks`/);
  const all = renderReport({ browser: { results: sample }, staticRes, overrides: [], generatedAt: 'x' });
  assert.match(all, /`b\.tsx:1`/);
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

// TW-522: Einstufung der unklar-Funde für Hauptseiten (/, /tasks, /inbox) bei 375/390 px.
test('einstufung.json: jeder Eintrag ist gültig und hat eine Begründung', () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const overrides = JSON.parse(readFileSync(join(here, 'einstufung.json'), 'utf-8'));
  assert.ok(Array.isArray(overrides) && overrides.length > 0);
  for (const entry of overrides) {
    assert.ok(entry.match && typeof entry.match === 'object' && Object.keys(entry.match).length > 0);
    assert.ok(OVERRIDE_CLASSES.includes(entry.einstufung), `Ungültige Einstufung: ${entry.einstufung}`);
    assert.ok(typeof (entry.begruendung || entry.notiz) === 'string' && (entry.begruendung || entry.notiz).trim().length > 10);
  }
});

test('leeres onHide zählt nur bei Dialogen, die niemand schließen kann, nicht als leerer Handler', () => {
  const kinds = (attrs) => analyzeSource(`<Dialog visible ${attrs} onHide={() => {}}>x</Dialog>`, 'a.tsx').map((f) => f.kind);
  assert.deepEqual(kinds('closable={false} closeOnEscape={false}'), []);
  assert.deepEqual(kinds('closable={false}'), ['empty-handler']);
  assert.deepEqual(kinds('closable={false} closeOnEscape={false} dismissableMask'), ['empty-handler']);
  assert.deepEqual(kinds(''), ['empty-handler']);
});

test('Einstufung erkennt mehrzeilige Funde am Inhalt, unabhängig von der Zeile', () => {
  const src = '\n'.repeat(7) + '<Button\n  icon="pi pi-spinner"\n  disabled\n/>';
  const rules = [{ match: { file: 'a.tsx', snippet: 'icon="pi pi-spinner" disabled' }, einstufung: 'ok', begruendung: 'Ladezustand' }];
  const res = analyzeSource(src, 'a.tsx').map((f) => applyClass(f, rules).einstufung);
  assert.deepEqual(res, ['ok', 'ok']);
});

test('Prüfinstanz ist über den Unix-Socket erreichbar (Browser-Container ohne Netz)', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'ua-'));
  writeFileSync(join(dir, 'index.html'), '<p>Start</p>');
  const socket = join(dir, 's');
  const server = await startServer(dir, 0, 1, socket);
  const probe = await forwardToSocket('http://127.0.0.1:0', socket);
  try {
    const res = await fetch(`http://127.0.0.1:${probe.address().port}/tasks`);
    assert.equal(await res.text(), '<p>Start</p>');
  } finally {
    probe.close();
    server.close();
  }
});

test('scenarios: laufender und angehaltener Automatiklauf nur mit passenden Beispieldaten', () => {
  const ids = (demo) => scenarios(['/'], demo).map((s) => s.id).filter((id) => id.startsWith('dialog-automatiklauf'));
  assert.deepEqual(ids({ taskId: '1' }), ['dialog-automatiklauf']);
  assert.deepEqual(ids({ taskId: '1', runningTaskId: '2', haltedTaskId: '3' }),
    ['dialog-automatiklauf', 'dialog-automatiklauf-laeuft', 'dialog-automatiklauf-haelt']);
});

test('einstufung.json: alle A4-unklar-Funde im Umfang (/, /tasks, /inbox bei 375/390 px) ergeben 0 unklar', () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const repoRoot = resolve(here, '../..');
  const overrides = JSON.parse(readFileSync(join(here, 'einstufung.json'), 'utf-8'));
  const staticFull = runStaticAudit(repoRoot, { paths: {} });
  const staticRes = { ...staticFull, findings: staticFull.findings.filter((f) => f.kind !== 'api-missing') };
  const makeRun = (id, title, route, width, extra = {}) => ({
    id, title, route, width, opened: true, screenshot: `${id}-${width}.jpg`,
    metrics: {
      interactiveCount: 20, smallTargetCount: 10,
      smallTargets: [{ selector: 'button.x', text: 'Aktion', width: 32, height: 32 }],
      ...extra,
    },
    consoleErrors: [], failedRequests: [],
  });
  const a4Results = [];
  for (const w of [375, 390]) {
    a4Results.push(
      makeRun('start', '/', '/', w),
      makeRun('tasks', '/tasks', '/tasks', w, {
        scrollAreas: [{ selector: 'div > div.relative > div.overflow-x-auto', scrollWidth: 1520, clientWidth: w - 16, intended: true }],
      }),
      makeRun('inbox', '/inbox', '/inbox', w),
      makeRun('dialog-navigation', 'Mobile Navigation (Seitenleiste)', '/', w),
      makeRun('dialog-suche', 'Suche (Befehlspalette)', '/', w),
      makeRun('dialog-task-detail', 'Task-Detail', '/tasks?task=1', w),
      makeRun('dialog-automatiklauf', 'Automatiklauf (im Task-Detail)', '/tasks?task=1', w),
    );
  }
  const browser = {
    viewports: selectViewports('375,390'),
    filter: { pages: '/,/tasks,/inbox', widths: '375,390' },
    results: a4Results,
  };
  // TW-560 hat die 2 verschachtelten Buttons auf DashboardPage behoben: 11 statt 13 unklar vor Einstufung.
  const before = renderReport({ browser, staticRes, overrides: [], generatedAt: '2026-12-25' });
  assert.match(before, /\| \*\*unklar\*\* \| 11 \|/);
  const after = renderReport({ browser, staticRes, overrides, generatedAt: '2026-12-25' });
  assert.match(after, /\| \*\*unklar\*\* \| 0 \|/);
  assert.match(after, /\| \*\*kaputt\*\* \| 7 \|/);
  assert.match(after, /\| \*\*ok\*\* \| 4 \|/);
  // Funde außerhalb des Umfangs (z. B. /docs oder 1400 px) bleiben unberührt
  const outOfScope = applyClass({ kind: 'button-without-handler', scenario: 'docs', file: 'frontend/src/pages/DocsTrainingPage.tsx', line: 188 }, overrides);
  assert.equal(outOfScope.einstufung, 'unklar');
  const desktopTruncated = applyClass({ kind: 'button-truncated', scenario: 'tasks', width: 1400, widths: [1400], minWidth: 1400 }, overrides);
  assert.equal(desktopTruncated.einstufung, 'unklar');
});

// TW-561: PrimeReact-Icon-Knöpfe tragen ein unsichtbares „&nbsp;“-Label (visibility: hidden; width: 0).
// Dessen Text ragt über die 0 px hinaus und machte den Knopf (overflow: hidden) scheinbar „abgeschnitten“.
const fakeEl = ({ text = '', classes = [], attrs = {}, scrollWidth = 10, clientWidth = 10, overflowX = 'visible', label = null } = {}) => ({
  textContent: text, scrollWidth, clientWidth, overflowX,
  classList: { contains: (c) => classes.includes(c) },
  getAttribute: (a) => (a in attrs ? attrs[a] : null),
  querySelector: (sel) => (sel === '.p-button-label' ? label : null),
});
const styleOf = (el) => ({ overflowX: el.overflowX });

test('buttonTextCut: reiner Icon-Knopf mit unsichtbarem &nbsp;-Label gilt nicht als abgeschnitten', () => {
  const label = fakeEl({ text: '\u00a0', scrollWidth: 4, clientWidth: 0 });
  const btn = fakeEl({ text: '\u00a0', classes: ['p-button', 'p-button-icon-only'], attrs: { 'aria-label': 'Suche' },
    scrollWidth: 52, clientWidth: 46, overflowX: 'hidden', label });
  assert.equal(buttonTextCut(btn, styleOf), false);
  // auch ohne PrimeReact-Klasse: kein sichtbarer Text, also nichts abzuschneiden
  const plain = fakeEl({ text: ' \u00a0 ', scrollWidth: 52, clientWidth: 46, overflowX: 'hidden' });
  assert.equal(buttonTextCut(plain, styleOf), false);
});

test('buttonTextCut: echter Text, der über den Knopf hinausragt, wird weiter erkannt', () => {
  const label = fakeEl({ text: 'Sehr langer Knopftext', scrollWidth: 180, clientWidth: 120, overflowX: 'hidden' });
  const btn = fakeEl({ text: 'Sehr langer Knopftext', classes: ['p-button'], scrollWidth: 140, clientWidth: 140, label });
  assert.equal(buttonTextCut(btn, styleOf), true);
  const fits = fakeEl({ text: 'OK', classes: ['p-button'], scrollWidth: 60, clientWidth: 60, overflowX: 'hidden',
    label: fakeEl({ text: 'OK', scrollWidth: 20, clientWidth: 20 }) });
  assert.equal(buttonTextCut(fits, styleOf), false);
});

test('buttonHasName: Icon-Knopf braucht aria-label, aria-labelledby, title oder sichtbaren Text', () => {
  assert.equal(buttonHasName(fakeEl({ text: '\u00a0', attrs: { 'aria-label': 'TQL Abfragesprache Hilfe' } })), true);
  assert.equal(buttonHasName(fakeEl({ text: '\u00a0', attrs: { 'aria-labelledby': 'x' } })), true);
  assert.equal(buttonHasName(fakeEl({ text: '\u00a0', attrs: { title: 'Neu laden' } })), true);
  assert.equal(buttonHasName(fakeEl({ text: 'Speichern' })), true);
  assert.equal(buttonHasName(fakeEl({ text: '\u00a0' })), false);
  assert.equal(buttonHasName(fakeEl({ text: '', attrs: { 'aria-label': '  ' } })), false);
});

test('Bericht: Icon-Knopf ohne zugänglichen Namen ist ein eigener Fund (kaputt)', () => {
  const run = { id: 'tasks', title: '/tasks', route: '/tasks', width: 375, opened: true,
    metrics: { buttonsUnnamed: [{ selector: 'div > button.p-button', width: 48 }] }, consoleErrors: [], failedRequests: [] };
  const [f] = browserFindings([run]).filter((x) => x.kind === 'button-unnamed');
  assert.ok(f, 'Fund button-unnamed fehlt');
  assert.equal(defaultClass('button-unnamed', 375), 'kaputt');
  assert.match(renderReport({ browser: { results: [run] }, staticRes: { findings: [], routes: ['/tasks'] }, overrides: [], generatedAt: '2026-12-25' }),
    /Icon-Knopf ohne zugänglichen Namen/);
});

// TW-586: Farbwähler in /settings als Fehlalarm („ok“) eingestuft; /docs hat keinen verschachtelten Button mehr.
test('einstufung.json: stuft die beiden Farbwähler in den Einstellungen als ok ein (TW-586)', () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const overrides = JSON.parse(readFileSync(join(here, 'einstufung.json'), 'utf-8'));
  for (const aria of [
    'Primärfarbe (Buttons, Navigation) auswäh',
    'Akzentfarbe (Hervorhebungen) auswählen',
  ]) {
    for (const width of [375, 390, 1400]) {
      const f = applyClass(
        {
          kind: 'squashed-input',
          scenario: 'settings-anwendung-aussenauftritt',
          selector: `div > div > input.tw-touch-target[aria-label="${aria}"]`,
          width,
          widths: [width],
          minWidth: width,
        },
        overrides,
      );
      assert.equal(f.einstufung, 'ok', `${aria} (${width}px) sollte als ok eingestuft sein`);
      assert.ok(f.notiz.length > 10);
    }
  }
});

test('static-audit: /docs hat keinen Fund „Button ohne Handler“ mehr (TW-586)', () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const repoRoot = resolve(here, '../..');
  const staticFull = runStaticAudit(repoRoot, { paths: {} });
  const docsFindings = staticFull.findings.filter(
    (f) => f.file === 'frontend/src/pages/DocsTrainingPage.tsx' && f.kind === 'button-without-handler',
  );
  assert.deepEqual(docsFindings, []);
});

// TW-587: Wisch-Tabellen (settings, verarbeitungsverzeichnis, compliance, schwachstellen, pulse) als ok eingestuft;
// Karten-Seiten (ai, applications, servicedesk) dürfen NICHT als ok entschuldigt werden.
test('einstufung.json: stuft die fünf Wisch-Tabellen als ok ein und lässt die drei Karten-Seiten unentschuldigt (TW-587)', () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const overrides = JSON.parse(readFileSync(join(here, 'einstufung.json'), 'utf-8'));
  const selector = 'div > div.p-datatable.p-component > div';

  for (const scenario of ['settings-rollen-profile', 'verarbeitungsverzeichnis', 'compliance', 'schwachstellen', 'pulse']) {
    for (const width of [375, 390]) {
      const f = applyClass(
        { kind: 'scroll-area', scenario, selector, width, widths: [width], minWidth: width },
        overrides,
      );
      assert.equal(f.einstufung, 'ok', `${scenario} (${width}px) sollte als ok eingestuft sein`);
      assert.ok(f.notiz.length > 15, `${scenario} braucht eine Begründung`);
    }
  }

  for (const scenario of ['ai', 'applications', 'servicedesk']) {
    for (const width of [375, 390]) {
      const f = applyClass(
        { kind: 'scroll-area', scenario, selector, width, widths: [width], minWidth: width },
        overrides,
      );
      assert.equal(f.einstufung, 'unklar', `${scenario} (${width}px) darf nicht über einstufung.json entschuldigt werden`);
    }
  }
});
