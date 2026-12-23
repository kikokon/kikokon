import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { AuthStatus } from '../types';

const apiMock = vi.hoisted(() => ({
  getAuthStatus: vi.fn(),
  listApiTokens: vi.fn(),
  setWriteProtection: vi.fn(),
  createApiToken: vi.fn(),
  revokeApiToken: vi.fn(),
  logout: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));

import { WriteProtectionSettings } from './WriteProtectionSettings';

const OFF: AuthStatus = { write_protection: false, forced_off: false, password_set: false, authenticated: false, username: '', via: '' };
const ON: AuthStatus = { write_protection: true, forced_off: false, password_set: true, authenticated: true, username: 'morgan', via: 'session' };

const renderSettings = () =>
  render(
    <PrimeReactProvider>
      <WriteProtectionSettings />
    </PrimeReactProvider>,
  );

describe('WriteProtectionSettings (7.1)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.listApiTokens.mockResolvedValue([]);
  });

  it('schaltet den Schutz erst mit einem ausreichend langen Passwort ein', async () => {
    apiMock.getAuthStatus.mockResolvedValue(OFF);
    apiMock.setWriteProtection.mockResolvedValue(ON);
    renderSettings();

    const enable = await screen.findByRole('button', { name: 'Schreibschutz einschalten' });
    expect(screen.getByText('ausgeschaltet')).toBeInTheDocument();
    expect(enable).toBeDisabled();
    const input = screen.getByLabelText('Schreib-Passwort festlegen');
    fireEvent.change(input, { target: { value: 'kurz' } });
    expect(enable).toBeDisabled();
    fireEvent.change(input, { target: { value: 'sicheres-passwort' } });
    fireEvent.click(enable);
    await waitFor(() => expect(apiMock.setWriteProtection).toHaveBeenCalledWith({ enabled: true, password: 'sicheres-passwort' }));
    await waitFor(() => expect(notifyMock.success).toHaveBeenCalled());
  });

  it('zeigt bei eingeschaltetem Schutz Anmeldung, Ausschalten und Tokens', async () => {
    apiMock.getAuthStatus.mockResolvedValue(ON);
    apiMock.listApiTokens.mockResolvedValue([
      { id: 'a1', name: 'Claude am Worker', role: 'ARCHITECT', created_at: '2026-12-08T10:00:00Z', created_by: 'morgan' },
    ]);
    apiMock.createApiToken.mockResolvedValue({
      id: 'b2',
      name: 'PC',
      role: 'DEVELOPER',
      created_at: '2026-12-08T11:00:00Z',
      created_by: 'morgan',
      token: 'tw_geheim123',
    });
    apiMock.revokeApiToken.mockResolvedValue({ success: true });
    apiMock.setWriteProtection.mockResolvedValue(OFF);
    renderSettings();

    expect(await screen.findByText('eingeschaltet')).toBeInTheDocument();
    expect(screen.getByText('angemeldet als morgan')).toBeInTheDocument();
    const list = screen.getByRole('list', { name: 'API-Tokens' });
    expect(within(list).getByText(/Claude am Worker/)).toBeInTheDocument();
    expect(within(list).getByText('ARCHITECT')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Name des neuen Tokens'), { target: { value: 'PC' } });
    fireEvent.click(screen.getByRole('button', { name: 'Token erzeugen' }));
    await waitFor(() => expect(apiMock.createApiToken).toHaveBeenCalledWith('PC', 'DEVELOPER'));
    expect(await screen.findByTestId('new-token')).toHaveTextContent('tw_geheim123');
    expect(screen.getByTestId('new-token')).toHaveTextContent('DEVELOPER');
    expect(screen.getByTestId('new-token')).toHaveTextContent('wird nur jetzt angezeigt');

    const revokeBtn = screen.getByRole('button', { name: 'Claude am Worker widerrufen' });
    await waitFor(() => expect(revokeBtn).toBeEnabled());
    fireEvent.click(revokeBtn);
    await waitFor(() => expect(apiMock.revokeApiToken).toHaveBeenCalledWith('a1'));

    const disableBtn = screen.getByRole('button', { name: 'Schreibschutz ausschalten' });
    await waitFor(() => expect(disableBtn).toBeEnabled());
    fireEvent.click(disableBtn);
    await waitFor(() => expect(apiMock.setWriteProtection).toHaveBeenCalledWith({ enabled: false }));
    await waitFor(() => expect(notifyMock.success).toHaveBeenCalledWith('Schreibschutz ausgeschaltet.'));
  });

  it('lässt die Rolle beim Anlegen eines Tokens wählen und zeigt sie in der Liste', async () => {
    apiMock.getAuthStatus.mockResolvedValue(ON);
    apiMock.listApiTokens.mockResolvedValue([
      { id: 't1', name: 'Alt-Token', role: 'ARCHITECT', created_at: '2026-12-01T10:00:00Z', created_by: 'morgan' },
      { id: 't2', name: 'CI-Worker', role: 'DEVELOPER', created_at: '2026-12-20T10:00:00Z', created_by: 'morgan' },
    ]);
    apiMock.createApiToken.mockResolvedValue({
      id: 't3',
      name: 'Release-Bot',
      role: 'PRODUCT_OWNER',
      created_at: '2026-12-20T10:05:00Z',
      created_by: 'morgan',
      token: 'tw_po_secret',
    });
    renderSettings();

    const list = await screen.findByRole('list', { name: 'API-Tokens' });
    expect(within(list).getByText('ARCHITECT')).toBeInTheDocument();
    expect(within(list).getByText('DEVELOPER')).toBeInTheDocument();

    const roleDropdown = screen.getByTestId('new-token-role');
    fireEvent.click(roleDropdown);
    const panel = await waitFor(() => {
      const found = document.querySelector('.p-dropdown-panel');
      if (!found) throw new Error('Dropdown ist nicht offen');
      return found as HTMLElement;
    });
    fireEvent.click(within(panel).getByText('Product Owner (PRODUCT_OWNER)'));

    fireEvent.change(screen.getByLabelText('Name des neuen Tokens'), { target: { value: 'Release-Bot' } });
    fireEvent.click(screen.getByRole('button', { name: 'Token erzeugen' }));
    await waitFor(() => expect(apiMock.createApiToken).toHaveBeenCalledWith('Release-Bot', 'PRODUCT_OWNER'));
    expect(await screen.findByTestId('new-token')).toHaveTextContent('PRODUCT_OWNER');
  });

  it('sagt, wenn der Schutz über die Umgebung abgeschaltet ist, und meldet Serverfehler', async () => {
    apiMock.getAuthStatus.mockResolvedValue({ ...OFF, password_set: true, forced_off: true });
    apiMock.setWriteProtection.mockRejectedValue(new Error('Bitte zuerst ein Schreib-Passwort vergeben.'));
    renderSettings();
    expect(await screen.findByText(/über die Umgebung abgeschaltet/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Schreibschutz einschalten' }));
    await waitFor(() => expect(notifyMock.error).toHaveBeenCalledWith('Bitte zuerst ein Schreib-Passwort vergeben.'));
  });

  it('bleibt leer, wenn der Stand nicht abrufbar ist', async () => {
    apiMock.getAuthStatus.mockRejectedValue(new Error('offline'));
    renderSettings();
    await waitFor(() => expect(apiMock.getAuthStatus).toHaveBeenCalled());
    expect(screen.queryByTestId('write-protection')).not.toBeInTheDocument();
  });

  it('sperrt den Schreibschutz bei strikter Anmeldung mit Hinweis „durch Profil festgelegt“', async () => {
    apiMock.getAuthStatus.mockResolvedValue({
      ...ON,
      strict_auth: true,
      via: 'token',
      username: 'admin-token',
      role: 'ADMIN',
    });
    renderSettings();

    expect(await screen.findByText('Pflichtanmeldung aktiv')).toBeInTheDocument();
    expect(screen.getByText('durch Profil festgelegt')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Schreibschutz ausschalten' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Token erzeugen' })).toBeDisabled();
  });
});
