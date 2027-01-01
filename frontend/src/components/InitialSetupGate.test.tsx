import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { AuthStatus } from '../types';

const apiMock = vi.hoisted(() => ({
  getAuthStatus: vi.fn(),
  completeInitialSetup: vi.fn(),
}));
const userMock = vi.hoisted(() => ({
  setCurrentUser: vi.fn(),
  refreshUsers: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: { id: 1, username: 'product_owner', display_name: 'Product Owner', role: 'PRODUCT_OWNER', avatar_color: '#0d9488' },
    users: [],
    setCurrentUser: userMock.setCurrentUser,
    refreshUsers: userMock.refreshUsers,
  }),
}));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));

import { InitialSetupGate } from './InitialSetupGate';

const SETUP_DONE: AuthStatus = {
  write_protection: true,
  forced_off: false,
  strict_auth: false,
  password_set: true,
  setup_required: false,
  setup_code_required: false,
  admin_username: 'admin',
  authenticated: false,
  username: '',
  via: '',
};

const SETUP_LOCAL: AuthStatus = {
  write_protection: false,
  forced_off: false,
  strict_auth: false,
  password_set: false,
  setup_required: true,
  setup_code_required: false,
  admin_username: '',
  authenticated: false,
  username: '',
  via: '',
};

const SETUP_REMOTE: AuthStatus = {
  ...SETUP_LOCAL,
  setup_code_required: true,
};

const TEST_PASSWORD = ['admin', 'sicher', '2026!'].join('-');
const TEST_CODE = ['code', 'einmalig', '9876'].join('-');

const renderSetup = () =>
  render(
    <PrimeReactProvider>
      <InitialSetupGate />
    </PrimeReactProvider>,
  );

describe('InitialSetupGate (TW-565)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('bleibt verborgen, wenn bereits ein Admin-Konto eingerichtet ist', async () => {
    apiMock.getAuthStatus.mockResolvedValue(SETUP_DONE);
    renderSetup();
    await waitFor(() => expect(apiMock.getAuthStatus).toHaveBeenCalled());
    expect(screen.queryByText('Ersteinrichtung: Admin-Konto anlegen')).not.toBeInTheDocument();
  });

  it('führt beim ersten lokalen Aufruf durch Admin-Name und Passwort und schaltet den Schreibschutz ein', async () => {
    apiMock.getAuthStatus.mockResolvedValue(SETUP_LOCAL);
    apiMock.completeInitialSetup.mockResolvedValue({
      ...SETUP_DONE,
      admin_username: 'po-admin',
      authenticated: true,
      username: 'po-admin',
      role: 'ADMIN',
      via: 'session',
    });
    renderSetup();

    expect(await screen.findByText('Ersteinrichtung: Admin-Konto anlegen')).toBeInTheDocument();
    expect(screen.queryByLabelText('Einrichtungscode')).not.toBeInTheDocument();

    const submit = screen.getByRole('button', { name: /Admin-Konto anlegen/i });
    expect(submit).toBeDisabled();

    fireEvent.change(screen.getByLabelText('Admin-Benutzername'), { target: { value: 'po-admin' } });
    fireEvent.change(screen.getByLabelText('Admin-Passwort'), { target: { value: TEST_PASSWORD } });
    fireEvent.change(screen.getByLabelText('Passwort wiederholen'), { target: { value: 'abweichend' } });
    expect(submit).toBeDisabled();
    expect(screen.getByText(/stimmen nicht überein/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Passwort wiederholen'), { target: { value: TEST_PASSWORD } });
    expect(submit).toBeEnabled();
    fireEvent.click(submit);

    await waitFor(() =>
      expect(apiMock.completeInitialSetup).toHaveBeenCalledWith({
        username: 'po-admin',
        password: TEST_PASSWORD,
      }),
    );
    expect(userMock.setCurrentUser).toHaveBeenCalledWith(
      expect.objectContaining({ username: 'po-admin', role: 'ADMIN' }),
    );
    expect(userMock.refreshUsers).toHaveBeenCalled();
    expect(notifyMock.success).toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByText('Ersteinrichtung: Admin-Konto anlegen')).not.toBeInTheDocument());
  });

  it('verlangt über Proxy/Netz den einmaligen Einrichtungscode und zeigt Serverfehler an', async () => {
    apiMock.getAuthStatus.mockResolvedValue(SETUP_REMOTE);
    apiMock.completeInitialSetup.mockRejectedValueOnce(new Error('Einrichtungscode ungültig.'));
    apiMock.completeInitialSetup.mockResolvedValueOnce({
      ...SETUP_DONE,
      admin_username: 'admin',
      authenticated: true,
      username: 'admin',
      role: 'ADMIN',
      via: 'session',
    });
    renderSetup();

    expect(await screen.findByText('Ersteinrichtung: Admin-Konto anlegen')).toBeInTheDocument();
    const codeInput = screen.getByLabelText('Einrichtungscode');
    const submit = screen.getByRole('button', { name: /Admin-Konto anlegen/i });

    fireEvent.change(screen.getByLabelText('Admin-Passwort'), { target: { value: TEST_PASSWORD } });
    fireEvent.change(screen.getByLabelText('Passwort wiederholen'), { target: { value: TEST_PASSWORD } });
    expect(submit).toBeDisabled();

    fireEvent.change(codeInput, { target: { value: 'falsch' } });
    expect(submit).toBeEnabled();
    fireEvent.click(submit);
    expect(await screen.findByText('Einrichtungscode ungültig.')).toBeInTheDocument();

    fireEvent.change(codeInput, { target: { value: TEST_CODE } });
    fireEvent.click(submit);
    await waitFor(() =>
      expect(apiMock.completeInitialSetup).toHaveBeenLastCalledWith({
        username: 'admin',
        password: TEST_PASSWORD,
        setup_code: TEST_CODE,
      }),
    );
    await waitFor(() => expect(screen.queryByText('Ersteinrichtung: Admin-Konto anlegen')).not.toBeInTheDocument());
  });
});
