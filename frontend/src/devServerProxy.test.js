// @vitest-environment node
import { createServer as createBackend } from 'node:http';
import { createServer, loadConfigFromFile } from 'vite';
import { afterEach, expect, it } from 'vitest';

let backend;
let vite;

afterEach(async () => {
  await vite?.close();
  await new Promise((done) => (backend ? backend.close(done) : done(undefined)));
});

it('nennt dem Backend die Adresse des Aufrufers, auch hinter einer gefälschten', async () => {
  const seen = [];
  backend = createBackend((request, response) => {
    seen.push(request.headers);
    response.end('ok');
  });
  await new Promise((done) => backend.listen(0, '127.0.0.1', done));
  const loaded = await loadConfigFromFile({ command: 'serve', mode: 'development' }, 'vite.config.ts');
  const proxy = loaded.config.server.proxy['/api'];
  vite = await createServer({
    configFile: false,
    logLevel: 'silent',
    optimizeDeps: { noDiscovery: true },
    server: {
      host: '127.0.0.1', port: 0, ws: false, watch: null,
      proxy: { '/api': { ...proxy, target: `http://127.0.0.1:${backend.address().port}` } },
    },
  });
  await vite.listen();
  const url = `http://127.0.0.1:${vite.httpServer.address().port}/api/v1/health`;

  await fetch(url);
  await fetch(url, { headers: { 'X-Forwarded-For': '192.0.2.7' } });

  // Ohne diese Angabe hielte das Backend jeden Aufruf aus dem Netz für einen lokalen.
  expect(seen[0]['x-forwarded-for']).toMatch(/127\.0\.0\.1$/);
  expect(seen[1]['x-forwarded-for']).toMatch(/^192\.0\.2\.7,.*127\.0\.0\.1$/);
});
