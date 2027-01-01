#!/usr/bin/env node
// TW-512: Statische Funktionsprüfung der Oberfläche. Liest nur Quelltext (frontend/src, backend) und die
// OpenAPI-Beschreibung des Backends; ändert nichts. Aufruf:
//   node static-audit.mjs REPO_ROOT OPENAPI_JSON AUSGABE_JSON
// Ergebnis: { routes, apiCalls, findings: [{ kind, file, line, detail, snippet }] }
import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { join, relative } from 'node:path';

const SKIP_FILE = /\.(test|spec)\.[jt]sx?$|setupTests\.ts$|\.d\.ts$/;

export function lineOf(source, index) {
  let line = 1;
  for (let i = 0; i < index && i < source.length; i += 1) if (source[i] === '\n') line += 1;
  return line;
}

// Überspringt ab `i` (Position des öffnenden Anführungszeichens) einen String oder Template-Literal
// samt verschachtelter `${ … }`-Ausdrücke und gibt die Position nach dem schließenden Zeichen zurück.
export function skipString(src, i) {
  const quote = src[i];
  let j = i + 1;
  while (j < src.length) {
    const c = src[j];
    if (c === '\\') { j += 2; continue; }
    if (c === quote) return j + 1;
    if (quote === '`' && c === '$' && src[j + 1] === '{') {
      j = skipBalanced(src, j + 1, '{', '}');
      continue;
    }
    if (quote !== '`' && c === '\n') return j;
    j += 1;
  }
  return j;
}

// Ab `i` (Position der öffnenden Klammer) bis hinter die passende schließende Klammer.
export function skipBalanced(src, i, open, close) {
  let depth = 0;
  let j = i;
  while (j < src.length) {
    const c = src[j];
    if (c === '"' || c === "'" || c === '`') { j = skipString(src, j); continue; }
    if (c === '/' && src[j + 1] === '/') { j = src.indexOf('\n', j); if (j < 0) return src.length; continue; }
    if (c === '/' && src[j + 1] === '*') { j = src.indexOf('*/', j) + 2; if (j < 2) return src.length; continue; }
    if (c === open) depth += 1;
    else if (c === close) { depth -= 1; if (depth === 0) return j + 1; }
    j += 1;
  }
  return j;
}

// Zerlegt ein String-/Template-Literal in Teile [{ text } | { expr }].
export function literalParts(literal) {
  const quote = literal[0];
  const body = literal.slice(1, -1);
  if (quote !== '`') return [{ text: body }];
  const parts = [];
  let buf = '';
  let i = 0;
  while (i < body.length) {
    if (body[i] === '\\') { buf += body.slice(i, i + 2); i += 2; continue; }
    if (body[i] === '$' && body[i + 1] === '{') {
      if (buf) parts.push({ text: buf });
      buf = '';
      const end = skipBalanced(body, i + 1, '{', '}');
      parts.push({ expr: body.slice(i + 2, end - 1).trim() });
      i = end;
      continue;
    }
    buf += body[i];
    i += 1;
  }
  if (buf) parts.push({ text: buf });
  return parts;
}

// Wandelt ein Pfad-Literal in Segmente um: Literal, '{}' (ein Segment) oder '**' (beliebig viele).
// Abfrageteile (`?…` oder ein Ausdruck, der selbst ein '?'-Literal erzeugt) werden abgeschnitten.
export function pathSegments(literal, { stripPrefix = '' } = {}) {
  let parts = literalParts(literal);
  if (parts[0]?.expr === 'API_BASE') parts = parts.slice(1);
  let path = '';
  for (let idx = 0; idx < parts.length; idx += 1) {
    const part = parts[idx];
    if ('text' in part) {
      const q = part.text.search(/[?#]/);
      if (q >= 0) { path += part.text.slice(0, q); break; }
      path += part.text;
      continue;
    }
    const isLast = idx === parts.length - 1;
    const atSegmentStart = path === '' || path.endsWith('/');
    if (isLast && !atSegmentStart && /['"`]\?|`\?/.test(part.expr)) break; // `${q ? `?${q}` : ''}`
    if (isLast && /^\s*\w+\s*\?\s*`\?/.test(part.expr)) break;
    if (path === '' && idx === 0) { path += '\u0000**'; continue; } // führender Ausdruck: Basispfad
    path += '\u0000';
  }
  if (stripPrefix && path.startsWith(stripPrefix)) path = path.slice(stripPrefix.length);
  return path
    .split('/')
    .filter(Boolean)
    .map((s) => (s === '\u0000**' ? '**' : s.includes('\u0000') ? '{}' : s));
}

export function openApiOperations(openapi, prefix = '/api/v1') {
  const ops = [];
  for (const [path, methods] of Object.entries(openapi.paths || {})) {
    const rel = path.startsWith(prefix) ? path.slice(prefix.length) : path;
    const segments = rel.split('/').filter(Boolean).map((s) => (/^\{.+\}$/.test(s) ? '{}' : s));
    for (const method of Object.keys(methods)) {
      if (['get', 'post', 'put', 'patch', 'delete'].includes(method)) {
        ops.push({ path, method: method.toUpperCase(), segments, trailingSlash: rel.endsWith('/') && rel !== '/' });
      }
    }
  }
  return ops;
}

function segmentsMatch(call, api) {
  if (call.length === 0) return api.length === 0;
  if (call[0] === '**') {
    for (let k = 1; k <= api.length; k += 1) if (segmentsMatch(call.slice(1), api.slice(k))) return true;
    return false;
  }
  if (api.length === 0) return false;
  const ok = call[0] === '{}' || api[0] === '{}' || call[0] === api[0];
  return ok && segmentsMatch(call.slice(1), api.slice(1));
}

// Liefert null, wenn das Backend den Aufruf registriert, sonst einen Hinweistext.
export function checkApiCall(call, ops) {
  const candidates = ops.filter((op) => segmentsMatch(call.segments, op.segments));
  if (!candidates.length) return 'Pfad im Backend (OpenAPI) nicht registriert';
  if (call.method === '*') return null;
  if (!candidates.some((op) => op.method === call.method)) {
    const methods = [...new Set(candidates.map((op) => op.method))].join(', ');
    return `Methode ${call.method} nicht registriert (Backend: ${methods})`;
  }
  return null;
}

// Aufrufe `request<…>(PFAD, { method: … })` sowie `fetch(`${API_BASE}…`)` in client.ts.
export function extractClientCalls(src, file = 'frontend/src/api/client.ts') {
  const calls = [];
  const re = /\b(request|fetch)\s*(?=[<(])/g;
  let m;
  while ((m = re.exec(src))) {
    let i = m.index + m[0].length;
    if (src[i] === '<') i = skipBalanced(src, i, '<', '>');
    if (src[i] !== '(') continue;
    const end = skipBalanced(src, i, '(', ')');
    const args = src.slice(i + 1, end - 1).trim();
    const quote = args[0];
    if (!['"', "'", '`'].includes(quote)) continue;
    const litEnd = skipString(args, 0);
    const literal = args.slice(0, litEnd);
    if (m[1] === 'fetch' && !literal.startsWith('`${API_BASE}')) continue;
    if (m[1] === 'request' && src.slice(m.index - 9, m.index).includes('function')) continue;
    const rest = args.slice(litEnd);
    const method = (rest.match(/method:\s*['"](\w+)['"]/) || [, 'GET'])[1].toUpperCase();
    calls.push({ file, line: lineOf(src, m.index), method, raw: literal, segments: pathSegments(literal) });
  }
  return calls;
}

// Weitere Literale mit '/api/v1/…' im Frontend (z. B. direkte fetch-Aufrufe oder Download-Links).
export function extractRawApiLiterals(src, file) {
  const calls = [];
  const re = /(['"`])\/api\/v1\//g;
  let m;
  while ((m = re.exec(src))) {
    const literal = src.slice(m.index, skipString(src, m.index));
    const before = src.slice(Math.max(0, m.index - 40), m.index);
    if (/placeholder\s*=\s*$/.test(before)) continue; // Eingabehilfe, kein Aufruf
    const after = src.slice(m.index + literal.length, m.index + literal.length + 120);
    const method = (after.match(/method:\s*['"](\w+)['"]/) || [, '*'])[1].toUpperCase();
    calls.push({ file, line: lineOf(src, m.index), method, raw: literal,
      segments: pathSegments(literal, { stripPrefix: '/api/v1' }) });
  }
  return calls;
}

export function parseRoutes(appSource) {
  return [...appSource.matchAll(/<Route\s+path="([^"]+)"/g)].map((m) => m[1]);
}

// Die Einstellungen haben je Bereich eine Unterseite. Ihre Adressen stehen in components/settings/settingsAreas.ts.
export function expandSettingsRoutes(routes, areasSource) {
  const areas = [...areasSource.matchAll(/\bpath: '([^']+)'/g)].map((m) => `/settings/${m[1]}`);
  return routes.flatMap((route) => (route === '/settings/*' && areas.length ? areas : [route.replace(/\/\*$/, '')]));
}

// Seitendatei → Routen, z. B. { 'frontend/src/pages/TasksPage.tsx': ['/tasks'] }
export function pageFiles(appSource) {
  const imports = Object.fromEntries(
    [...appSource.matchAll(/import\s*\{\s*(\w+)\s*\}\s*from\s*'\.\/(pages\/\w+)'/g)].map((m) => [m[1], `frontend/src/${m[2]}.tsx`]),
  );
  const map = {};
  for (const m of appSource.matchAll(/<Route\s+path="([^"]+)"\s+element=\{<(\w+)/g)) {
    const file = imports[m[2]];
    if (file) (map[file] = map[file] || []).push(m[1]);
  }
  return map;
}

// Navigationsziele: navigate('…'), to="…", to={`…`}, to: '…', href="/…", url: '/…'.
export function extractNavTargets(src, file) {
  const out = [];
  const re = /(?:\bnavigate\(\s*|\bto=\{?\s*|\bto:\s*|\bhref=\{?\s*|\burl:\s*|\bwindow\.location\.href\s*=\s*)(['"`])/g;
  let m;
  while ((m = re.exec(src))) {
    const start = m.index + m[0].length - 1;
    const literal = src.slice(start, skipString(src, start));
    const parts = literalParts(literal);
    const first = parts[0];
    if (!first || !('text' in first) || !first.text.startsWith('/') || first.text.startsWith('//')) continue;
    if (first.text.startsWith('/api/') || first.text.startsWith('/excalidraw-assets/')) continue;
    let pathname = first.text.split(/[?#]/)[0];
    const complete = parts.length === 1 || /[?#]/.test(first.text);
    if (!complete) {
      if (/[?#]/.test(first.text)) pathname = first.text.split(/[?#]/)[0];
      else continue; // dynamischer Pfad, nicht statisch prüfbar
    }
    out.push({ file, line: lineOf(src, m.index), target: literal, pathname: pathname.replace(/\/$/, '') || '/' });
  }
  return out;
}

export function routeExists(pathname, routes) {
  return routes.some((route) => {
    if (route === '*') return true;
    if (route.endsWith('/*')) return pathname === route.slice(0, -2) || pathname.startsWith(route.slice(0, -1));
    const pattern = new RegExp(`^${route.replace(/:[^/]+/g, '[^/]+').replace(/\/$/, '')}$`);
    return pattern.test(pathname) || (route === '/' && pathname === '/');
  });
}

// Liest ab '<' einen JSX-Starttag (bis zum '>' außerhalb von Klammern) und gibt das Ende zurück.
export function readJsxTag(src, i) {
  let j = i + 1;
  while (j < src.length) {
    const c = src[j];
    if (c === '"' || c === "'" || c === '`') { j = skipString(src, j); continue; }
    if (c === '{') { j = skipBalanced(src, j, '{', '}'); continue; }
    if (c === '>') return j + 1;
    j += 1;
  }
  return j;
}

const EMPTY_HANDLER = /\b(on[A-Z]\w*|command)\s*[=:]\s*\{?\s*(?:\(\s*[\w\s,:{}]*\)|\w+)\s*=>\s*(?:\{\s*\}|undefined|null|void 0)\s*\}?/g;
const PLACEHOLDER = /kommt bald|demnächst verfügbar|coming soon|noch nicht implementiert|nicht implementiert|not implemented|noch nicht verfügbar|lorem ipsum/gi;
// TODO ist zugleich ein Task-Status; als Platzhalter zählt es nur in Kommentaren.
const COMMENT_TODO = /(?:\/\/|\/\*|^\s*\*)[^\n]*?\b(TODO|FIXME)\b/gm;
const HANDLER_ATTR = /\b(onClick|onMouseDown|onPointerDown|onKeyDown|onTouchStart)=|\btype=["']submit["']|\{\s*\.\.\.|\bhref=|\burl=/;
const MENU_COMPONENTS = /<(Menu|TieredMenu|ContextMenu|SplitButton|Menubar|SpeedDial|PanelMenu|MegaMenu)\b/;

// PrimeReact verlangt onHide auch bei Dialogen, die niemand schließen kann (kein ✕, kein Escape, kein Klick daneben),
// z. B. bei der Ersteinrichtung. Der Handler wird dort nie aufgerufen, ist also kein totes Bedienelement.
function isUnclosableDialog(src, index) {
  const start = src.lastIndexOf('<Dialog', index);
  if (start < 0) return false;
  const tag = src.slice(start, readJsxTag(src, start));
  return start + tag.length > index && /\bclosable=\{\s*false\s*\}/.test(tag) && /\bcloseOnEscape=\{\s*false\s*\}/.test(tag)
    && !/\bdismissableMask(?!=\{\s*false\s*\})/.test(tag);
}

export function analyzeSource(src, file) {
  const findings = [];
  // snippet in einer Zeile: einstufung.json erkennt Funde daran auch dann wieder, wenn sich Zeilennummern verschieben
  const add = (kind, index, detail) => findings.push({
    kind, file, line: lineOf(src, index), detail, snippet: src.slice(index, index + 160).replace(/\s+/g, ' ').trim().slice(0, 120),
  });

  for (const m of src.matchAll(EMPTY_HANDLER)) {
    if (m[1] === 'onHide' && isUnclosableDialog(src, m.index)) continue;
    add('empty-handler', m.index, `Leerer Handler (${m[1]})`);
  }

  for (const m of src.matchAll(/<Button\b/g)) {
    const tag = src.slice(m.index, readJsxTag(src, m.index));
    if (!HANDLER_ATTR.test(tag)) {
      const before = src.slice(Math.max(0, m.index - 300), m.index);
      const inLink = before.lastIndexOf('<Link') > before.lastIndexOf('</Link>');
      add('button-without-handler', m.index, inLink
        ? 'Button ohne eigenen Handler, in <Link> verschachtelt (nur Navigation, verschachteltes Bedienelement)'
        : 'Button ohne onClick/type="submit"');
    }
    if (/\sdisabled(?=[\s/>])|disabled=\{\s*true\s*\}/.test(tag)) add('always-disabled', m.index, 'Button dauerhaft deaktiviert');
  }
  for (const m of src.matchAll(/<(InputSwitch|Checkbox|ToggleButton|TriStateCheckbox|Dropdown|InputText|InputNumber)\b/g)) {
    const tag = src.slice(m.index, readJsxTag(src, m.index));
    if (/\sdisabled(?=[\s/>])|disabled=\{\s*true\s*\}/.test(tag)) add('always-disabled', m.index, `${m[1]} dauerhaft deaktiviert`);
  }

  if (MENU_COMPONENTS.test(src)) {
    for (const m of src.matchAll(/\bmodel=\{\s*(\w+)\s*\}/g)) {
      const def = new RegExp(`\\b${m[1]}\\b[^=\\n]*=\\s*(?:useMemo\\(\\s*\\(\\)\\s*=>\\s*)?\\[`).exec(src);
      if (!def) continue;
      const arrStart = def.index + def[0].length - 1;
      const arr = src.slice(arrStart, skipBalanced(src, arrStart, '[', ']'));
      for (const obj of arr.matchAll(/\{[^{}]*\blabel\s*:[^{}]*\}/g)) {
        if (!/\b(command|url|items|template|separator)\s*:/.test(obj[0])) {
          add('menu-item-without-command', arrStart + obj.index, 'Menüpunkt ohne command/url/items');
        }
      }
    }
  }

  for (const m of src.matchAll(COMMENT_TODO)) {
    add('placeholder-text', m.index + m[0].length - m[1].length, `Platzhalter „${m[1]}“ (Kommentar)`);
  }
  for (const m of src.matchAll(PLACEHOLDER)) {
    const lineStart = src.lastIndexOf('\n', m.index) + 1;
    const line = src.slice(lineStart, src.indexOf('\n', m.index));
    add('placeholder-text', m.index, `Platzhaltertext „${m[0]}“${/^\s*(\/\/|\*|\/\*)/.test(line) ? ' (Kommentar)' : ''}`);
  }
  return findings;
}

// SystemSettings-Felder aus models.py (nur die Klasse SystemSettings).
export function settingsFields(modelsSource) {
  const start = modelsSource.indexOf('class SystemSettings(');
  if (start < 0) return [];
  const next = modelsSource.indexOf('\nclass ', start + 10);
  const body = modelsSource.slice(start, next < 0 ? undefined : next);
  return [...body.matchAll(/^ {4}([a-z][a-z0-9_]*)\s*=\s*models\.\w+\(/gm)].map((m) => m[1]);
}

const BACKEND_IGNORED = /(\/migrations\/|\/tests[^/]*\.py$|\/tests\/|system_settings\/(models|schemas)\.py$)/;

// Einstellungen, die SettingsPage.tsx anbietet, die aber weder im Backend (außer Modell, Schema,
// Migration, Tests) noch an anderer Stelle im Frontend gelesen werden.
export function unusedSettings(fields, settingsPageSrc, backendFiles, frontendFiles) {
  const result = [];
  for (const field of fields) {
    const word = new RegExp(`\\b${field}\\b`);
    const pageIdx = settingsPageSrc.search(word);
    if (pageIdx < 0) continue;
    const readers = backendFiles.filter((f) => !BACKEND_IGNORED.test(f.path) && word.test(f.src));
    const backendReaders = readers.filter((f) => !/system_settings\/router\.py$/.test(f.path));
    const frontReaders = frontendFiles.filter((f) => !/SettingsPage\.tsx$|components\/settings\//.test(f.path) && word.test(f.src));
    if (backendReaders.length || frontReaders.length) continue;
    result.push({
      kind: 'setting-unused',
      file: 'frontend/src/components/settings/settingsForm.tsx',
      line: lineOf(settingsPageSrc, pageIdx),
      detail: readers.length
        ? `Einstellung „${field}“ wird nur im Einstellungs-Router verarbeitet, nirgends sonst gelesen`
        : `Einstellung „${field}“ wird im Backend nirgends gelesen`,
      snippet: field,
    });
  }
  return result;
}

function walk(dir, filter, base) {
  const out = [];
  for (const name of readdirSync(dir)) {
    if (['node_modules', '__pycache__', 'dist', 'coverage', 'venv', '.venv', 'data'].includes(name)) continue;
    const full = join(dir, name);
    if (statSync(full).isDirectory()) out.push(...walk(full, filter, base));
    else if (filter(name)) out.push({ path: relative(base, full).split('\\').join('/'), src: readFileSync(full, 'utf-8') });
  }
  return out;
}

export function runStaticAudit(repoRoot, openapi) {
  const front = walk(join(repoRoot, 'frontend', 'src'), (n) => /\.(tsx?|mjs)$/.test(n) && !SKIP_FILE.test(n), repoRoot);
  const back = walk(join(repoRoot, 'backend'), (n) => n.endsWith('.py'), repoRoot);
  const appSource = front.find((f) => f.path === 'frontend/src/App.tsx')?.src || '';
  const routes = parseRoutes(appSource);
  const ops = openApiOperations(openapi);
  const findings = [];
  const apiCalls = [];
  for (const f of front) {
    findings.push(...analyzeSource(f.src, f.path));
    for (const nav of extractNavTargets(f.src, f.path)) {
      if (!routeExists(nav.pathname, routes)) {
        findings.push({ kind: 'dead-route', file: nav.file, line: nav.line,
          detail: `Navigation auf ${nav.pathname}, Route im Router nicht vorhanden`, snippet: nav.target });
      }
    }
    const calls = f.path.endsWith('api/client.ts')
      ? extractClientCalls(f.src, f.path)
      : extractRawApiLiterals(f.src, f.path);
    for (const call of calls) {
      apiCalls.push(call);
      const problem = checkApiCall(call, ops);
      if (problem) {
        findings.push({ kind: 'api-missing', file: call.file, line: call.line,
          detail: `${call.method === '*' ? '' : `${call.method} `}/${call.segments.join('/')}: ${problem}`, snippet: call.raw });
      }
    }
  }
  const models = back.find((f) => f.path === 'backend/apps/system_settings/models.py');
  const page = front.find((f) => f.path === 'frontend/src/components/settings/settingsForm.tsx');
  const areas = front.find((f) => f.path === 'frontend/src/components/settings/settingsAreas.ts')?.src || '';
  if (models && page) findings.push(...unusedSettings(settingsFields(models.src), page.src, back, front));
  return { routes: expandSettingsRoutes(routes, areas), pages: pageFiles(appSource), apiCalls: apiCalls.length, findings };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const [repoRoot, openapiPath, outPath] = process.argv.slice(2);
  const result = runStaticAudit(repoRoot, JSON.parse(readFileSync(openapiPath, 'utf-8')));
  writeFileSync(outPath, JSON.stringify(result, null, 2));
  console.log(`Statische Prüfung: ${result.findings.length} Funde, ${result.apiCalls} API-Aufrufe, ${result.routes.length} Routen.`);
}
