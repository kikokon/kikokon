import type { ReactNode } from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { Link } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from './api/client';
import { useLeaveGuard } from './hooks/useLeaveGuard';
import { setBasePath } from './utils/basePath.testutil';

const { ask, passthrough } = vi.hoisted(() => ({
  ask: vi.fn(),
  passthrough: ({ children }: { children?: ReactNode }) => <>{children}</>,
}));
vi.mock('./context/ProjectContext', () => ({ ProjectProvider: passthrough }));
vi.mock('./context/ReleaseGateContext', () => ({ ReleaseGateProvider: passthrough }));
vi.mock('./components/AppShell', () => ({ AppShell: passthrough }));
vi.mock('./components/WriteLoginGate', () => ({ WriteLoginGate: () => null }));
vi.mock('./pages/DashboardPage', () => ({ DashboardPage: () => <p>Übersicht</p> }));
vi.mock('./pages/TasksPage', () => ({ TasksPage: () => <p>Aufgaben</p> }));
vi.mock('./pages/SettingsPage', () => ({
  SettingsPage: () => {
    useLeaveGuard(true, '/settings', ask);
    return <><Link to="/settings/ki">Bereich</Link><Link to="/tasks">Weg</Link></>;
  },
}));

import App from './App';

const BASE = '/org.example.kikokon-t';
const open = (path: string) => {
  window.history.replaceState(null, '', path);
  render(<App />);
};

describe.each([['an der Wurzel', ''], ['unter einem Unterpfad', BASE]])('Router %s', (_name, base) => {
  beforeEach(() => setBasePath(base));
  afterEach(() => {
    setBasePath('');
    window.history.replaceState(null, '', '/');
    vi.restoreAllMocks();
    ask.mockClear();
  });

  it('öffnet Seiten direkt', () => {
    open(`${base}/tasks?q=1`);
    expect(screen.getByText('Aufgaben')).toBeInTheDocument();
  });

  it('löst Kurzlinks auf und führt mit Schrägstrich zur Übersicht', async () => {
    const resolve = vi.spyOn(api, 'resolveShortLink').mockResolvedValue([]);
    open(`${base}/KASSE/DRAFT-13`);
    const home = await screen.findByRole('link', { name: 'Zur Übersicht' });
    expect(resolve).toHaveBeenCalledWith('KASSE/DRAFT-13');
    expect(home).toHaveAttribute('href', `${base}/`);
    act(() => home.click());
    expect(window.location.pathname).toBe(`${base}/`);
    expect(screen.getByText('Übersicht')).toBeInTheDocument();
  });

  it('fragt bei ungespeicherten Eingaben nur beim Verlassen der Einstellungen', async () => {
    open(`${base}/settings`);
    act(() => screen.getByText('Bereich').click());
    await waitFor(() => expect(window.location.pathname).toBe(`${base}/settings/ki`));
    expect(ask).not.toHaveBeenCalled();
    act(() => screen.getByText('Weg').click());
    expect(ask).toHaveBeenCalledTimes(1);
    expect(window.location.pathname).toBe(`${base}/settings/ki`);
  });
});
