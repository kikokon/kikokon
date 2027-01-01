#!/usr/bin/env node
// TW-313 (D1): Rendert HTML aus Design-Guide-Tokens im Headless-Browser (TW-202) in Zielgröße als PNG.
// Eingabe (stdin, JSON): { html, width, height, deviceScaleFactor?, grayscale?, fullPage? }
// Ausgabe (letzte Zeile JSON): { success, width, height, grayscale, png_b64, error? }
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);

function readStdin() {
  return new Promise((resolve) => {
    let data = '';
    process.stdin.on('data', (chunk) => {
      data += chunk;
    });
    process.stdin.on('end', () => resolve(data));
  });
}

function clampDim(val, fallback) {
  const n = Number(val);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(64, Math.min(4096, Math.round(n)));
}

async function main() {
  const raw = await readStdin();
  const input = JSON.parse(raw || '{}');
  const html = typeof input.html === 'string' ? input.html : '';
  if (!html.trim()) {
    console.log(JSON.stringify({ success: false, error: 'HTML darf nicht leer sein.' }));
    process.exitCode = 1;
    return;
  }
  const width = clampDim(input.width, 800);
  const height = clampDim(input.height, 480);
  const dprRaw = Number(input.deviceScaleFactor ?? 1);
  const deviceScaleFactor = Number.isFinite(dprRaw) ? Math.max(1, Math.min(3, dprRaw)) : 1;
  const grayscale = Boolean(input.grayscale);
  const fullPage = Boolean(input.fullPage);

  const { chromium } = require(process.env.TW_PLAYWRIGHT_MODULE || 'playwright');
  const browser = await chromium.launch({ headless: true });
  try {
    const context = await browser.newContext({
      viewport: { width, height },
      deviceScaleFactor,
    });
    const page = await context.newPage();
    // SSRF- & Offline-Schutz: kein externer Netzwerkzugriff aus gerendertem Entwurfs-HTML.
    await page.route('**/*', (route) => {
      const url = route.request().url();
      if (url.startsWith('data:') || url.startsWith('blob:') || url.startsWith('about:')) {
        return route.continue();
      }
      return route.abort();
    });
    await page.setContent(html, { waitUntil: 'load', timeout: 30000 });
    if (grayscale) {
      await page.addStyleTag({
        content: 'html, body { filter: grayscale(100%) !important; -webkit-filter: grayscale(100%) !important; }',
      });
    }
    const pngBuffer = await page.screenshot({ type: 'png', fullPage });
    console.log(
      JSON.stringify({
        success: true,
        width,
        height,
        grayscale,
        png_b64: pngBuffer.toString('base64'),
      })
    );
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.log(
    JSON.stringify({
      success: false,
      error: String((err && err.message) || err).slice(0, 300),
    })
  );
  process.exitCode = 1;
});
