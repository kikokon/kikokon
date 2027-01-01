import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import html from '../../index.html?raw';
import { appLocalStorage, appSessionStorage, openAppChannel, storageKey } from './appStorage';
import { appFetch, basePath, openAppWindow, withBase, withoutBase } from './basePath';
import { setBasePath } from './basePath.testutil';
import { DEFAULT_BRAND } from './branding';
import { reportClientLog, resetClientLogState } from './clientLog';
import { STORAGE_KEYS } from './legacyNames';
import { installPushMock, uninstallPushMock } from './pushMock.testutil';
import { subscribeThisDevice, currentSubscription } from './webPush';
import { mapLinks, sceneFingerprint, taskIdFromLink, type BoardElement } from './whiteboard';
import { api } from '../api/client';

const BASE = '/org.example.kikokon-t';

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  setBasePath('');
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('an der Wurzel ändert sich nichts', () => {
  it('Adressen, Schlüssel und Kanäle bleiben gleich', () => {
    for (const content of ['', '/']) {
      setBasePath('');
      document.head.insertAdjacentHTML('beforeend', `<meta name="kikokon-base-path" content="${content}">`);
      expect(basePath()).toBe('');
      expect(withBase('/api/v1/tasks')).toBe('/api/v1/tasks');
      expect(withoutBase('/tasks')).toBe('/tasks');
      expect(storageKey('tw_theme')).toBe('tw_theme');
    }
    localStorage.setItem('tw_theme', 'dark');
    expect(appLocalStorage.getItem('tw_theme')).toBe('dark');
  });
});

describe('unter einem Unterpfad', () => {
  beforeEach(() => setBasePath(BASE));

  it('setzt den Pfad genau einmal und nur vor eigene Adressen', () => {
    expect(withBase('/')).toBe(`${BASE}/`);
    expect(withBase('/api/v1/x?y=/z')).toBe(`${BASE}/api/v1/x?y=/z`);
    expect(withBase(withBase('/tasks?task=1'))).toBe(`${BASE}/tasks?task=1`);
    expect(withBase(`${BASE}x/tasks`)).toBe(`${BASE}${BASE}x/tasks`);
    for (const url of ['https://example.org/a', '//example.org/a', 'data:image/png;base64,AA', 'blob:x', '#', '']) {
      expect(withBase(url)).toBe(url);
    }
  });

  it('nimmt den Pfad für gespeicherte Adressen wieder weg', () => {
    expect(withoutBase(`${BASE}/tasks?task=1`)).toBe('/tasks?task=1');
    expect(withoutBase(BASE)).toBe('/');
    expect(withoutBase(`${BASE}?a=1`)).toBe('/?a=1');
    expect(withoutBase(`${BASE}x/tasks`)).toBe(`${BASE}x/tasks`);
    expect(withoutBase('https://example.org/a')).toBe('https://example.org/a');
  });

  it('API-Client, Fehlerlog und eigene Abrufe bleiben im Pfad', async () => {
    const fetchMock = vi.fn(async (..._args: unknown[]) => new Response('[]', { headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetchMock);
    resetClientLogState();
    window.history.replaceState(null, '', `${BASE}/tasks?q=1`);
    await api.resolveShortLink('TW-1');
    await appFetch('/api/v1/health');
    reportClientLog('ERROR', 'Test');
    window.history.replaceState(null, '', '/');
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      `${BASE}/api/v1/short-links/resolve?key=TW-1`, `${BASE}/api/v1/health`, `${BASE}/api/v1/settings/logs/client`,
    ]);
    // Im Log steht die Seite ohne Pfad, so wie überall im Backend
    expect(JSON.parse((fetchMock.mock.calls[2][1] as RequestInit).body as string).page).toBe('/tasks?q=1');
    expect(api.taskPrPreviewUrl('1')).toBe(`${BASE}/api/v1/ai/worker/worktree/1/pr/preview`);
  });

  it('Fenster und Logos bleiben im Pfad, das Hilfefenster gehört zur Installation', () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    openAppWindow('/tasks?task=1', '_blank', 'noopener');
    openAppWindow('/ai', 'kikokon-help');
    expect(open.mock.calls).toEqual([
      [`${BASE}/tasks?task=1`, '_blank', 'noopener'], [`${BASE}/ai`, `kikokon-help${BASE}`, undefined],
    ]);
    expect(DEFAULT_BRAND.markUrl).toBe(`${BASE}/brand/KIKokon-Symbol.svg`);
  });

  it('erkennt Task-Verknüpfungen im Whiteboard mit und ohne Pfad', () => {
    expect(taskIdFromLink('/tasks?task=7')).toBe('7');
    expect(taskIdFromLink(`${BASE}/tasks?task=7`)).toBe('7');
    expect(taskIdFromLink(`${window.location.origin}${BASE}/tasks?task=7`)).toBe('7');
    const saved: BoardElement[] = [
      { id: 'a', type: 'rectangle', version: 3, link: '/tasks?task=7' }, { id: 'b', type: 'text', link: 'https://example.org/' }, { id: 'c', type: 'text' },
    ];
    const shown = mapLinks(saved, withBase);
    expect(shown.map((el) => el.link)).toEqual([`${BASE}/tasks?task=7`, 'https://example.org/', undefined]);
    expect(sceneFingerprint(shown)).toBe(sceneFingerprint(saved));
    expect(mapLinks(shown, withoutBase)).toEqual(saved);
  });

  it('meldet den Service Worker nur für den Pfad an und benutzt keinen der Nachbarn', async () => {
    const mock = installPushMock();
    try {
      // Eine Installation an der Wurzel derselben Adresse: Der Browser liefert deren Anmeldung auch für den Unterpfad
      mock.existingScope = '/';
      mock.subscription = null;
      expect(await currentSubscription()).toBeNull();
      await subscribeThisDevice('BA' + 'A'.repeat(85));
      expect(mock.register).toHaveBeenCalledWith(`${BASE}/sw.js`, { scope: `${BASE}/` });
      expect(mock.subscribe).toHaveBeenCalledOnce();
      expect(mock.foreign.getSubscription).not.toHaveBeenCalled();
      expect(mock.foreign.subscribe).not.toHaveBeenCalled();
    } finally {
      uninstallPushMock();
    }
  });
});

describe('Web-Push bei neuer Anmeldung', () => {
  it.each([['activated', true], ['redundant', false]])('wartet auf den Service Worker: %s', async (state, works) => {
    const mock = installPushMock();
    try {
      const worker = Object.assign(new EventTarget(), { state: 'installing' });
      const pushManager = { getSubscription: vi.fn(async () => null), subscribe: mock.subscribe };
      mock.register.mockResolvedValue({ installing: worker, active: null, waiting: null, pushManager });
      const result = subscribeThisDevice('BA' + 'A'.repeat(85)).then(() => true, () => false);
      await new Promise((resolve) => { setTimeout(resolve, 20); });
      expect(mock.subscribe).not.toHaveBeenCalled();
      worker.state = state;
      worker.dispatchEvent(new Event('statechange'));
      expect(await result).toBe(works);
      expect(mock.subscribe).toHaveBeenCalledTimes(works ? 1 : 0);
    } finally {
      uninstallPushMock();
    }
  });
});

describe('zwei Installationen an derselben Adresse', () => {
  it('teilen keine Einstellungen und keine Kanäle', () => {
    const names: string[] = [];
    vi.stubGlobal('BroadcastChannel', class { constructor(name: string) { names.push(name); } });
    const values = ['', '/a.example', '/a.example/b'].map((path) => {
      setBasePath(path);
      openAppChannel('kikokon-help-context');
      const before = [appLocalStorage.getItem(STORAGE_KEYS.currentUser), appSessionStorage.getItem('x')];
      appLocalStorage.setItem(STORAGE_KEYS.currentUser, path);
      appSessionStorage.setItem('x', path);
      return before;
    });
    expect(values).toEqual([[null, null], [null, null], [null, null]]);
    expect(new Set(names).size).toBe(3);
    setBasePath('/a.example');
    appLocalStorage.removeItem(STORAGE_KEYS.currentUser);
    expect(localStorage.length).toBe(2);
  });
});

describe('index.html', () => {
  const served = (path: string) => html.replaceAll('="/', `="${path}/`);

  it('liefert nach der Ersetzung durch nginx nur Adressen unter dem Pfad', () => {
    const doc = new DOMParser().parseFromString(served(BASE), 'text/html');
    expect(doc.querySelector('meta[name="kikokon-base-path"]')?.getAttribute('content')).toBe(`${BASE}/`);
    const urls = [...doc.querySelectorAll('[href], [src], meta[property="og:image"]')].map(
      (el) => el.getAttribute('href') ?? el.getAttribute('src') ?? el.getAttribute('content'),
    );
    expect(urls.length).toBeGreaterThan(7);
    for (const url of urls) expect(url).toMatch(/^\/org\.example\.kikokon-t\/[^/]/);
    // Andere Schreibweisen würde die Ersetzung übersehen
    expect(html).not.toMatch(/(href|src|content)\s*=\s*(['"]?\s+|'|)\//);
  });

  it('das Skript für den dunklen Modus liest den Schlüssel der eigenen Installation', () => {
    const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]).join('');
    for (const path of ['', BASE]) {
      setBasePath(path);
      if (!path) document.head.insertAdjacentHTML('beforeend', '<meta name="kikokon-base-path" content="/">');
      localStorage.clear();
      delete document.documentElement.dataset.theme;
      localStorage.setItem(path ? 'tw_theme' : `${BASE}:tw_theme`, 'dark');
      new Function(script)();
      expect(document.documentElement.dataset.theme).toBeUndefined();
      appLocalStorage.setItem('tw_theme', 'dark');
      new Function(script)();
      expect(document.documentElement.dataset.theme).toBe('dark');
      setBasePath('');
    }
    delete document.documentElement.dataset.theme;
  });
});
