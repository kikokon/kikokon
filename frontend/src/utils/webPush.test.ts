import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  announceWindow,
  currentSubscription,
  subscribeThisDevice,
  unsubscribeThisDevice,
  urlBase64ToUint8Array,
  webPushSupport,
} from './webPush';
import { setBasePath } from './basePath.testutil';
import { fakeSubscription, installPushMock, uninstallPushMock, type PushMock } from './pushMock.testutil';

// Öffentlicher VAPID-Schlüssel (65 Byte, 0x04 …) als base64url
const PUBLIC_KEY = 'BA' + 'A'.repeat(85);

describe('webPush (TW-417)', () => {
  let mock: PushMock;

  beforeEach(() => {
    mock = installPushMock();
  });

  afterEach(() => {
    uninstallPushMock();
  });

  it('wandelt den VAPID-Schlüssel in Bytes um', () => {
    const bytes = urlBase64ToUint8Array(PUBLIC_KEY);
    expect(bytes.length).toBe(65);
    expect(bytes[0]).toBe(4);
  });

  it('meldet das Gerät an: Erlaubnis, Service Worker /sw.js, subscribe mit Schlüssel', async () => {
    const data = await subscribeThisDevice(PUBLIC_KEY);
    expect(mock.requestPermission).toHaveBeenCalled();
    expect(mock.register).toHaveBeenCalledWith('/sw.js', { scope: '/' });
    expect(mock.subscribe).toHaveBeenCalledTimes(1);
    const opts = mock.subscribe.mock.calls[0][0];
    expect(opts.userVisibleOnly).toBe(true);
    expect(Array.from(opts.applicationServerKey)).toEqual(Array.from(urlBase64ToUint8Array(PUBLIC_KEY)));
    expect(data).toEqual({ endpoint: 'https://fcm.googleapis.com/fcm/send/neu', keys: { p256dh: 'p256', auth: 'auth' } });
    expect(await currentSubscription()).toEqual(data);
  });

  it('bricht ab, wenn Mitteilungen nicht erlaubt sind', async () => {
    mock.requestPermission.mockResolvedValue('denied');
    await expect(subscribeThisDevice(PUBLIC_KEY)).rejects.toThrow(/nicht erlaubt/);
    expect(mock.subscribe).not.toHaveBeenCalled();
  });

  it('verwendet ein Abo mit gleichem Schlüssel weiter und ersetzt eines mit anderem Schlüssel', async () => {
    await subscribeThisDevice(PUBLIC_KEY);
    await subscribeThisDevice(PUBLIC_KEY);
    expect(mock.subscribe).toHaveBeenCalledTimes(1);

    const old = fakeSubscription('https://fcm.googleapis.com/fcm/send/alt', new Uint8Array([4, 1, 2]));
    mock.subscription = old;
    const data = await subscribeThisDevice(PUBLIC_KEY);
    expect(old.unsubscribe).toHaveBeenCalled();
    expect(data.endpoint).toBe('https://fcm.googleapis.com/fcm/send/neu');
  });

  it('meldet ab und liefert den bisherigen Endpoint', async () => {
    await subscribeThisDevice(PUBLIC_KEY);
    const sub = mock.subscription;
    expect(await unsubscribeThisDevice()).toBe('https://fcm.googleapis.com/fcm/send/neu');
    expect(sub?.unsubscribe).toHaveBeenCalled();
  });

  it('iPhone im Browser: erst zum Home-Bildschirm hinzufügen', () => {
    uninstallPushMock();
    installPushMock('Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) Safari/604.1');
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: vi.fn(() => ({ matches: false })),
    });
    expect(webPushSupport()).toBe('ios-home-screen');
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: vi.fn(() => ({ matches: true })),
    });
    expect(webPushSupport()).toBe('ok');
  });

  it('meldet das Fenster beim Service Worker der Wurzel, auch wenn dieser wechselt (TW-863)', async () => {
    const postMessage = vi.fn();
    const events = new EventTarget();
    const active = { scope: `${window.location.origin}/`, active: { postMessage } };
    let registration: unknown;
    Object.defineProperty(navigator, 'serviceWorker', {
      configurable: true,
      value: { getRegistration: async () => registration, addEventListener: events.addEventListener.bind(events) },
    });
    const settle = () => new Promise((done) => { setTimeout(done); });
    announceWindow();
    await settle();
    expect(postMessage).not.toHaveBeenCalled(); // noch keine Mitteilungen eingerichtet

    registration = active;
    events.dispatchEvent(new Event('controllerchange'));
    await settle();
    expect(postMessage).toHaveBeenCalledWith({ type: 'kikokon-window' });

    window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
    await settle();
    expect(postMessage).toHaveBeenCalledTimes(2);

    // Anmeldung einer anderen Anwendung: nicht melden
    registration = { ...active, scope: `${window.location.origin}/andere/` };
    events.dispatchEvent(new Event('controllerchange'));
    await settle();
    expect(postMessage).toHaveBeenCalledTimes(2);
  });

  it('meldet sich unter einem Unterpfad nur beim eigenen Service Worker', async () => {
    const postMessage = vi.fn();
    let scope = '/a/';
    Object.defineProperty(navigator, 'serviceWorker', {
      configurable: true,
      value: { getRegistration: async () => ({ scope: window.location.origin + scope, active: { postMessage } }), addEventListener: vi.fn() },
    });
    const settle = () => new Promise((done) => { setTimeout(done); });
    try {
      setBasePath('/a/b');
      announceWindow(); // für /a/b ist nichts eingerichtet, der Browser liefert den von /a
      await settle();
      expect(postMessage).not.toHaveBeenCalled();
      scope = '/a/b/';
      announceWindow();
      await settle();
      expect(postMessage).toHaveBeenCalledWith({ type: 'kikokon-window' });
    } finally {
      setBasePath('');
    }
  });

  it('ohne Service Worker stört das Melden nicht', () => {
    uninstallPushMock();
    expect(() => announceWindow()).not.toThrow();
  });

  it('ohne PushManager: nicht unterstützt', () => {
    delete (window as unknown as Record<string, unknown>).PushManager;
    expect(webPushSupport()).toBe('unsupported');
  });
});
