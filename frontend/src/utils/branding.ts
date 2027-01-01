/**
 * Erscheinungsbild (Branding) zur Laufzeit anwenden.
 *
 * Die Standardwerte stehen in theme.css. Hier werden sie aus den Systemeinstellungen
 * überschrieben: Primär-/Akzentfarbe (inkl. abgeleiteter Farbskala), Favicon und Seitentitel.
 */

import { withBase } from './basePath';

export const DEFAULT_BRAND = {
  productName: 'KIKokon',
  primaryColor: '#603FC2',
  accentColor: '#E4A128',
  get logoUrl() { return withBase('/brand/KIKokon-horizontal-light.svg'); },
  /** Für dunkle Flächen (docs/brand/01-Logo/KIKokon-horizontal-dark.svg) */
  get logoUrlDark() { return withBase('/brand/KIKokon-horizontal-dark.svg'); },
  get markUrl() { return withBase('/brand/KIKokon-Symbol.svg'); },
  claim: 'Viele Fäden. Ein Ergebnis.',
} as const;

export const BRAND_IMAGE_MAX_BYTES = 500 * 1024;

const HEX_RE = /^#[0-9a-f]{6}$/i;

export interface BrandingInput {
  brand_product_name?: string;
  brand_primary_color?: string;
  brand_accent_color?: string;
  brand_logo_data_url?: string;
  brand_mark_data_url?: string;
}

type Rgb = [number, number, number];

export function isHexColor(value: string | undefined | null): value is string {
  return !!value && HEX_RE.test(value);
}

function toRgb(hex: string): Rgb {
  return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)) as Rgb;
}

function toHex([r, g, b]: Rgb): string {
  return '#' + [r, g, b].map((v) => Math.round(Math.min(255, Math.max(0, v))).toString(16).padStart(2, '0')).join('').toUpperCase();
}

/** Mischt `hex` mit Weiß (weight > 0) oder Schwarz (weight < 0). |weight| = Anteil der Mischfarbe. */
export function mix(hex: string, weight: number): string {
  const target = weight >= 0 ? 255 : 0;
  const w = Math.abs(weight);
  return toHex(toRgb(hex).map((c) => c + (target - c) * w) as Rgb);
}

/** Relative Leuchtdichte nach WCAG. */
export function luminance(hex: string): number {
  const [r, g, b] = toRgb(hex).map((c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** Textfarbe, die auf `hex` lesbar ist (weiß oder Tinte). */
export function readableTextOn(hex: string): string {
  const background = luminance(hex) + 0.05;
  const whiteContrast = 1.05 / background;
  const inkContrast = background / (luminance('#23263A') + 0.05);
  return inkContrast > whiteContrast ? '#23263A' : '#FFFFFF';
}

/** Farbskala 50–900 aus einer Grundfarbe (= 500). */
export function primaryScale(hex: string): Record<string, string> {
  return {
    '50': mix(hex, 0.92),
    '100': mix(hex, 0.84),
    '200': mix(hex, 0.68),
    '300': mix(hex, 0.45),
    '400': mix(hex, 0.22),
    '500': hex.toUpperCase(),
    '600': mix(hex, -0.18),
    '700': mix(hex, -0.36),
    '800': mix(hex, -0.54),
    '900': mix(hex, -0.72),
  };
}

export function accentScale(hex: string): Record<string, string> {
  return {
    '50': mix(hex, 0.92),
    '100': mix(hex, 0.84),
    '300': mix(hex, 0.45),
    '500': hex.toUpperCase(),
    '700': mix(hex, -0.32),
  };
}

/** Berechnet alle CSS-Variablen, die das Branding überschreibt. */
export function brandingCssVars(input: BrandingInput): Record<string, string> {
  const primary = isHexColor(input.brand_primary_color) ? input.brand_primary_color : DEFAULT_BRAND.primaryColor;
  const accent = isHexColor(input.brand_accent_color) ? input.brand_accent_color : DEFAULT_BRAND.accentColor;
  const vars: Record<string, string> = {};
  for (const [step, value] of Object.entries(primaryScale(primary))) vars[`--tw-violet-${step}`] = value;
  if (primary.toUpperCase() === DEFAULT_BRAND.primaryColor) vars['--tw-violet-400'] = '#8B5CF6';
  for (const [step, value] of Object.entries(accentScale(accent))) vars[`--tw-amber-${step}`] = value;
  vars['--primary-color'] = primary.toUpperCase();
  vars['--primary-color-text'] = readableTextOn(primary);
  vars['--accent-color'] = accent.toUpperCase();
  vars['--accent-color-text'] = readableTextOn(accent);
  vars['--focus-ring'] = vars['--tw-violet-200'];
  return vars;
}

/**
 * Logo für den Kopf der Seitenleiste. Ein eigenes Logo aus den Einstellungen gilt in beiden Modi;
 * das mitgelieferte wechselt im Dark Mode auf die Fassung für dunkle Flächen.
 */
export function brandLogoUrl(input: BrandingInput, theme: 'light' | 'dark' = 'light'): string {
  if (input.brand_logo_data_url) return input.brand_logo_data_url;
  return theme === 'dark' ? DEFAULT_BRAND.logoUrlDark : DEFAULT_BRAND.logoUrl;
}

export function brandProductName(input: BrandingInput): string {
  return (input.brand_product_name || '').trim() || DEFAULT_BRAND.productName;
}

/** Wendet Farben, Favicon und Seitentitel auf das aktuelle Dokument an. */
export function applyBranding(input: BrandingInput, doc: Document = document): void {
  const root = doc.documentElement;
  const vars = brandingCssVars(input);
  for (const [name, value] of Object.entries(vars)) {
    root.style.setProperty(name, value);
  }

  const mark = input.brand_mark_data_url || '';
  doc.querySelectorAll<HTMLLinkElement>('link[rel~="icon"], link[rel="apple-touch-icon"]').forEach((link) => {
    if (link.dataset.defaultHref === undefined) {
      link.dataset.defaultHref = link.getAttribute('href') || '';
      link.dataset.defaultType = link.getAttribute('type') || '';
      link.dataset.defaultSizes = link.getAttribute('sizes') || '';
    }
    link.href = mark || link.dataset.defaultHref;
    const type = mark ? mark.match(/^data:([^;,]+)/)?.[1] : link.dataset.defaultType;
    const sizes = mark ? '' : link.dataset.defaultSizes;
    if (type) link.setAttribute('type', type);
    else link.removeAttribute('type');
    if (sizes) link.setAttribute('sizes', sizes);
    else link.removeAttribute('sizes');
  });

  doc.querySelector('meta[name="theme-color"]')?.setAttribute('content', vars['--primary-color']);
  doc.title = `${brandProductName(input)} • ${DEFAULT_BRAND.claim}`;
}
