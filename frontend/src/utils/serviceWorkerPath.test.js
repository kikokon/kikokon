import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';

const ORIGIN = 'https://portal.example.org';
const code = readFileSync('public/sw.js').toString();

/** Cache des Browsers, er überlebt das Beenden des Service Workers */
function cacheStorage() {
  const stores = {};
  return {
    open: async (name) => {
      const store = (stores[name] ??= new Map());
      return {
        put: async (url, response) => { store.set(url, response); },
        match: async (url) => store.get(url),
        keys: async () => [...store.keys()].map((url) => ({ url })),
        delete: async (request) => store.delete(request.url),
      };
    },
  };
}

/** Startet sw.js so, als käme es von `path`, und liefert die angemeldeten Reaktionen. */
function start(path, windows = [], caches = cacheStorage()) {
  const on = {};
  const showNotification = vi.fn();
  const openWindow = vi.fn();
  new Function('self', code)({
    location: new URL(`${path}/sw.js`, ORIGIN),
    addEventListener: (name, run) => { on[name] = run; },
    registration: { showNotification },
    clients: { matchAll: async () => windows, openWindow, claim: vi.fn() },
    skipWaiting: vi.fn(),
    caches,
  });
  return { on, showNotification, openWindow };
}

async function notify(path, link) {
  const { on, showNotification } = start(path);
  on.push({ data: { json: () => ({ titel: 'T', link }) }, waitUntil: () => {} });
  return showNotification.mock.calls[0][1];
}

describe('Service Worker', () => {
  it('an der Wurzel wie bisher', async () => {
    const options = await notify('', 'https://andere.example.org/ai?run=1#x');
    expect(options.icon).toBe('/brand/pwa-192.png');
    expect(options.badge).toBe('/brand/favicon-64x64.png');
    expect(options.data.link).toBe(`${ORIGIN}/ai?run=1#x`);
    expect((await notify('', '')).data.link).toBe(`${ORIGIN}/`);
  });

  it('Links und Icons bleiben im Unterpfad, egal ob die Basis-URL ihn schon enthält', async () => {
    const base = '/org.example.kikokon-t';
    for (const link of [`${ORIGIN}${base}/ai?run=1`, `${ORIGIN}/ai?run=1`, '/ai?run=1', 'https://andere.example.org/ai?run=1']) {
      expect((await notify(base, link)).data.link).toBe(`${ORIGIN}${base}/ai?run=1`);
    }
    for (const link of ['', '/', base, 'http://[']) expect((await notify(base, link)).data.link).toBe(`${ORIGIN}${base}/`);
    const options = await notify(base, '/');
    expect(options.icon).toBe(`${base}/brand/pwa-192.png`);
    expect(options.badge).toBe(`${base}/brand/favicon-64x64.png`);
  });

  it('ein Klick übernimmt nie das Fenster einer anderen Installation, auch nicht einer verschachtelten (TW-863)', async () => {
    const caches = cacheStorage();
    const client = (url) => ({ id: url, url, focus: vi.fn(async function focus() { return this; }), navigate: vi.fn() });
    const other = client(`${ORIGIN}/org.example.kikokon-t2/tasks`);
    const own = client(`${ORIGIN}/org.example.kikokon-t/tasks`);
    const nested = client(`${ORIGIN}/org.example.kikokon-t/b/tasks`);
    const announce = async (path, source) => {
      let done;
      start(path, [other, nested, own], caches).on.message({ data: { type: 'kikokon-window' }, source, waitUntil: (p) => { done = p; } });
      await done;
    };
    const click = async (windows) => {
      const { on, openWindow } = start('/org.example.kikokon-t', windows, caches);
      let done;
      on.notificationclick({ notification: { close: () => {}, data: { link: '/ai' } }, waitUntil: (p) => { done = p; } });
      await done;
      return openWindow;
    };
    await announce('/org.example.kikokon-t', own);
    // Jede Installation merkt sich nur ihre Fenster und löscht die der anderen nicht
    await announce('/org.example.kikokon-t/b', nested);
    await announce('/org.example.kikokon-t2', other);
    await announce('', client(`${ORIGIN}/`));
    expect(await click([other, nested])).toHaveBeenCalledWith(`${ORIGIN}/org.example.kikokon-t/ai`);
    expect(await click([other, nested, own])).not.toHaveBeenCalled();
    expect(nested.focus).not.toHaveBeenCalled();
    expect(own.navigate).toHaveBeenCalledWith(`${ORIGIN}/org.example.kikokon-t/ai`);
    expect(other.focus).not.toHaveBeenCalled();
  });

  describe('an der Wurzel einer geteilten Adresse (TW-863)', () => {
    const client = (id, path) => ({ id, url: `${ORIGIN}${path}`, focus: vi.fn(async function focus() { return this; }), navigate: vi.fn() });
    const run = async (on, name, event) => {
      let done;
      on[name]({ waitUntil: (promise) => { done = promise; }, ...event });
      await done;
    };
    const announce = (windows, caches, source) => run(start('', windows, caches).on, 'message', { data: { type: 'kikokon-window' }, source });
    /** Klick in einem neu gestarteten Service Worker, wie nach einer Pause */
    const click = async (windows, caches) => {
      const { on, openWindow } = start('', windows, caches);
      await run(on, 'notificationclick', { notification: { close: () => {}, data: { link: '/ai' } } });
      return openWindow;
    };

    it('ein Klick übernimmt nur Fenster, die sich als KIKokon gemeldet haben', async () => {
      const caches = cacheStorage();
      const foreign = client('fremd', '/andere-anwendung/');
      const lookalike = client('fremd-2', '/tasks');
      const own = client('eigen', '/tasks');
      const windows = [foreign, lookalike, own];
      expect(await click(windows, caches)).toHaveBeenCalledWith(`${ORIGIN}/ai`);
      await announce(windows, caches, own);
      expect(await click(windows, caches)).not.toHaveBeenCalled();
      expect(own.navigate).toHaveBeenCalledWith(`${ORIGIN}/ai`);
      for (const other of [foreign, lookalike]) {
        expect(other.focus).not.toHaveBeenCalled();
        expect(other.navigate).not.toHaveBeenCalled();
      }
    });

    it('zeigt der Tab inzwischen eine andere Anwendung, öffnet sich ein neues Fenster', async () => {
      const caches = cacheStorage();
      const own = client('eigen', '/tasks');
      await announce([own], caches, own);
      const foreign = client('danach', '/andere-anwendung/'); // neue Seite, neue Kennung
      expect(await click([foreign], caches)).toHaveBeenCalledWith(`${ORIGIN}/ai`);
      expect(foreign.focus).not.toHaveBeenCalled();
      // Geschlossene Fenster bleiben nicht für immer gespeichert
      const next = client('neu', '/');
      await announce([foreign, next], caches, next);
      expect(await (await caches.open('kikokon-windows')).keys()).toHaveLength(1);
    });

    it('andere Nachrichten zählen nicht, und ohne Speicher öffnet sich ein neues Fenster', async () => {
      const caches = cacheStorage();
      const foreign = client('fremd', '/andere-anwendung/');
      await run(start('', [foreign], caches).on, 'message', { data: 'hallo', source: foreign });
      expect(await click([foreign], caches)).toHaveBeenCalledTimes(1);
      expect(await click([foreign], { open: async () => { throw new Error('gesperrt'); } })).toHaveBeenCalledTimes(1);
    });
  });
});
