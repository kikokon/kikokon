import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { Navbar } from './Navbar';
import { ThemeProvider } from '../context/ThemeContext';
import { api } from '../api/client';
import type { WorkerStatus } from '../types';

vi.mock('./NotificationBell', () => ({ NotificationBell: () => null }));
vi.mock('./UserSwitcher', () => ({ UserSwitcher: () => null }));

const status = (values: Partial<WorkerStatus>) => ({ is_awake: false, cpu_temp_c: 0, ...values }) as WorkerStatus;

const renderNavbar = (values: Partial<WorkerStatus>) => {
  vi.spyOn(api, 'getWorkerStatus').mockResolvedValue(status(values));
  render(<MemoryRouter><ThemeProvider><Navbar /></ThemeProvider></MemoryRouter>);
};

describe('Navbar: Worker-Anzeige (TW-762)', () => {
  beforeEach(() => {
    vi.spyOn(api, 'getHealth').mockRejectedValue(new Error('nicht nötig'));
    vi.spyOn(api, 'getPipelineStatus').mockRejectedValue(new Error('nicht nötig'));
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('zeigt bei dauerhaft laufendem Worker „nicht erreichbar“ und keine Schlaf- oder Weckknöpfe', async () => {
    renderNavbar({ always_on: true });
    expect(await screen.findByText('nicht erreichbar')).toHaveClass('p-badge-danger');
    expect(screen.queryByText('S3')).toBeNull();
    expect(screen.queryByRole('button', { name: /Sleep|Wake/ })).toBeNull();
  });

  it('zeigt bei erreichbarem dauerhaft laufendem Worker keinen Schlafknopf', async () => {
    renderNavbar({ always_on: true, is_awake: true });
    expect(await screen.findByText('Erreichbar')).toHaveClass('p-badge-success');
    expect(screen.queryByRole('button', { name: /Sleep|Wake/ })).toBeNull();
  });

  it('zeigt vor der ersten Abfrage „noch nicht geprüft“ statt „nicht erreichbar“', async () => {
    renderNavbar({ always_on: true, not_checked: true });
    expect(await screen.findByText('noch nicht geprüft')).toHaveClass('p-badge-secondary');
    expect(screen.queryByText('nicht erreichbar')).toBeNull();
    expect(screen.queryByRole('button', { name: /Sleep|Wake/ })).toBeNull();
  });

  it('zeigt einen absichtlich ausgeschalteten Worker nicht als Ausfall (TW-766)', async () => {
    renderNavbar({ always_on: true, operating_state: 'OFF' });
    expect(await screen.findByText('ausgeschaltet')).toHaveClass('p-badge-secondary');
    expect(screen.queryByText('nicht erreichbar')).toBeNull();
    expect(screen.queryByRole('button', { name: /Sleep|Wake/ })).toBeNull();
  });

  it('zeigt schlafende Worker wie bisher', async () => {
    renderNavbar({});
    expect(await screen.findByText('S3')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Wake' })).toBeInTheDocument();
  });
});
