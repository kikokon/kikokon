import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DARK_STYLE_ID, THEME_STORAGE_KEY, applyTheme, readStoredTheme, retintDarkTheme, storeTheme } from './theme';

const LARA = '@font-face { font-family: "Inter var"; src: url("./fonts/Inter.woff2"); }\n.p-card{background:#1F2937;border:1px solid #424b57;color:#a78bfa}\n:root{--surface-ground:#111827}';

describe('Dark Mode (TW-169)', () => {
  beforeEach(() => {
    localStorage.clear();
    document.getElementById(DARK_STYLE_ID)?.remove();
    delete document.documentElement.dataset.theme;
  });

  it('startet hell und merkt sich die Wahl je Browser', () => {
    expect(readStoredTheme()).toBe('light');
    storeTheme('dark');
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe('dark');
    expect(readStoredTheme()).toBe('dark');
    localStorage.setItem(THEME_STORAGE_KEY, 'kaputt');
    expect(readStoredTheme()).toBe('light');
  });

  it('kommt ohne Speicher aus', () => {
    const broken = {
      getItem: () => {
        throw new Error('gesperrt');
      },
      setItem: () => {
        throw new Error('gesperrt');
      },
    };
    expect(readStoredTheme(broken)).toBe('light');
    expect(() => storeTheme('dark', broken)).not.toThrow();
  });

  it('färbt das dunkle Komponenten-Theme auf die Markenfläche um und lässt die Schrift weg', () => {
    const css = retintDarkTheme(LARA);
    expect(css).not.toContain('@font-face');
    expect(css).toContain('background:#2C3045');
    expect(css).toContain('#494E63');
    expect(css).toContain('--surface-ground:#23263A');
    expect(css).toContain('#a78bfa');
  });

  it('lädt das dunkle Theme nur einmal und schaltet es beim Zurückwechseln nur ab', async () => {
    const load = vi.fn().mockResolvedValue(LARA);
    await applyTheme('dark', document, load);
    const style = document.getElementById(DARK_STYLE_ID) as HTMLStyleElement;
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(style.media).toBe('all');
    expect(style.textContent).toContain('#2C3045');
    expect(document.head.lastElementChild).toBe(style);

    await applyTheme('light', document, load);
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(style.media).toBe('not all');

    await applyTheme('dark', document, load);
    expect(style.media).toBe('all');
    expect(load).toHaveBeenCalledTimes(1);
    expect(document.querySelectorAll(`#${DARK_STYLE_ID}`)).toHaveLength(1);
  });

  it('lässt sich von einem spät geladenen Stylesheet nicht überstimmen', async () => {
    let finish: (css: string) => void = () => {};
    const slow = () => new Promise<string>((resolve) => (finish = resolve));
    const pending = applyTheme('dark', document, slow);
    await applyTheme('light', document, slow);
    finish(LARA);
    await pending;
    expect(document.documentElement.dataset.theme).toBe('light');
    expect((document.getElementById(DARK_STYLE_ID) as HTMLStyleElement).media).toBe('not all');
  });

  it('setzt das Attribut auch dann, wenn das Laden scheitert', async () => {
    await expect(applyTheme('dark', document, () => Promise.reject(new Error('offline')))).rejects.toThrow('offline');
    expect(document.documentElement.dataset.theme).toBe('dark');
  });
});
