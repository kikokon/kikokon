import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { AccountInfo, AuthStatus } from '../types';

const apiMock = vi.hoisted(() => ({
  getAuthStatus: vi.fn(),
  listApiTokens: vi.fn(),
  setWriteProtection: vi.fn(),
  createApiToken: vi.fn(),
  revokeApiToken: vi.fn(),
  logout: vi.fn(),
  listAccounts: vi.fn(),
  createAccount: vi.fn(),
  updateAccount: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));

import { WriteProtectionSettings } from './WriteProtectionSettings';

const NEW_USER_PW = ['neu', 'pass', '2026!'].join('-');

const OFF_NO_ADMIN: AuthStatus = {
  write_protection: false,
  forced_off: false,
  password_set: false,
  authenticated: false,
  username: '',
  role: '',
  via: '',
};
const OFF_WITH_ADMIN: AuthStatus = {
  write_protection: false,
  forced_off: false,
  password_set: true,
  authenticated: true,
  username: 'admin-test',
  role: 'ADMIN',
  via: 'session',
};
const ON_ADMIN: AuthStatus = {
  write_protection: true,
  forced_off: false,
  password_set: true,
  authenticated: true,
  username: 'admin-test',
  role: 'ADMIN',
  via: 'session',
};
const ON_ARCH: AuthStatus = {
  write_protection: true,
  forced_off: false,
  password_set: true,
  authenticated: true,
  username: 'arch-test',
  role: 'ARCHITECT',
  via: 'session',
};

const SAMPLE_ACCOUNTS: AccountInfo[] = [
  {
    id: 1,
    username: 'admin-test',
    display_name: 'Admin Test',
    role: 'ADMIN',
    is_active: true,
    has_password: true,
  },
  {
    id: 2,
    username: 'dev-test',
    display_name: 'Dev Test',
    role: 'DEVELOPER',
    is_active: true,
    has_password: true,
  },
];

const renderSettings = () =>
  render(
    <PrimeReactProvider>
      <WriteProtectionSettings />
    </PrimeReactProvider>,
  );

describe('WriteProtectionSettings & Kontenverwaltung (TW-566)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.listApiTokens.mockResolvedValue([]);
    apiMock.listAccounts.mockResolvedValue(SAMPLE_ACCOUNTS);
  });

  it('bietet kein gemeinsames Schreib-Passwort mehr an und schaltet den Schutz nur bei vorhandenem Admin-Konto ein', async () => {
    apiMock.getAuthStatus.mockResolvedValue(OFF_NO_ADMIN);
    renderSettings();

    const enable = await screen.findByRole('button', { name: 'Schreibschutz einschalten' });
    expect(screen.getByText('ausgeschaltet')).toBeInTheDocument();
    expect(enable).toBeDisabled();
    expect(screen.queryByLabelText(/Schreib-Passwort/i)).not.toBeInTheDocument();
  });

  it('ermöglicht ADMIN das Ein-/Ausschalten des Schutzes und die Token-Verwaltung', async () => {
    apiMock.getAuthStatus.mockResolvedValue(OFF_WITH_ADMIN);
    apiMock.setWriteProtection.mockResolvedValue(ON_ADMIN);
    renderSettings();

    const enable = await screen.findByRole('button', { name: 'Schreibschutz einschalten' });
    expect(enable).toBeEnabled();
    fireEvent.click(enable);
    await waitFor(() => expect(apiMock.setWriteProtection).toHaveBeenCalledWith({ enabled: true }));
    await waitFor(() => expect(notifyMock.success).toHaveBeenCalled());
  });

  it('ermöglicht nur ADMIN das Anlegen, Rollenändern und Sperren von Benutzerkonten', async () => {
    apiMock.getAuthStatus.mockResolvedValue(ON_ADMIN);
    apiMock.createAccount.mockResolvedValue({
      id: 3,
      username: 'po-test',
      display_name: 'PO Test',
      role: 'PRODUCT_OWNER',
      is_active: true,
      has_password: true,
    });
    apiMock.updateAccount.mockResolvedValue({
      ...SAMPLE_ACCOUNTS[1],
      is_active: false,
    });
    renderSettings();

    const accountsCard = await screen.findByTestId('account-management');
    expect(within(accountsCard).getByText('admin-test')).toBeInTheDocument();
    expect(within(accountsCard).getByText('dev-test')).toBeInTheDocument();

    // Neues Konto anlegen
    fireEvent.change(within(accountsCard).getByLabelText('Benutzername'), { target: { value: 'po-test' } });
    fireEvent.change(within(accountsCard).getByLabelText('Anzeigename (optional)'), { target: { value: 'PO Test' } });
    fireEvent.change(within(accountsCard).getByLabelText('Passwort (mind. 8 Zeichen)'), {
      target: { value: NEW_USER_PW },
    });

    const roleDropdown = within(accountsCard).getByTestId('new-account-role');
    fireEvent.click(roleDropdown);
    const panel = await waitFor(() => {
      const found = document.querySelector('.p-dropdown-panel');
      if (!found) throw new Error('Dropdown ist nicht offen');
      return found as HTMLElement;
    });
    fireEvent.click(within(panel).getByText('Product Owner (PRODUCT_OWNER)'));

    fireEvent.click(within(accountsCard).getByRole('button', { name: 'Konto anlegen' }));
    await waitFor(() =>
      expect(apiMock.createAccount).toHaveBeenCalledWith({
        username: 'po-test',
        display_name: 'PO Test',
        role: 'PRODUCT_OWNER',
        password: NEW_USER_PW,
      }),
    );

    // Konto sperren
    const lockBtn = within(accountsCard).getByRole('button', { name: 'dev-test sperren' });
    fireEvent.click(lockBtn);
    await waitFor(() => expect(apiMock.updateAccount).toHaveBeenCalledWith(2, { is_active: false }));

    // Rolle eines bestehenden Kontos ändern
    // Das Panel des ersten Dropdowns kann in jsdom im DOM hängen bleiben;
    // daher gezielt das neu geöffnete Panel nehmen.
    const panelsBefore = new Set(document.querySelectorAll('.p-dropdown-panel'));
    const devRoleDropdown = within(accountsCard).getByTestId('account-role-2');
    fireEvent.click(devRoleDropdown);
    const rolePanel = await waitFor(() => {
      const found = Array.from(document.querySelectorAll('.p-dropdown-panel')).find(
        (p) => !panelsBefore.has(p),
      );
      if (!found) throw new Error('Dropdown ist nicht offen');
      return found as HTMLElement;
    });
    fireEvent.click(within(rolePanel).getByText('Architekt (ARCHITECT)'));
    await waitFor(() => expect(apiMock.updateAccount).toHaveBeenCalledWith(2, { role: 'ARCHITECT' }));
  });

  it('blendet die Kontenverwaltung für Nicht-ADMIN-Rollen (z. B. ARCHITECT) aus', async () => {
    apiMock.getAuthStatus.mockResolvedValue(ON_ARCH);
    renderSettings();

    expect(await screen.findByText('angemeldet als arch-test')).toBeInTheDocument();
    expect(apiMock.listAccounts).not.toHaveBeenCalled();
    expect(apiMock.listApiTokens).not.toHaveBeenCalled();
    expect(screen.getByText(/nur von einem angemeldeten Administrator/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Konto anlegen' })).not.toBeInTheDocument();
  });

  it('zeigt bei eingeschaltetem Schutz Anmeldung, Ausschalten und Tokens', async () => {
    apiMock.getAuthStatus.mockResolvedValue(ON_ADMIN);
    apiMock.listApiTokens.mockResolvedValue([
      { id: 'a1', name: 'Claude am Worker', role: 'ARCHITECT', created_at: '2026-12-08T10:00:00Z', created_by: 'admin-test' },
    ]);
    apiMock.createApiToken.mockResolvedValue({
      id: 'b2',
      name: 'PC',
      role: 'DEVELOPER',
      created_at: '2026-12-08T11:00:00Z',
      created_by: 'admin-test',
      token: 'tw_sample_tok',
    });
    apiMock.revokeApiToken.mockResolvedValue({ success: true });
    apiMock.setWriteProtection.mockResolvedValue(OFF_WITH_ADMIN);
    renderSettings();

    expect(await screen.findByText('eingeschaltet')).toBeInTheDocument();
    expect(screen.getByText('angemeldet als admin-test')).toBeInTheDocument();
    const list = screen.getByRole('list', { name: 'API-Tokens' });
    expect(within(list).getByText(/Claude am Worker/)).toBeInTheDocument();
    expect(within(list).getByText('ARCHITECT')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Name des neuen Tokens'), { target: { value: 'PC' } });
    fireEvent.click(screen.getByRole('button', { name: 'Token erzeugen' }));
    await waitFor(() => expect(apiMock.createApiToken).toHaveBeenCalledWith('PC', 'DEVELOPER'));
    expect(await screen.findByTestId('new-token')).toHaveTextContent('tw_sample_tok');

    const revokeBtn = screen.getByRole('button', { name: 'Claude am Worker widerrufen' });
    await waitFor(() => expect(revokeBtn).toBeEnabled());
    fireEvent.click(revokeBtn);
    await waitFor(() => expect(apiMock.revokeApiToken).toHaveBeenCalledWith('a1'));

    const disableBtn = screen.getByRole('button', { name: 'Schreibschutz ausschalten' });
    await waitFor(() => expect(disableBtn).toBeEnabled());
    fireEvent.click(disableBtn);
    await waitFor(() => expect(apiMock.setWriteProtection).toHaveBeenCalledWith({ enabled: false }));
  });

  it('sagt, wenn der Schutz über die Umgebung abgeschaltet ist, und meldet Serverfehler', async () => {
    apiMock.getAuthStatus.mockResolvedValue({ ...OFF_WITH_ADMIN, forced_off: true });
    apiMock.setWriteProtection.mockRejectedValue(new Error('Bitte zuerst ein aktives Admin-Konto mit Passwort einrichten.'));
    renderSettings();
    expect(await screen.findByText(/über die Umgebung abgeschaltet/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Schreibschutz einschalten' }));
    await waitFor(() =>
      expect(notifyMock.error).toHaveBeenCalledWith('Bitte zuerst ein aktives Admin-Konto mit Passwort einrichten.'),
    );
  });

  it('verknüpft Konten nur hinter einem Anmelde-Proxy mit einer Kennung', async () => {
    const account: AccountInfo = {
      id: 7, username: 'anna', display_name: 'Anna', role: 'DEVELOPER', is_active: true, has_password: false,
    };
    apiMock.getAuthStatus.mockResolvedValue({ ...ON_ADMIN, via: 'proxy' });
    apiMock.listAccounts.mockResolvedValue([account, { ...account, id: 8, username: 'eva', proxy_subject: '', email: 'eva@example.org' }]);
    apiMock.updateAccount.mockResolvedValue({});
    renderSettings();
    expect(await screen.findByText('eva@example.org')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Kennung für anna ändern' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Kennung für eva ändern' }));
    fireEvent.change(screen.getByLabelText('Kennung aus der Anmeldung über den Proxy'), { target: { value: ' 3f1c-eva ' } });
    fireEvent.click(screen.getByRole('button', { name: 'Kennung speichern' }));
    await waitFor(() => expect(apiMock.updateAccount).toHaveBeenCalledWith(8, { proxy_subject: '3f1c-eva' }));
  });

  it('bleibt leer, wenn der Stand nicht abrufbar ist', async () => {
    apiMock.getAuthStatus.mockRejectedValue(new Error('offline'));
    renderSettings();
    await waitFor(() => expect(apiMock.getAuthStatus).toHaveBeenCalled());
    expect(screen.queryByTestId('write-protection')).not.toBeInTheDocument();
  });

  it('sperrt den Schreibschutz bei strikter Anmeldung mit Hinweis „durch Profil festgelegt“', async () => {
    apiMock.getAuthStatus.mockResolvedValue({
      ...ON_ADMIN,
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
