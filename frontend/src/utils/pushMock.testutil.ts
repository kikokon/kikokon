import { vi } from 'vitest';

/** Testhilfe (TW-417): gemockter Service Worker, PushManager und Notification im jsdom-Fenster. */
export interface PushMock {
  subscription: { endpoint: string; options: { applicationServerKey: ArrayBuffer | null }; unsubscribe: ReturnType<typeof vi.fn>; toJSON: () => unknown } | null;
  subscribe: ReturnType<typeof vi.fn>;
  register: ReturnType<typeof vi.fn>;
  requestPermission: ReturnType<typeof vi.fn>;
  /** Pfad eines schon angemeldeten Service Workers, z. B. einer Installation an der Wurzel */
  existingScope: string | null;
  /** Push-Verwaltung einer anderen Installation, die `serviceWorker.ready` liefern kann. Niemand darf sie benutzen. */
  foreign: { getSubscription: ReturnType<typeof vi.fn>; subscribe: ReturnType<typeof vi.fn> };
}

export function fakeSubscription(endpoint: string, key: Uint8Array | null) {
  return {
    endpoint,
    options: { applicationServerKey: key ? (key.slice().buffer as ArrayBuffer) : null },
    unsubscribe: vi.fn().mockResolvedValue(true),
    toJSON: () => ({ endpoint, keys: { p256dh: 'p256', auth: 'auth' } }),
  };
}

/** Installiert Service Worker, PushManager und Notification im jsdom-Fenster. */
export function installPushMock(userAgent = 'Mozilla/5.0 (X11; Linux x86_64) Chrome/130.0'): PushMock {
  const mock: PushMock = {
    subscription: null,
    subscribe: vi.fn(),
    register: vi.fn().mockResolvedValue({}),
    requestPermission: vi.fn().mockResolvedValue('granted'),
    existingScope: null,
    foreign: { getSubscription: vi.fn(async () => null), subscribe: vi.fn(async () => fakeSubscription('https://push.example.org/fremd', null)) },
  };
  const pushManager = {
    getSubscription: vi.fn(async () => mock.subscription),
    subscribe: mock.subscribe,
  };
  mock.subscribe.mockImplementation(async (opts: { applicationServerKey: Uint8Array }) => {
    mock.subscription = fakeSubscription('https://fcm.googleapis.com/fcm/send/neu', opts.applicationServerKey);
    return mock.subscription;
  });
  const at = (path: string) => ({ pushManager, active: {}, scope: new URL(path, window.location.origin).href });
  mock.register.mockImplementation(async (_url: string, options?: { scope?: string }) => {
    mock.existingScope = options?.scope ?? '/';
    return at(mock.existingScope);
  });
  Object.defineProperty(navigator, 'serviceWorker', {
    configurable: true,
    value: {
      register: mock.register,
      getRegistration: vi.fn(async () => (mock.existingScope ? at(mock.existingScope) : undefined)),
      ready: Promise.resolve({ ...at('/'), pushManager: mock.foreign }),
    },
  });
  Object.defineProperty(navigator, 'userAgent', { configurable: true, value: userAgent });
  Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true });
  Object.defineProperty(window, 'PushManager', { configurable: true, writable: true, value: class {} });
  Object.defineProperty(window, 'Notification', {
    configurable: true,
    writable: true,
    value: { requestPermission: mock.requestPermission, permission: 'default' },
  });
  return mock;
}

export function uninstallPushMock() {
  for (const key of ['serviceWorker', 'userAgent'] as const) {
    delete (navigator as unknown as Record<string, unknown>)[key];
  }
  for (const key of ['isSecureContext', 'PushManager', 'Notification'] as const) {
    delete (window as unknown as Record<string, unknown>)[key];
  }
}
