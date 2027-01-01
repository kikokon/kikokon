import { describe, expect, it } from 'vitest';
import {
  DEFAULT_BRAND,
  applyBranding,
  brandLogoUrl,
  brandProductName,
  brandingCssVars,
  mix,
  primaryScale,
  readableTextOn,
} from './branding';

describe('branding', () => {
  it('leitet die Farbskala aus der Primärfarbe ab', () => {
    const scale = primaryScale('#6142c4');
    expect(scale['500']).toBe('#6142C4');
    expect(scale['50']).toBe(mix('#6142C4', 0.92));
    expect(scale['900']).toBe(mix('#6142C4', -0.72));
    expect(mix('#000000', 1)).toBe('#FFFFFF');
    expect(mix('#FFFFFF', -1)).toBe('#000000');
  });

  it('wählt eine lesbare Textfarbe', () => {
    expect(readableTextOn('#6142C4')).toBe('#FFFFFF');
    expect(readableTextOn('#FFE680')).toBe('#23263A');
  });

  it('fällt bei ungültigen Werten auf die Standardfarben zurück', () => {
    const vars = brandingCssVars({ brand_primary_color: 'violett', brand_accent_color: '' });
    expect(vars['--primary-color']).toBe(DEFAULT_BRAND.primaryColor);
    expect(vars['--accent-color']).toBe(DEFAULT_BRAND.accentColor);
    expect(brandLogoUrl({})).toBe(DEFAULT_BRAND.logoUrl);
    expect(brandProductName({ brand_product_name: '  ' })).toBe('KIKokon');
  });

  it('setzt CSS-Variablen, Favicon und Titel am Dokument', () => {
    document.head.innerHTML = '<link rel="icon" type="image/svg+xml" sizes="any" href="/brand/favicon.svg"><meta name="theme-color" content="#603FC2">';
    applyBranding({
      brand_product_name: 'Mein Cockpit',
      brand_primary_color: '#0A5C36',
      brand_mark_data_url: 'data:image/png;base64,AAAA',
    });
    expect(document.documentElement.style.getPropertyValue('--primary-color')).toBe('#0A5C36');
    expect(document.documentElement.style.getPropertyValue('--tw-violet-500')).toBe('#0A5C36');
    expect(document.title).toBe('Mein Cockpit • Viele Fäden. Ein Ergebnis.');
    const link = document.querySelector<HTMLLinkElement>('link[rel="icon"]')!;
    expect(link.getAttribute('href')).toBe('data:image/png;base64,AAAA');
    expect(link.getAttribute('type')).toBe('image/png');
    expect(link.hasAttribute('sizes')).toBe(false);
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#0A5C36');

    applyBranding({});
    expect(link.getAttribute('href')).toBe('/brand/favicon.svg');
    expect(link.getAttribute('type')).toBe('image/svg+xml');
    expect(link.getAttribute('sizes')).toBe('any');
    expect(document.documentElement.style.getPropertyValue('--primary-color')).toBe(DEFAULT_BRAND.primaryColor);
  });
});
