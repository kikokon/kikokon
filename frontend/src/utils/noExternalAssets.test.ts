import { describe, expect, it } from 'vitest';
import html from '../../index.html?raw';

/**
 * Die App läuft im eigenen Netz und soll beim Laden keinen fremden Dienst fragen:
 * Stylesheets, Schriften und Skripte kommen aus dem eigenen Bündel (src/index.css importiert
 * PrimeReact-Theme, Komponenten, Icons und PrimeFlex aus node_modules).
 */
describe('keine Dateien von fremden Diensten', () => {
  it('index.html bindet nichts von außen ein', () => {
    const urls = [...html.matchAll(/(?:href|src)\s*=\s*["']([^"']+)["']/g)].map((m) => m[1]);
    expect(html).toContain('<div id="root">');
    expect(urls).toContain('/src/main.tsx');
    expect(urls.filter((url) => /^(https?:)?\/\//.test(url))).toEqual([]);
  });

  it('beschränkt Bildquellen per Content-Security-Policy auf die eigene Herkunft und data:', () => {
    const document = new DOMParser().parseFromString(html, 'text/html');
    const policy = document.head.querySelector('meta[http-equiv="Content-Security-Policy"]');
    expect(policy?.getAttribute('content')).toBe("img-src 'self' data:");
  });
});
