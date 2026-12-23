/**
 * Dark Mode (TW-169): heller oder dunkler Modus je Browser.
 *
 * Das helle PrimeReact-Theme steckt im Haupt-Stylesheet. Das dunkle wird erst beim Umschalten nachgeladen,
 * auf die dunkle Markenfläche umgefärbt und als <style> ans Ende des <head> gehängt. Die KIKokon-eigenen
 * Farben für dunkle Flächen stehen in theme-dark.css unter html[data-theme="dark"].
 */

export type ThemeMode = 'light' | 'dark';

export const THEME_STORAGE_KEY = 'tw_theme';
export const DARK_STYLE_ID = 'tw-dark-theme';

/** Blaugraue Flächen des PrimeReact-Themes → dunkle Markenfläche (#23263A) und ihre Abstufungen */
const RETINT: Record<string, string> = {
  '#111827': '#23263A',
  '#1f2937': '#2C3045',
  '#374151': '#3B4055',
  '#424b57': '#494E63',
};

export function readStoredTheme(storage: Pick<Storage, 'getItem'> | null = safeStorage()): ThemeMode {
  try {
    return storage?.getItem(THEME_STORAGE_KEY) === 'dark' ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

export function storeTheme(mode: ThemeMode, storage: Pick<Storage, 'setItem'> | null = safeStorage()): void {
  try {
    storage?.setItem(THEME_STORAGE_KEY, mode);
  } catch {
    // ohne Speicher gilt die Wahl eben nur bis zum Neuladen
  }
}

function safeStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/** Färbt das dunkle PrimeReact-Theme um und entfernt die Schrift-Einbindung (die bringt das helle Theme schon mit). */
export function retintDarkTheme(css: string): string {
  const withoutFonts = css.replace(/@font-face\s*\{[^}]*\}/g, '');
  return withoutFonts.replace(/#[0-9a-fA-F]{6}\b/g, (hex) => RETINT[hex.toLowerCase()] ?? hex);
}

export async function loadDarkThemeCss(): Promise<string> {
  const module = await import('primereact/resources/themes/lara-dark-purple/theme.css?inline');
  return module.default;
}

/** Zuletzt gewünschter Modus: Ein spät eintreffendes Stylesheet darf einen neueren Wechsel nicht überstimmen. */
let wanted: ThemeMode = 'light';

/**
 * Stellt das Dokument auf den Modus um. Das Attribut sitzt sofort; das dunkle PrimeReact-Theme folgt,
 * sobald es geladen ist. Schlägt das Laden fehl, bleibt die Seite benutzbar (eigene dunkle Farben greifen).
 */
export async function applyTheme(
  mode: ThemeMode,
  doc: Document = document,
  load: () => Promise<string> = loadDarkThemeCss,
): Promise<void> {
  wanted = mode;
  doc.documentElement.dataset.theme = mode;
  let style = doc.getElementById(DARK_STYLE_ID) as HTMLStyleElement | null;
  if (mode === 'light') {
    if (style) style.media = 'not all';
    return;
  }
  if (!style) {
    const css = retintDarkTheme(await load());
    style = doc.getElementById(DARK_STYLE_ID) as HTMLStyleElement | null;
    if (!style) {
      style = doc.createElement('style');
      style.id = DARK_STYLE_ID;
      style.textContent = css;
      doc.head.appendChild(style);
    }
  }
  style.media = wanted === 'dark' ? 'all' : 'not all';
}
