import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { WebPushDevice } from '../types';
import { installPushMock, uninstallPushMock, type PushMock } from '../utils/pushMock.testutil';

const apiMock = vi.hoisted(() => ({
  getWebPushConfig: vi.fn(),
  listWebPushDevices: vi.fn(),
  subscribeWebPushDevice: vi.fn(),
  getWebPushDevice: vi.fn(),
  updateWebPushDevice: vi.fn(),
  deleteWebPushDevice: vi.fn(),
  testWebPushDevice: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: { brand_product_name: 'KIKokon' } }) }));

import { WebPushDeviceSettings } from './WebPushDeviceSettings';

const PUBLIC_KEY = 'BA' + 'A'.repeat(85);
const ENDPOINT = 'https://fcm.googleapis.com/fcm/send/neu';

const device = (extra: Partial<WebPushDevice> = {}): WebPushDevice => ({
  id: 'd1',
  endpoint: ENDPOINT,
  geraetename: 'Mein Handy',
  gruppen: ['entscheidung', 'fehler'],
  ruhezeit_von: null,
  ruhezeit_bis: null,
  angelegt: '2026-12-23T10:00:00Z',
  zuletzt: null,
  letzter_fehler: '',
  test_status: '',
  ...extra,
});

const wrap = () => render(<PrimeReactProvider><WebPushDeviceSettings /></PrimeReactProvider>);

describe('WebPushDeviceSettings (TW-417)', () => {
  let push: PushMock;

  beforeEach(() => {
    vi.clearAllMocks();
    push = installPushMock();
    apiMock.getWebPushConfig.mockResolvedValue({ verfuegbar: true, public_key: PUBLIC_KEY, hinweis: '' });
    apiMock.listWebPushDevices.mockResolvedValue([]);
  });

  afterEach(() => {
    uninstallPushMock();
  });

  it('meldet dieses Gerät mit Name, Gruppen und Ruhezeit an', async () => {
    apiMock.subscribeWebPushDevice.mockImplementation(async (data) => device({
      geraetename: data.geraetename, gruppen: data.gruppen, ruhezeit_von: data.ruhezeit_von, ruhezeit_bis: data.ruhezeit_bis,
    }));
    wrap();
    const button = await screen.findByRole('button', { name: /Dieses Gerät anmelden/ });
    expect(screen.getByText('Nicht angemeldet')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Gerätename'), { target: { value: 'Mein Handy' } });
    fireEvent.click(screen.getByLabelText(/^Info/));
    fireEvent.change(screen.getByLabelText('Ruhezeit von'), { target: { value: '22:00' } });
    fireEvent.change(screen.getByLabelText('bis'), { target: { value: '07:00' } });
    fireEvent.click(button);

    await waitFor(() => expect(apiMock.subscribeWebPushDevice).toHaveBeenCalledTimes(1));
    expect(push.subscribe).toHaveBeenCalledTimes(1);
    expect(apiMock.subscribeWebPushDevice).toHaveBeenCalledWith({
      endpoint: ENDPOINT,
      keys: { p256dh: 'p256', auth: 'auth' },
      geraetename: 'Mein Handy',
      gruppen: ['entscheidung', 'fehler', 'info'],
      ruhezeit_von: '22:00',
      ruhezeit_bis: '07:00',
    });
    expect(await screen.findByText('Angemeldet')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Testnachricht/ })).toBeInTheDocument();
    expect(notifyMock.success).toHaveBeenCalled();
  });

  it('zeigt einen Fehler, wenn Mitteilungen verweigert werden, und speichert nichts', async () => {
    push.requestPermission.mockResolvedValue('denied');
    wrap();
    fireEvent.click(await screen.findByRole('button', { name: /Dieses Gerät anmelden/ }));
    expect(await screen.findByText(/nicht erlaubt/)).toBeInTheDocument();
    expect(apiMock.subscribeWebPushDevice).not.toHaveBeenCalled();
  });

  it('erkennt das angemeldete Gerät, sendet eine Testnachricht (Polling) und meldet ab', async () => {
    // Browser hat bereits ein Abo, das Backend kennt es
    const { fakeSubscription } = await import('../utils/pushMock.testutil');
    push.subscription = fakeSubscription(ENDPOINT, null);
    await navigator.serviceWorker.register('/sw.js');
    apiMock.listWebPushDevices.mockResolvedValue([device(), device({ id: 'd2', endpoint: 'https://web.push.apple.com/x', geraetename: 'iPad' })]);
    apiMock.testWebPushDevice.mockResolvedValue(device({ test_status: 'RUNNING' }));
    apiMock.getWebPushDevice.mockResolvedValue(device({ test_status: 'SENT', zuletzt: '2026-12-23T11:00:00Z' }));
    apiMock.deleteWebPushDevice.mockResolvedValue({ success: true });
    wrap();

    expect(await screen.findByText('Angemeldet')).toBeInTheDocument();
    expect(screen.getByLabelText('Gerätename')).toHaveValue('Mein Handy');
    expect(screen.getByText('iPad')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /Testnachricht/ }));
    await waitFor(() => expect(apiMock.getWebPushDevice).toHaveBeenCalledWith('d1'), { timeout: 3000 });
    await waitFor(() => expect(notifyMock.success).toHaveBeenCalledWith(expect.stringMatching(/Testnachricht gesendet/)));

    const sub = push.subscription;
    fireEvent.click(screen.getByRole('button', { name: /Abmelden/ }));
    await waitFor(() => expect(apiMock.deleteWebPushDevice).toHaveBeenCalledWith('d1'));
    expect(sub?.unsubscribe).toHaveBeenCalled();
    expect(await screen.findByText('Nicht angemeldet')).toBeInTheDocument();
  });

  it('zeigt den Hinweis, wenn Web-Push in der Installation nicht eingeschaltet ist', async () => {
    apiMock.getWebPushConfig.mockResolvedValue({ verfuegbar: false, public_key: '', hinweis: 'Kanal „Web-Push“ fehlt.' });
    wrap();
    expect(await screen.findByText('Kanal „Web-Push“ fehlt.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Dieses Gerät anmelden/ })).not.toBeInTheDocument();
    expect(screen.getByText(/Home-Bildschirm/)).toBeInTheDocument();
  });

  it('iPhone im Browser: Hinweis auf den Home-Bildschirm statt Anmelden', async () => {
    uninstallPushMock();
    installPushMock('Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) Safari/604.1');
    Object.defineProperty(window, 'matchMedia', { configurable: true, value: vi.fn(() => ({ matches: false })) });
    wrap();
    expect(await screen.findByText(/zuerst KIKokon zum Home-Bildschirm hinzufügen/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Dieses Gerät anmelden/ })).not.toBeInTheDocument();
  });
});
