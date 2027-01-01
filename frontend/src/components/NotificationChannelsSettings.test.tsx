import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { NotificationChannel, NotificationChannelType } from '../types';

const apiMock = vi.hoisted(() => ({
  listNotificationChannelTypes: vi.fn(),
  listNotificationChannels: vi.fn(),
  createNotificationChannel: vi.fn(),
  updateNotificationChannel: vi.fn(),
  deleteNotificationChannel: vi.fn(),
  startNotificationTest: vi.fn(),
  getNotificationTest: vi.fn(),
  listNotificationDeliveries: vi.fn(),
}));
const user = vi.hoisted(() => ({ role: 'ADMIN' }));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: { id: 1, username: 'admin-test', display_name: 'Admin', role: user.role, avatar_color: '#0d9488' },
    users: [],
    setCurrentUser: vi.fn(),
    refreshUsers: vi.fn(),
  }),
}));

import { NotificationChannelForm, NotificationChannelsSettings } from './NotificationChannelsSettings';

const TYPES: NotificationChannelType[] = [
  { typ: 'MQTT', label: 'MQTT', felder: [], geheimnis_label: 'Passwort' },
  { typ: 'EMAIL', label: 'E-Mail', felder: [], geheimnis_label: 'SMTP-Passwort' },
  { typ: 'WEBHOOK', label: 'Webhook', felder: [], geheimnis_label: 'Token (Header-Wert)' },
];

const CHANNEL: NotificationChannel = {
  id: 'c1',
  typ: 'WEBHOOK',
  name: 'ntfy',
  aktiv: true,
  einstellungen: { url: 'https://ntfy.example.org/kikokon' },
  has_geheimnis: true,
  gruppen: ['entscheidung', 'fehler'],
  ruhezeit_von: null,
  ruhezeit_bis: null,
  ruhezeit_modus: 'verwerfen',
  verfuegbar: true,
  created_at: '2026-12-23T10:00:00Z',
  updated_at: '2026-12-23T10:00:00Z',
};

const wrap = (ui: React.ReactNode) => render(<PrimeReactProvider>{ui}</PrimeReactProvider>);

describe('NotificationChannelForm (TW-416)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('legt einen MQTT-Kanal mit Ab-Werk-Gruppen und Typ-Feldern an', async () => {
    const onSaved = vi.fn();
    apiMock.createNotificationChannel.mockResolvedValue({ ...CHANNEL, id: 'n1', typ: 'MQTT', name: 'Broker' });
    wrap(<NotificationChannelForm types={TYPES} onSaved={onSaved} onCancel={vi.fn()} />);

    // Ab Werk: Entscheidung und Fehler an, Kontingent und Info aus
    expect(screen.getByLabelText(/^Entscheidung/)).toBeChecked();
    expect(screen.getByLabelText(/^Fehler/)).toBeChecked();
    expect(screen.getByLabelText(/^Kontingent/)).not.toBeChecked();
    expect(screen.getByLabelText(/^Info/)).not.toBeChecked();
    // Platzhalter statt Vorbelegung
    expect(screen.getByLabelText('Broker-Host')).toHaveValue('');
    expect(screen.getByLabelText('Broker-Host')).toHaveAttribute('placeholder', 'z. B. mqtt.example.org');

    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Broker' } });
    fireEvent.change(screen.getByLabelText('Broker-Host'), { target: { value: 'mqtt.example.org' } });
    fireEvent.change(screen.getByLabelText('Port'), { target: { value: '8883' } });
    fireEvent.click(screen.getByLabelText(/^Info/));
    fireEvent.click(screen.getByRole('button', { name: 'Kanal speichern' }));

    await waitFor(() => expect(apiMock.createNotificationChannel).toHaveBeenCalled());
    const data = apiMock.createNotificationChannel.mock.calls[0][0];
    expect(data.typ).toBe('MQTT');
    expect(data.einstellungen).toMatchObject({ host: 'mqtt.example.org', port: 8883, tls: false, tls_ca_pruefen: true });
    expect(data.gruppen).toEqual(['entscheidung', 'fehler', 'info']);
    expect(data).not.toHaveProperty('geheimnis');
    expect(data.ruhezeit_von).toBeNull();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(notifyMock.success).toHaveBeenCalled();
  });

  it('zeigt beim Bearbeiten nur „gesetzt“ und sendet ein leeres Geheimnis nicht mit', async () => {
    apiMock.updateNotificationChannel.mockResolvedValue(CHANNEL);
    wrap(<NotificationChannelForm types={TYPES} channel={CHANNEL} onSaved={vi.fn()} onCancel={vi.fn()} />);

    const secret = screen.getByLabelText('Token (Header-Wert) (gesetzt)');
    expect(secret).toHaveValue('');
    expect(screen.getByLabelText('URL')).toHaveValue('https://ntfy.example.org/kikokon');
    expect(screen.queryByLabelText('Kanaltyp')).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Kanal speichern' }));
    await waitFor(() => expect(apiMock.updateNotificationChannel).toHaveBeenCalled());
    const [id, data] = apiMock.updateNotificationChannel.mock.calls[0];
    expect(id).toBe('c1');
    expect(data).not.toHaveProperty('geheimnis');
    expect(data).not.toHaveProperty('typ');
    expect(data.einstellungen).toEqual({ url: 'https://ntfy.example.org/kikokon' });
  });

  it('zeigt Fehler des Backends inline statt per alert', async () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => undefined);
    apiMock.updateNotificationChannel.mockRejectedValue(new Error('Webhook: URL ist ungültig.'));
    wrap(<NotificationChannelForm types={TYPES} channel={CHANNEL} onSaved={vi.fn()} onCancel={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Kanal speichern' }));
    expect(await screen.findByText('Webhook: URL ist ungültig.')).toBeInTheDocument();
    expect(alertSpy).not.toHaveBeenCalled();
    alertSpy.mockRestore();
  });

  it('verlangt Beginn und Ende der Ruhezeit', async () => {
    wrap(<NotificationChannelForm types={TYPES} channel={CHANNEL} onSaved={vi.fn()} onCancel={vi.fn()} />);
    fireEvent.change(screen.getByLabelText('Von'), { target: { value: '22:00' } });
    fireEvent.click(screen.getByRole('button', { name: 'Kanal speichern' }));
    expect(await screen.findByText(/Ruhezeit braucht Beginn und Ende/)).toBeInTheDocument();
    expect(apiMock.updateNotificationChannel).not.toHaveBeenCalled();
  });
});

describe('NotificationChannelsSettings (TW-416)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.listNotificationChannelTypes.mockResolvedValue(TYPES);
    apiMock.listNotificationChannels.mockResolvedValue([CHANNEL]);
    user.role = 'ADMIN';
  });

  it('fragt die Kanäle für Nicht-ADMIN nicht ab und nennt den Grund', async () => {
    user.role = 'PRODUCT_OWNER';
    wrap(<NotificationChannelsSettings />);
    expect(await screen.findByText('Kanäle sieht und verwaltet nur ADMIN.')).toBeInTheDocument();
    expect(screen.queryByText('Noch kein Kanal angelegt.')).not.toBeInTheDocument();
    expect(apiMock.listNotificationChannels).not.toHaveBeenCalled();
    expect(notifyMock.error).not.toHaveBeenCalled();
  });

  it('sendet die Testnachricht im Hintergrund und zeigt das Ergebnis per Polling', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      apiMock.startNotificationTest.mockResolvedValue({ status: 'RUNNING', fehler: '', gestartet_at: null, beendet_at: null });
      apiMock.getNotificationTest.mockResolvedValue({ status: 'FAILED', fehler: 'Webhook: Host nicht erlaubt.', gestartet_at: null, beendet_at: null });
      wrap(<NotificationChannelsSettings />);
      fireEvent.click(await screen.findByRole('button', { name: 'Testnachricht senden' }));
      await waitFor(() => expect(apiMock.startNotificationTest).toHaveBeenCalledWith('c1'));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(await screen.findByText('Webhook: Host nicht erlaubt.')).toBeInTheDocument();
      expect(apiMock.getNotificationTest).toHaveBeenCalledWith('c1');
    } finally {
      vi.useRealTimers();
    }
  });

  it('zeigt das Zustellprotokoll mit Status und Fehlertext', async () => {
    apiMock.listNotificationDeliveries.mockResolvedValue([
      {
        id: 1, status: 'FAILED', versuche: 5, letzter_fehler: 'ConnectionError: nicht erreichbar',
        created_at: '2026-12-23T10:00:00Z', sent_at: null, next_try_at: null,
        art: 'halt', gruppe: 'fehler', code: 'CI_FAILED', titel: 'TW-1 hält an (CI_FAILED)',
      },
    ]);
    wrap(<NotificationChannelsSettings />);
    fireEvent.click(await screen.findByRole('button', { name: 'Zustellungen' }));
    expect(await screen.findByText('ConnectionError: nicht erreichbar')).toBeInTheDocument();
    expect(screen.getByText('Fehlgeschlagen')).toBeInTheDocument();
    expect(screen.getByText('TW-1 hält an (CI_FAILED)')).toBeInTheDocument();
  });

  it('löscht erst nach Bestätigung', async () => {
    apiMock.deleteNotificationChannel.mockResolvedValue({ success: true });
    wrap(<NotificationChannelsSettings />);
    fireEvent.click(await screen.findByRole('button', { name: 'Löschen' }));
    expect(apiMock.deleteNotificationChannel).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Ja, löschen' }));
    await waitFor(() => expect(apiMock.deleteNotificationChannel).toHaveBeenCalledWith('c1'));
  });
});

describe('NotificationChannelForm Web-Push (TW-417)', () => {
  it('zeigt für Web-Push kein Geheimnis-Feld, aber die Entwarnungs-Einstellung', () => {
    const types: NotificationChannelType[] = [{ typ: 'WEBPUSH', label: 'Web-Push', felder: ['entwarnung'], geheimnis_label: '' }];
    wrap(<NotificationChannelForm types={types} onSaved={vi.fn()} onCancel={vi.fn()} />);
    expect(screen.getByText('Wenn ein Halt endet')).toBeInTheDocument();
    expect(screen.queryByText(/nicht gesetzt/)).not.toBeInTheDocument();
    expect(screen.queryByText(/verschlüsselt gespeichert/)).not.toBeInTheDocument();
  });
});
