import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const read = (file) => readFileSync(file);
const source = '../docs/brand/';
const assets = 'public/brand/';

describe('KIKokon Brandkit', () => {
  it('liefert die unveränderten freigegebenen Logos und die lokale Schrift', () => {
    for (const file of ['KIKokon-horizontal-light.svg', 'KIKokon-horizontal-dark.svg', 'KIKokon-Symbol.svg']) {
      expect(read(assets + file).equals(read(source + '01-Logo/' + file))).toBe(true);
    }
    for (const file of ['DM-Sans-Variable.ttf', 'OFL.txt']) {
      expect(read(assets + file).equals(read(source + '03-Typografie/' + file))).toBe(true);
    }
  });

  it('verlinkt Favicon, Apple-Touch und Manifest-Icons in der richtigen Größe', () => {
    const html = read('index.html').toString();
    const manifest = JSON.parse(read('public/manifest.webmanifest').toString());
    expect(manifest.name).toBe('KIKokon');
    expect(manifest.display).toBe('standalone');
    for (const [file, size] of [['favicon-16x16.png', 16], ['favicon-32x32.png', 32], ['apple-touch-icon.png', 180]]) {
      expect(html).toContain('/brand/' + file);
      const png = read(assets + file);
      expect(png.equals(read(source + '02-Icons/' + file))).toBe(true);
      expect(png.readUInt32BE(16)).toBe(size);
      expect(png.readUInt32BE(20)).toBe(size);
    }
    expect(html).toContain('/manifest.webmanifest');
    expect(manifest.icons).toHaveLength(4);
    for (const icon of manifest.icons) {
      const file = icon.src.split('/').pop();
      const png = read('public/' + icon.src);
      expect(png.equals(read(source + '02-Icons/' + file))).toBe(true);
      const [width, height] = icon.sizes.split('x').map(Number);
      expect(png.readUInt32BE(16)).toBe(width);
      expect(png.readUInt32BE(20)).toBe(height);
    }
  });
});
