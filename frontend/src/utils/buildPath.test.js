// @vitest-environment node
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { afterAll, expect, it } from 'vitest';
import { build } from 'vite';
import config from '../../vite.config';

const root = mkdtempSync(join(tmpdir(), 'kikokon-build-'));
afterAll(() => rmSync(root, { recursive: true, force: true }));

it('gebaute Skripte und Stile kennen keine festen Adressen, nur index.html (TW-846)', async () => {
  for (const [name, text] of Object.entries({
    'index.html': '<script type="module" src="/main.js"></script>',
    'main.js': "import './main.css'; import('./later.js').then((m) => m.run());",
    'main.css': '@font-face { font-family: T; src: url("/brand/t.ttf") }',
    'later.js': "import './later.css'; export const run = () => document.title;",
    'later.css': '.later { color: red }',
    'public/brand/t.ttf': 'x',
  })) {
    mkdirSync(dirname(join(root, name)), { recursive: true });
    writeFileSync(join(root, name), text);
  }
  const { output } = await build({
    root, configFile: false, logLevel: 'silent', base: config.base, experimental: config.experimental, build: { write: false },
  });
  const text = (end) => output.filter((file) => file.fileName.endsWith(end)).map((file) => String(file.code ?? file.source)).join('\n');
  expect(text('.html')).toMatch(/src="\/assets\/[^"]+\.js"/);
  expect(text('.css')).toContain('url(../brand/t.ttf)');
  expect(text('.js')).toContain('import.meta.url');
  expect(text('.js') + text('.css')).not.toMatch(/["'`(]\/(assets|brand)?\/?["'`+]|["'`(]\/(assets|brand)\//);
});
