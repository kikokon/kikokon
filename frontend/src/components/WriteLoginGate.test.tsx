import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';

const clientMock = vi.hoisted(() => {
  const state: { handler: (() => Promise<boolean>) | null } = { handler: null };
  return {
    state,
    api: { login: vi.fn() },
    setAuthHandler: vi.fn((h: (() => Promise<boolean>) | null) => {
      state.handler = h;
    }),
  };
});
const userMock = vi.hoisted(() => ({
  setCurrentUser: vi.fn(),
  refreshUsers: vi.fn(),
}));
vi.mock('../api/client', () => ({ api: clientMock.api, setAuthHandler: clientMock.setAuthHandler }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({
    currentUser: { username: 'po-test', display_name: 'PO Test', role: 'PRODUCT_OWNER' },
    setCurrentUser: userMock.setCurrentUser,
    refreshUsers: userMock.refreshUsers,
  }),
}));

import { WriteLoginGate } from './WriteLoginGate';

const SAMPLE_PW = ['konto', 'pass', '2026!'].join('-');

const renderGate = () =>
  render(
    <PrimeReactProvider>
      <WriteLoginGate />
    </PrimeReactProvider>,
  );

describe('WriteLoginGate (TW-566)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clientMock.state.handler = null;
  });

  it('fragt nach Benutzername und eigenem Passwort ohne Rollenwahl und übernimmt die Server-Rolle', async () => {
    clientMock.api.login.mockResolvedValue({
      write_protection: true,
      forced_off: false,
      password_set: true,
      authenticated: true,
      username: 'dev-test',
      role: 'DEVELOPER',
      via: 'session',
    });
    renderGate();
    expect(screen.queryByText('Anmelden zum Ändern')).not.toBeInTheDocument();

    let result: Promise<boolean>;
    act(() => {
      result = clientMock.state.handler!();
    });
    expect(await screen.findByText('Anmelden zum Ändern')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'KIKokon' })).toHaveAttribute('src', '/brand/KIKokon-horizontal-light.svg');
    expect(screen.getByText('Viele Fäden. Ein Ergebnis.')).toBeInTheDocument();
    // Keine Rollenwahl in der Anmeldemaske
    expect(screen.queryByLabelText(/Rolle/i)).not.toBeInTheDocument();

    const userInput = screen.getByLabelText('Benutzername');
    fireEvent.change(userInput, { target: { value: 'dev-test' } });
    fireEvent.change(screen.getByLabelText('Passwort'), { target: { value: SAMPLE_PW } });
    fireEvent.click(screen.getByRole('button', { name: 'Anmelden' }));

    await waitFor(() =>
      expect(clientMock.api.login).toHaveBeenCalledWith({ username: 'dev-test', password: SAMPLE_PW }),
    );
    expect(userMock.setCurrentUser).toHaveBeenCalledWith(
      expect.objectContaining({ username: 'dev-test', role: 'DEVELOPER' }),
    );
    await expect(result!).resolves.toBe(true);
    await waitFor(() => expect(screen.queryByText('Anmelden zum Ändern')).not.toBeInTheDocument());
  });

  it('zeigt eine Fehlermeldung an und lässt wartende Aktionen beim Abbrechen fallen', async () => {
    clientMock.api.login.mockRejectedValue(
      new Error('Benutzername oder Passwort stimmt nicht, oder das Konto ist gesperrt.'),
    );
    renderGate();
    let first: Promise<boolean>;
    let second: Promise<boolean>;
    act(() => {
      first = clientMock.state.handler!();
      second = clientMock.state.handler!();
    });
    fireEvent.change(await screen.findByLabelText('Passwort'), { target: { value: 'falsch' } });
    fireEvent.click(screen.getByRole('button', { name: 'Anmelden' }));
    expect(
      await screen.findByText('Benutzername oder Passwort stimmt nicht, oder das Konto ist gesperrt.'),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Abbrechen' }));
    await expect(first!).resolves.toBe(false);
    await expect(second!).resolves.toBe(false);
  });
});
