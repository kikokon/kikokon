import { execSync } from 'node:child_process';
import { cpSync, createReadStream, existsSync, readFileSync, statSync } from 'node:fs';
import { join, normalize, resolve } from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

// Private Prüfbegriffe für die Neutralitätstests (TW-439). Die Datei liegt nur im privaten
// Repository; im öffentlichen Export bleibt die Liste leer.
function readPrivatePatterns(): string {
  const file = new URL('../scripts/public-private-patterns.txt', import.meta.url);
  return existsSync(file) ? readFileSync(file, 'utf-8') : '';
}

// Einzige Quelle der Versionsnummer ist backend/VERSION (TW-503). Das Frontend-Image kopiert die Datei
// dafür nach /backend/VERSION (docker/frontend.Dockerfile); package.json wird per Test synchron gehalten.
function resolveAppVersion(): string {
  try {
    const value = readFileSync(new URL('../backend/VERSION', import.meta.url), 'utf-8').trim();
    if (/^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$/.test(value)) return value;
  } catch {
    // ignore
  }
  return '0.0.0';
}

function resolveAppBuildLabel(): string {
  const appVersion = resolveAppVersion();

  let sha = (process.env.VITE_APP_COMMIT || process.env.GITHUB_SHA || process.env.CI_COMMIT_SHA || '').slice(0, 7);
  if (!sha) {
    try {
      sha = execSync('git rev-parse --short HEAD', { stdio: ['ignore', 'pipe', 'ignore'] })
        .toString()
        .trim();
    } catch {
      sha = '';
    }
  }

  // Der Build-Zeitpunkt steht separat in __APP_BUILT_AT__ und wird zur Laufzeit in der Zeitzone
  // der Instanz formatiert (TW-223, utils/buildStamp.ts).
  return sha ? `v${appVersion} · ${sha}` : `v${appVersion}`;
}

/**
 * Whiteboard (TW-108): Die Zeichenbibliothek lädt ihre Schriften sonst von einem fremden Dienst (esm.sh).
 * Hier kommen sie aus der eigenen Auslieferung unter /excalidraw-assets/ – beim Build kopiert,
 * im Dev-Server direkt aus node_modules.
 */
function excalidrawAssets(): Plugin {
  const source = resolve(__dirname, 'node_modules/@excalidraw/excalidraw/dist/prod/fonts');
  const prefix = '/excalidraw-assets/fonts/';
  let outDir = 'dist';
  return {
    name: 'kikokon-excalidraw-assets',
    configResolved(config) {
      outDir = resolve(config.root, config.build.outDir);
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const path = decodeURIComponent((req.url || '').split('?')[0]);
        if (!path.startsWith(prefix)) return next();
        const file = normalize(join(source, path.slice(prefix.length)));
        if (!file.startsWith(source) || !existsSync(file) || !statSync(file).isFile()) return next();
        res.setHeader('Content-Type', 'font/woff2');
        createReadStream(file).pipe(res);
      });
    },
    closeBundle() {
      if (process.env.VITEST || !existsSync(source) || !existsSync(outDir)) return;
      cpSync(source, join(outDir, 'excalidraw-assets', 'fonts'), { recursive: true });
    },
  };
}

export default defineConfig({
  plugins: [react(), excalidrawAssets()],
  // TW-846: Ein Image für jeden Unterpfad. Skripte und Stile finden ihre Dateien relativ zu sich selbst. Nur index.html
  // behält feste Adressen ab der Wurzel, dort setzt nginx beim Ausliefern den Pfad davor (docker/nginx-base-path.sh).
  experimental: {
    renderBuiltUrl: (_file, { hostType }) => (hostType === 'html' ? undefined : { relative: true }),
  },
  define: {
    __APP_BUILD_LABEL__: JSON.stringify(resolveAppBuildLabel()),
    __APP_BUILT_AT__: JSON.stringify(new Date().toISOString()),
  },
  server: {
    host: '0.0.0.0',
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        // Django vergleicht die Origin mit dem Host einschließlich des Browser-Ports.
        changeOrigin: false,
        // Nennt Django den echten Aufrufer. Sonst gelten Geräte im Netz als lokal und könnten das erste Konto anlegen.
        xfwd: true,
      },
    },
  },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/setupTests.ts',
    env: { KIKOKON_PRIVATE_PATTERNS: readPrivatePatterns() },
    // Große Seiten (z. B. Einstellungen) brauchen auf dem ausgelasteten Worker-Runner mehr als die üblichen 5 s
    testTimeout: 20000,
    coverage: {
      provider: 'v8',
      reporter: ['text-summary', 'json-summary'],
      reportsDirectory: './coverage',
      include: ['src/**/*.{ts,tsx}'],
      exclude: ['src/**/*.test.{ts,tsx}', 'src/setupTests.ts', 'src/**/*.d.ts'],
    },
  },
});
