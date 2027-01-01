import { describe, expect, it } from 'vitest';

/**
 * TW-846: Unter einem Unterpfad darf nichts am Pfad vorbeigehen. Diese Suche findet neue Stellen, die basePath.ts und
 * appStorage.ts umgehen. Schlägt sie an: withBase, appFetch, openAppWindow, appLocalStorage … verwenden. Nur Adressen,
 * die sicher zu einem anderen Dienst gehören, kommen in EXTERNAL.
 */
const files = Object.entries(
  import.meta.glob<string>(['../**/*.{ts,tsx,css}', '!../**/*.test.*', '!../**/*.testutil.*'], { query: '?raw', import: 'default', eager: true }),
).map(([name, text]) => [name.replace(/^\.\.\//, './').replace(/^\.\/([^/]+\.\w+)$/, './utils/$1'), text] as const);

const CENTRAL = ['basePath.ts', 'appStorage.ts'];

/** Regel und Dateien, die sie brechen dürfen */
const RULES: [string, RegExp, string[]][] = [
  ['fetch', /(?<![\w.])(?:window\.|globalThis\.)?fetch\(/, []],
  ['andere Verbindungen', /\b(XMLHttpRequest|EventSource|WebSocket|sendBeacon|importScripts|SharedWorker)\b|new Worker\(/, []],
  ['Browser-Speicher', /\b(localStorage|sessionStorage|indexedDB|BroadcastChannel\()|\bcaches\./, []],
  ['Fenster', /window\.open\(|(?<![\w.])open\(['"`]/, ['ReleasePlanModal.tsx', 'leaveApp.ts', 'ServiceDeskPage.tsx']], // leeres Druckfenster, eigene Adresse, nur https://…
  ['Adresse wechseln', /location\.(assign|replace)\(|(?<!const )\blocation(\.href)?\s*=[^=]/, ['leaveApp.ts']],
  ['Service Worker', /serviceWorker\./, ['webPush.ts']],
  ['vollständige Adresse', /location\.(origin|host)\b/, ['MarkdownViewer.tsx', 'PresentationSettings.tsx', 'ShortKeyField.tsx', 'whiteboard.ts']],
];

/** Feste Pfade zu Dateien und zur API nur direkt in withBase(…) oder appFetch(…) */
const PATH_LITERAL = /['"`(]\/(api|media|brand|assets|excalidraw-assets|sw\.js|manifest)\b/;
const PREFIXED_LITERAL = /\b(withBase|appFetch)\(\s*['"`]\//g;
const PATH_CONSTANTS = ['client.ts', 'webPush.ts']; // API_BASE und SERVICE_WORKER_URL, geprüft in basePath.test.ts
const NOT_LOADED = ['CollaborationHubModal.tsx', 'ServiceDeskPage.tsx', 'theme.css']; // Beispieltext, Anzeige, beim Bau ersetzt

/** Ausdrücke in href={…} und src={…}, die auf andere Dienste zeigen oder data:/blob: sind */
const EXTERNAL = new Set([
  'apexPreview.url', 'app.handbook_url', 'backmerge.url', 'failedRunUrl', 'g.penpot_ref', 'gate.backmerge.url', 'job.result.pr_url',
  'newRunUrl', 'pr.url', 'previewUrl', 'project.git_url', 'project.sbom_report_url', 'pullRequest.url', 'result.url',
  "row.forgejo_issue_url || '#'", 'row.forgejo_pr_url', 'run.pr_url', 'runUrl', 'settings.runbook_url', 'st.target_url',
  'stage.target_url', 't.forgejo_pr_url', 't.pr_url', 'task.forgejo_issue_url', 'task.forgejo_pr_url', 'url.href',
  'latest.run_url', 'img.data_url', 'pendingPreviews[idx]', 'stageUpdateUrl',
]);
const CENTRAL_URL = /withBase\(|brandLogoUrl\(|DEFAULT_BRAND\.|api\.taskPrPreviewUrl\(|^custom \|\| fallback$/;

/** Inhalt der geschweiften Klammern ab `start` */
function braces(text: string, start: number): string {
  let depth = 0;
  for (let i = start; i < text.length; i += 1) {
    if (text[i] === '{') depth += 1;
    if (text[i] === '}' && (depth -= 1) === 0) return text.slice(start + 1, i).trim();
  }
  return text.slice(start);
}

function violations(name: string, source: string): string[] {
  const file = name.split('/').pop() || '';
  if (CENTRAL.includes(file)) return [];
  const text = source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|\s)\/\/.*$/gm, '$1');
  const found = RULES.filter(([, rule, allowed]) => rule.test(text) && !allowed.includes(file)).map(([label]) => label);
  if (PATH_LITERAL.test(text.replace(PREFIXED_LITERAL, '$1(')) && ![...PATH_CONSTANTS, ...NOT_LOADED].includes(file)) found.push('fester Pfad');
  if (/\b(href|src|action|poster)=["']\//.test(text)) found.push('fester Pfad im Attribut');
  for (const match of text.matchAll(/\b(?:href|src|action|poster)=\{/g)) {
    const value = braces(text, match.index + match[0].length - 1);
    if (!EXTERNAL.has(value) && !CENTRAL_URL.test(value)) found.push(`${match[0]}${value}}`);
  }
  return found.map((label) => `${name}: ${label}`);
}

describe('nichts umgeht den Unterpfad', () => {
  it('in allen Quelldateien', () => {
    expect(files.length).toBeGreaterThan(150);
    expect(files.flatMap(([name, text]) => violations(name, text))).toEqual([]);
  });

  it('die Suche findet die üblichen Umgehungen', () => {
    for (const code of [
      "await fetch('/api/v1/x')", 'window.fetch(url)', "localStorage.getItem('a')", 'window.sessionStorage', "new BroadcastChannel('a')",
      "window.open('/tasks', '_blank')", "window.location.href = '/tasks'", "location.assign('/x')", "new EventSource('/x')",
      '<a href="/tasks">', '<a href={`/tasks?task=${id}`}>', '<img src={att.url} />', "const u = '/api/v1/x'", 'url("/brand/x.svg")',
      'navigator.serviceWorker.ready', '`${window.location.origin}/TW-1`',
    ]) {
      expect(violations('./pages/NewPage.tsx', code), code).not.toEqual([]);
    }
    expect(violations('./pages/WhiteboardPage.tsx', "x = '/excalidraw-assets/'; y = withBase('/brand/a')")).not.toEqual([]);
    expect(violations('./pages/NewPage.tsx', "withBase('/brand/a'); appFetch('/api/v1/x')")).toEqual([]);
    expect(violations('./pages/NewPage.tsx', '<img src={withBase(att.url)} /> // fetch(')).toEqual([]);
  });
});
