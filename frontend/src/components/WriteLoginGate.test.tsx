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
vi.mock('../api/client', () => ({ api: clientMock.api, setAuthHandler: clientMock.setAuthHandler }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({ currentUser: { username: 'morgan', display_name: 'Morgan (Product Owner)', role: 'PRODUCT_OWNER' } }),
}));

import { WriteLoginGate } from './WriteLoginGate';

const renderGate = () =>
  render(
    <PrimeReactProvider>
      <WriteLoginGate />
    </PrimeReactProvider>,
  );

describe('WriteLoginGate (7.1)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clientMock.state.handler = null;
  });

  it('fragt nach dem Schreib-Passwort, meldet den gewählten Benutzer an und gibt die Aktion frei', async () => {
    clientMock.api.login.mockResolvedValue({ authenticated: true });
    renderGate();
    expect(screen.queryByText('Anmelden zum Ändern')).not.toBeInTheDocument();

    let result: Promise<boolean>;
    act(() => {
      result = clientMock.state.handler!();
    });
    expect(await screen.findByText('Anmelden zum Ändern')).toBeInTheDocument();
    expect(screen.getByText('Morgan (Product Owner)')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'KIKokon' })).toHaveAttribute('src', '/brand/KIKokon-horizontal-light.svg');
    expect(screen.getByText('Viele Fäden. Ein Ergebnis.')).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Schreib-Passwort'), { target: { value: 'sicheres-passwort' } });
    fireEvent.click(screen.getByRole('button', { name: 'Anmelden' }));

    await waitFor(() => expect(clientMock.api.login).toHaveBeenCalledWith({ username: 'morgan', role: 'PRODUCT_OWNER', password: 'sicheres-passwort' }));
    await expect(result!).resolves.toBe(true);
    await waitFor(() => expect(screen.queryByText('Anmelden zum Ändern')).not.toBeInTheDocument());
  });

  it('zeigt ein falsches Passwort an und lässt die Aktion beim Abbrechen fallen', async () => {
    clientMock.api.login.mockRejectedValue(new Error('Das Schreib-Passwort stimmt nicht.'));
    renderGate();
    let first: Promise<boolean>;
    let second: Promise<boolean>;
    act(() => {
      first = clientMock.state.handler!();
      second = clientMock.state.handler!(); // zweiter abgelehnter Aufruf: derselbe Dialog
    });
    fireEvent.change(await screen.findByLabelText('Schreib-Passwort'), { target: { value: 'falsch' } });
    fireEvent.click(screen.getByRole('button', { name: 'Anmelden' }));
    expect(await screen.findByText('Das Schreib-Passwort stimmt nicht.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Abbrechen' }));
    await expect(first!).resolves.toBe(false);
    await expect(second!).resolves.toBe(false);
  });
});
