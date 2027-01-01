#!/usr/bin/env node
// TW-512: Erzeugt docs/ui-audit/BERICHT.md aus den Ergebnissen der Browser- und der statischen Prüfung.
// Aufruf: node report.mjs BROWSER_JSON STATIC_JSON EINSTUFUNG_JSON AUSGABE_MD
// Einstufungen: kaputt / überflüssig / unklar. Regeln stehen in DEFAULT_CLASS; einzelne Funde lassen sich
// in scripts/ui-audit/einstufung.json von Hand umstufen und kommentieren (bleibt bei jedem Lauf erhalten).
// Format (TW-517): [{ "match": { "scenario": "tasks", "selector": "button.x", "width": 375 },
//                    "einstufung": "ok" | "kaputt" | "unklar" | "überflüssig", "begruendung": "…" }]
// Zuordnung siehe applyClass; „notiz“ gilt weiter als Begründung.
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { routeSlug } from './browser-audit.mjs';

export const MOBILE_MAX = 600;
export const SEVERITY = ['kaputt', 'unklar', 'überflüssig'];

const KIND_LABEL = {
  'doc-overflow': 'Seite breiter als der Bildschirm (horizontales Scrollen)',
  'overflow-element': 'Element ragt über den Bildschirmrand',
  'cut-off': 'Bedienelement abgeschnitten',
  'button-truncated': 'Button-Text abgeschnitten',
  'button-broken-word': 'Button-Text bricht mitten im Wort um',
  'button-unnamed': 'Icon-Knopf ohne zugänglichen Namen (aria-label fehlt)',
  'squashed-input': 'Eingabefeld gestaucht (< 80 px)',
  'touch-tiny': 'Touch-Ziel kleiner als 24 × 24 px',
  'touch-small': 'Touch-Ziele kleiner als 44 × 44 px',
  'scroll-area': 'Tabelle/Board nur per horizontalem Wischen erreichbar',
  'scroll-unexpected': 'Bereich unerwartet horizontal scrollbar (Inhalt breiter als der Bildschirm)',
  'console-error': 'Konsolenfehler',
  'failed-request': 'Fehlgeschlagener Request',
  'not-opened': 'Dialog/Seite konnte nicht geöffnet werden',
  'api-missing': 'Frontend ruft Endpunkt auf, den das Backend nicht registriert',
  'dead-route': 'Navigation auf nicht vorhandene Route',
  'empty-handler': 'Leerer Handler',
  'button-without-handler': 'Button ohne Handler',
  'menu-item-without-command': 'Menüpunkt ohne Aktion',
  'always-disabled': 'Dauerhaft deaktiviertes Element',
  'placeholder-text': 'Platzhaltertext',
  'setting-unused': 'Einstellung ohne Wirkung',
};

export function defaultClass(kind, width) {
  const mobile = width !== undefined && width <= MOBILE_MAX;
  switch (kind) {
    case 'button-truncated': return mobile ? 'kaputt' : 'unklar';
    case 'touch-small': case 'scroll-area': case 'not-opened': case 'button-without-handler':
    case 'always-disabled': case 'placeholder-text': return 'unklar';
    case 'setting-unused': return 'überflüssig';
    default: return 'kaputt';
  }
}

// Wandelt die Messwerte je Szenario und Breite in einzelne Funde um.
export function browserFindings(results) {
  const out = [];
  for (const r of results) {
    const base = { scenario: r.id, title: r.title, route: r.route, width: r.width };
    const push = (kind, extra) => out.push({ ...base, kind, ...extra });
    if (!r.opened) { push('not-opened', { detail: r.error || 'unbekannter Fehler', selector: '' }); continue; }
    const m = r.metrics || {};
    if (m.scopeMissing) { push('not-opened', { detail: 'Dialog nicht sichtbar', selector: '' }); continue; }
    if (m.docOverflow?.overflow) {
      push('doc-overflow', { selector: 'html', detail: `scrollWidth ${m.docOverflow.scrollWidth} px > Breite ${m.docOverflow.clientWidth} px` });
    }
    for (const e of m.overflowing || []) push('overflow-element', { selector: e.selector, detail: `${e.text ? `„${e.text}“, ` : ''}rechter Rand bei ${e.right} px` });
    for (const e of m.cutOff || []) push('cut-off', { selector: e.selector, detail: `${e.text ? `„${e.text}“, ` : ''}sichtbar ${e.visible} von ${e.width} px` });
    for (const e of m.buttonsTruncated || []) push('button-truncated', { selector: e.selector, detail: `„${e.text}“ (${e.width} px breit)` });
    for (const e of m.buttonsBrokenWord || []) push('button-broken-word', { selector: e.selector, detail: `„${e.text}“, Wort „${e.word}“` });
    for (const e of m.buttonsUnnamed || []) push('button-unnamed', { selector: e.selector, detail: `${e.icon ? `Icon ${e.icon}, ` : ''}${e.width} px breit` });
    for (const e of m.squashed || []) push('squashed-input', { selector: e.selector, detail: `${e.text ? `„${e.text}“, ` : ''}${e.width} px breit` });
    if (r.width <= MOBILE_MAX) {
      for (const e of (m.smallTargets || []).filter((t) => t.width < 24 || t.height < 24)) {
        push('touch-tiny', { selector: e.selector, detail: `${e.text ? `„${e.text}“, ` : ''}${e.width} × ${e.height} px` });
      }
      if (m.smallTargetCount) {
        const ex = (m.smallTargets || []).slice(0, 5).map((t) => `${t.text || t.selector.split(' > ').pop()} (${t.width}×${t.height})`);
        push('touch-small', { selector: '', detail: `${m.smallTargetCount} von ${m.interactiveCount} Bedienelementen, z. B. ${ex.join(', ')}` });
      }
      for (const e of m.scrollAreas || []) {
        push(e.intended ? 'scroll-area' : 'scroll-unexpected', { selector: e.selector, detail: `Inhalt ${e.scrollWidth} px in ${e.clientWidth} px` });
      }
    }
    for (const e of r.consoleErrors || []) push('console-error', { selector: '', detail: e });
    for (const e of r.failedRequests || []) push('failed-request', { selector: '', detail: e });
  }
  return out;
}

// Gleiche Funde über mehrere Breiten zusammenfassen.
export function groupByWidth(findings) {
  const map = new Map();
  for (const f of findings) {
    const key = [f.scenario, f.kind, f.selector, f.kind === 'touch-small' ? '' : f.detail].join('|');
    const hit = map.get(key);
    if (hit) { hit.widths.push(f.width); hit.minWidth = Math.min(hit.minWidth, f.width); } else {
      map.set(key, { ...f, widths: [f.width], minWidth: f.width });
    }
  }
  return [...map.values()];
}

// Erlaubte Einstufungen in einstufung.json: die Schweregrade plus „ok“ (geprüft, kein Mangel).
export const OVERRIDE_CLASSES = [...SEVERITY, 'ok'];

// Zuordnung eines Eintrags aus einstufung.json: alle Felder in `match` müssen passen (erster Treffer gewinnt).
// Textfelder (scenario, route, kind, selector, detail, file …) als Teilstring; `width` exakt gegen jede
// gemessene Breite des Fundes (TW-517). Begründung: `begruendung` (oder bisher `notiz`).
// Einstufung: kaputt / unklar / überflüssig / ok; fehlt sie oder ist ungültig, gilt die Regel aus defaultClass.
const matchesRule = (finding, match) => Object.entries(match || {}).every(([k, v]) => {
  if (k === 'width') return (finding.widths || [finding.width]).some((w) => w !== undefined && Number(w) === Number(v));
  return String(finding[k] ?? '').includes(String(v));
});

export function applyClass(finding, overrides) {
  const rule = (overrides || []).find((o) => matchesRule(finding, o.match));
  const manual = OVERRIDE_CLASSES.includes(rule?.einstufung) ? rule.einstufung : '';
  return {
    ...finding,
    einstufung: manual || defaultClass(finding.kind, finding.minWidth ?? finding.width),
    notiz: rule?.begruendung || rule?.notiz || '',
  };
}

export function mobileOverflowPages(results) {
  const pages = new Map();
  for (const r of results) {
    if (!r.opened || r.width > MOBILE_MAX || !r.metrics) continue;
    const m = r.metrics;
    const reasons = [];
    if (m.docOverflow?.overflow) reasons.push(`Seite ${m.docOverflow.scrollWidth} px breit`);
    if ((m.overflowing || []).length) reasons.push(`${m.overflowing.length} Element(e) über dem Rand`);
    if ((m.cutOff || []).length) reasons.push(`${m.cutOff.length} Bedienelement(e) abgeschnitten`);
    const unexpected = (m.scrollAreas || []).filter((a) => !a.intended).length;
    if (unexpected) reasons.push(`${unexpected} Bereich(e) unerwartet horizontal scrollbar`);
    if (!reasons.length) continue;
    const entry = pages.get(r.id) || { id: r.id, title: r.title, route: r.route, widths: [], reasons: new Set() };
    entry.widths.push(r.width);
    reasons.forEach((x) => entry.reasons.add(x.replace(/\d+ px breit/, 'breiter als der Bildschirm')));
    pages.set(r.id, entry);
  }
  return [...pages.values()].map((p) => ({ ...p, reasons: [...p.reasons] }));
}

const esc = (s) => String(s ?? '').replace(/\|/g, '\\|').replace(/\n/g, ' ');
const code = (s) => (s ? `\`${String(s).replace(/`/g, "'")}\`` : '');
const widthsText = (w) => [...new Set(w)].sort((a, b) => a - b).join(', ');
const anchor = (id) => `#${id}`;

export function renderReport({ browser, staticRes, overrides, generatedAt, shotsPath = 'screenshots' }) {
  const results = browser.results || [];
  const bFind = groupByWidth(browserFindings(results)).map((f) => applyClass(f, overrides));
  const pageOf = staticRes.pages || {};
  const scenarioIds = [...new Set(results.map((r) => r.id))];
  const filter = browser.filter || {};
  // TW-517: Mit Seitenfilter nur statische Funde der geprüften Seiten und seitenübergreifende Komponenten.
  const sFind = (staticRes.findings || []).map((f) => applyClass({ ...f, scenario: pageOf[f.file]?.[0] ? routeSlug(pageOf[f.file][0]) : 'komponenten' }, overrides))
    .filter((f) => !filter.pages || f.scenario === 'komponenten' || scenarioIds.includes(f.scenario));
  const titleOf = Object.fromEntries(results.map((r) => [r.id, r.title]));
  const routeOf = Object.fromEntries(results.map((r) => [r.id, r.route]));
  const widths = (browser.viewports || []).map((v) => `${v.width}×${v.height}`);
  const L = [];

  L.push('# UI-Prüfung: iPhone-Breiten und nicht funktionale Elemente');
  L.push('');
  L.push(`Stand: ${generatedAt} · erzeugt mit \`npm run audit:ui\` (TW-512) · Breiten: ${widths.join(', ')}`);
  if (filter.pages || filter.widths) {
    L.push('', `Filter: Seiten ${filter.pages ? code(filter.pages) : 'alle'} · Breiten ${filter.widths ? code(filter.widths) : 'alle'} (Teilprüfung, nicht vollständig)`);
  }
  L.push('');
  L.push('Grundlage für die gemeinsame Überarbeitung der Oberfläche. Dieser Bericht behebt nichts; er misst und ordnet ein.');
  L.push('Daten: ausschließlich Demo-Daten aus `python manage.py seed_demo` und `seed_audit.py` in einer temporären Datenbank.');
  L.push('Einstufung: **kaputt** (funktioniert nicht oder ist am iPhone nicht bedienbar), **überflüssig** (ohne Wirkung, kann weg),');
  L.push('**unklar** (gemeinsam entscheiden). Regeln: `scripts/ui-audit/report.mjs`, Umstufungen: `scripts/ui-audit/einstufung.json`.');
  if ([...bFind, ...sFind].some((f) => f.einstufung === 'ok')) L.push('**ok**: per `einstufung.json` geprüft und als in Ordnung eingestuft (zählt nicht als Mangel).');
  L.push('');

  // Übersicht nach Schwere
  const all = [...bFind, ...sFind];
  L.push('## Übersicht nach Schwere');
  L.push('');
  L.push('| Einstufung | Anzahl Funde | Betroffene Seiten/Dialoge |');
  L.push('|---|---|---|');
  for (const sev of OVERRIDE_CLASSES) {
    const list = all.filter((f) => f.einstufung === sev);
    if (sev === 'ok' && !list.length) continue;
    const where = [...new Set(list.map((f) => f.scenario))].map((id) => `[${esc(titleOf[id] || id)}](${anchor(id)})`);
    L.push(`| **${sev}** | ${list.length} | ${where.join(', ') || '–'} |`);
  }
  L.push('');
  L.push('| Einstufung | Seite/Dialog | Breiten | Art | Anzahl | Beispiel |');
  L.push('|---|---|---|---|---|---|');
  const groups = new Map();
  for (const f of all) {
    const key = `${f.einstufung}|${f.scenario}|${f.kind}`;
    const g = groups.get(key) || { ...f, count: 0, widthsAll: [] };
    g.count += 1;
    g.widthsAll.push(...(f.widths || []));
    groups.set(key, g);
  }
  const sorted = [...groups.values()].sort((a, b) => OVERRIDE_CLASSES.indexOf(a.einstufung) - OVERRIDE_CLASSES.indexOf(b.einstufung)
    || String(a.scenario).localeCompare(String(b.scenario)));
  for (const g of sorted) {
    const example = g.file ? `${code(`${g.file}:${g.line}`)} ${esc(g.detail)}` : `${esc(g.detail)}${g.selector ? ` – ${code(g.selector)}` : ''}`;
    L.push(`| ${g.einstufung} | [${esc(titleOf[g.scenario] || g.scenario)}](${anchor(g.scenario)}) | ${widthsText(g.widthsAll) || 'statisch'} | ${KIND_LABEL[g.kind] || g.kind} | ${g.count} | ${example.slice(0, 220)} |`);
  }
  L.push('');

  // Seiten mit Mobile-Überlauf
  const overflow = mobileOverflowPages(results);
  L.push('## Seiten und Dialoge mit Mobile-Überlauf (375 / 390 px)');
  L.push('');
  if (!overflow.length) L.push('Keine Seite mit horizontalem Überlauf gemessen.');
  for (const p of overflow) L.push(`- [${esc(p.title)}](${anchor(p.id)}) (${widthsText(p.widths)} px): ${p.reasons.join('; ')}`);
  L.push('');

  // Nicht funktionale Elemente
  L.push('## Nicht funktionale Elemente (Liste mit Fundstellen)');
  L.push('');
  L.push(`Statisch geprüft: ${staticRes.apiCalls ?? 0} API-Aufrufe gegen die OpenAPI-Beschreibung, ${(staticRes.routes || []).length} Routen,`);
  L.push('Handler von Buttons und Menüpunkten, dauerhaft deaktivierte Schalter, Platzhaltertexte, Einstellungen ohne Leser im Backend.');
  L.push('Im Browser: Konsolenfehler und fehlgeschlagene Requests beim Aufruf jeder Seite.');
  L.push('');
  const functional = [
    ...sFind,
    ...bFind.filter((f) => ['console-error', 'failed-request', 'not-opened'].includes(f.kind)),
  ].sort((a, b) => OVERRIDE_CLASSES.indexOf(a.einstufung) - OVERRIDE_CLASSES.indexOf(b.einstufung));
  const checks = ['api-missing', 'dead-route', 'empty-handler', 'menu-item-without-command', 'setting-unused', 'console-error', 'failed-request'];
  const clean = checks.filter((k) => !functional.some((f) => f.kind === k)).map((k) => KIND_LABEL[k]);
  if (clean.length) L.push(`Ohne Fund: ${clean.join('; ')}.`, '');
  L.push('| Einstufung | Art | Fundstelle | Befund | Notiz |');
  L.push('|---|---|---|---|---|');
  for (const f of functional) {
    const where = f.file ? code(`${f.file}:${f.line}`) : `[${esc(titleOf[f.scenario] || f.scenario)}](${anchor(f.scenario)}) (${widthsText(f.widths)})`;
    L.push(`| ${f.einstufung} | ${KIND_LABEL[f.kind] || f.kind} | ${where} | ${esc(f.detail)}${f.snippet ? ` – ${code(f.snippet.slice(0, 80))}` : ''} | ${esc(f.notiz)} |`);
  }
  if (!functional.length) L.push('| – | – | – | keine Funde | |');
  L.push('');

  // Abschnitt je Seite/Dialog
  L.push('## Seiten und Dialoge im Einzelnen');
  for (const id of scenarioIds) {
    const runs = results.filter((r) => r.id === id);
    L.push('');
    L.push(`<a id="${id}"></a>`);
    L.push(`### ${esc(titleOf[id])}${runs[0].kind === 'dialog' ? ` (Dialog, Aufruf über ${code(routeOf[id])})` : ''}`);
    L.push('');
    L.push(runs.map((r) => (r.screenshot
      ? `[${r.width} px](${shotsPath}/${r.screenshot})${r.screenshotCut ? ' (Bild nach 4000 px gekürzt)' : ''}`
      : `${r.width} px: nicht geöffnet`)).join(' · '));
    L.push('');
    L.push(runs.filter((r) => r.screenshot && r.width <= MOBILE_MAX).slice(0, 1)
      .map((r) => `<img src="${shotsPath}/${r.screenshot}" alt="${esc(titleOf[id])}, ${r.width} px" width="260">`).join(''));
    L.push('');
    L.push('| Breite | Seitenbreite | Über Rand | Abgeschnitten | Button-Text | Gestaucht | Touch < 44 px | Konsole/Requests |');
    L.push('|---|---|---|---|---|---|---|---|');
    for (const r of runs) {
      const m = r.metrics || {};
      if (!r.opened) { L.push(`| ${r.width} | – | – | – | – | – | – | ${esc(r.error)} |`); continue; }
      L.push(`| ${r.width} | ${m.docOverflow?.overflow ? `**${m.docOverflow.scrollWidth}**` : 'ok'} | ${(m.overflowing || []).length} | ${(m.cutOff || []).length} | ${(m.buttonsTruncated || []).length + (m.buttonsBrokenWord || []).length} | ${(m.squashed || []).length} | ${m.smallTargetCount ?? 0}/${m.interactiveCount ?? 0} | ${(r.consoleErrors || []).length}/${(r.failedRequests || []).length} |`);
    }
    const mine = [...bFind.filter((f) => f.scenario === id), ...sFind.filter((f) => f.scenario === id)]
      .sort((a, b) => OVERRIDE_CLASSES.indexOf(a.einstufung) - OVERRIDE_CLASSES.indexOf(b.einstufung));
    L.push('');
    if (!mine.length) { L.push('Keine Funde.'); continue; }
    for (const f of mine) {
      const where = f.file ? code(`${f.file}:${f.line}`) : code(f.selector);
      L.push(`- **${f.einstufung}** · ${KIND_LABEL[f.kind] || f.kind}${f.widths ? ` (${widthsText(f.widths)} px)` : ''}: ${esc(f.detail)}${where ? ` – ${where}` : ''}${f.notiz ? ` – *${esc(f.notiz)}*` : ''}`);
    }
  }

  const comp = sFind.filter((f) => f.scenario === 'komponenten');
  if (comp.length) {
    L.push('', '<a id="komponenten"></a>', '### Seitenübergreifende Komponenten (statisch)', '');
    for (const f of comp) L.push(`- **${f.einstufung}** · ${KIND_LABEL[f.kind] || f.kind}: ${esc(f.detail)} – ${code(`${f.file}:${f.line}`)}${f.notiz ? ` – *${esc(f.notiz)}*` : ''}`);
  }

  L.push('', '## Methode und Grenzen', '');
  L.push('- Überlauf: `scrollWidth > clientWidth` am Dokument; Elemente mit rechtem Rand jenseits der Bildschirmbreite (ohne Inhalte in scrollbaren Containern).');
  L.push('- Abgeschnitten: Bedienelemente, deren sichtbare Breite durch `overflow: hidden/clip` eines Elternelements oder den Bildschirmrand kleiner ist als ihre Breite.');
  L.push('- Button-Text: Text breiter als der Button bei `overflow: hidden` sowie Wörter, deren Zeichen auf zwei Zeilen liegen (Umbrüche an Bindestrich oder Schrägstrich zählen nicht).');
  L.push('- Touch-Ziele: äußerstes Bedienelement kleiner als 44 × 44 px (Apple HIG), unter 24 px gilt als kaputt (WCAG 2.2, 2.5.8). Nur bei 375/390 px gewertet.');
  L.push('- Dialoge werden nur geöffnet, nie abgeschickt. Messungen in Dialogen beziehen sich auf den Dialog; Screenshots von Dialogen zeigen den sichtbaren Ausschnitt.');
  L.push('- Statische Prüfung ist heuristisch: Treffer wie „Button ohne Handler“ sind Hinweise, keine Beweise. Dynamisch zusammengesetzte Pfade werden nur auf ihren festen Teil geprüft.');
  L.push('- Private Bezüge (Prüfmuster des Repositories, private IP-Bereiche) werden vor jedem Screenshot im Bild verwischt. `docs/ui-audit/` ist vom öffentlichen Export ausgeschlossen.');
  L.push('');
  return L.join('\n');
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const [browserPath, staticPath, overridesPath, outPath] = process.argv.slice(2);
  const read = (p, fallback) => (p && existsSync(p) ? JSON.parse(readFileSync(p, 'utf-8')) : fallback);
  const md = renderReport({
    browser: read(browserPath, { results: [] }),
    staticRes: read(staticPath, { findings: [] }),
    overrides: read(overridesPath, []),
    generatedAt: process.env.UI_AUDIT_DATE || new Date().toISOString().slice(0, 10),
  });
  writeFileSync(outPath, md);
  console.log(`Bericht geschrieben: ${outPath}`);
}
