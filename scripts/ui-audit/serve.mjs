#!/usr/bin/env node
// TW-512: Liefert den Frontend-Build (frontend/dist) für die UI-Prüfung aus und leitet /api an das
// Prüf-Backend weiter. Lauscht nur auf 127.0.0.1. Aufruf: node serve.mjs DIST_DIR PORT BACKEND_PORT
import { createReadStream, existsSync, statSync } from 'node:fs';
import { createServer, request } from 'node:http';
import { extname, join, normalize, resolve } from 'node:path';

const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.webmanifest': 'application/manifest+json',
  '.md': 'text/markdown; charset=utf-8',
};

export function resolveStatic(dist, urlPath) {
  const clean = decodeURIComponent(urlPath.split('?')[0]);
  const file = normalize(join(dist, clean));
  if (!file.startsWith(dist)) return null;
  if (existsSync(file) && statSync(file).isFile()) return file;
  // Single-Page-App: unbekannte Pfade ohne Dateiendung liefern index.html
  return extname(clean) ? null : join(dist, 'index.html');
}

export function startServer(dist, port, backendPort) {
  const root = resolve(dist);
  const server = createServer((req, res) => {
    if (req.url.startsWith('/api/')) {
      const upstream = request(
        { host: '127.0.0.1', port: backendPort, path: req.url, method: req.method,
          headers: { ...req.headers, host: `127.0.0.1:${backendPort}` } },
        (up) => { res.writeHead(up.statusCode || 502, up.headers); up.pipe(res); },
      );
      upstream.on('error', () => { res.writeHead(502); res.end('Backend nicht erreichbar'); });
      req.pipe(upstream);
      return;
    }
    const file = resolveStatic(root, req.url);
    if (!file) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'Content-Type': TYPES[extname(file)] || 'application/octet-stream' });
    createReadStream(file).pipe(res);
  });
  return new Promise((ok) => server.listen(port, '127.0.0.1', () => ok(server)));
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const [dist, port, backendPort] = process.argv.slice(2);
  await startServer(dist, Number(port), Number(backendPort));
  console.log(`UI-Prüfung: http://127.0.0.1:${port}/ (API → 127.0.0.1:${backendPort})`);
}
