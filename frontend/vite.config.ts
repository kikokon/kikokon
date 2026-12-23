import { execSync } from 'node:child_process';
import { cpSync, createReadStream, existsSync, readFileSync, statSync } from 'node:fs';
import { join, normalize, resolve } from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { formatBuildStamp } from './src/utils/buildStamp';

// Private Prüfbegriffe für die Neutralitätstests (TW-439). Die Datei liegt nur im privaten
// Repository; im öffentlichen Export bleibt die Liste leer.
function readPrivatePatterns(): string {
  const file = new URL('../scripts/public-private-patterns.txt', import.meta.url);
  return existsSync(file) ? readFileSync(file, 'utf-8') : '';
}

function resolveAppBuildLabel(): string {
  let pkgVersion = '1.0.0';
  try {
    const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf-8'));
    if (pkg?.version) pkgVersion = pkg.version;
  } catch {
    // ignore
  }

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

  const stamp = formatBuildStamp(new Date());
  return sha ? `v${pkgVersion} · ${sha} (${stamp})` : `v${pkgVersion} (${stamp})`;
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
  define: {
    __APP_BUILD_LABEL__: JSON.stringify(resolveAppBuildLabel()),
  },
  server: {
    host: '0.0.0.0',
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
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
