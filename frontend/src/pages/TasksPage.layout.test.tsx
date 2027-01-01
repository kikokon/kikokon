import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';

const apiMock = vi.hoisted(() => ({
  getTasks: vi.fn(),
  getProjects: vi.fn(),
  getTaskReleaseOptions: vi.fn(),
  getBurndownStats: vi.fn(),
  getApplications: vi.fn(),
  getSuperpowersSkills: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({ activeProjectId: null, setActiveProjectId: vi.fn() }),
}));
vi.mock('../context/ReleaseGateContext', () => ({
  useReleaseGate: () => (_ctx: unknown, fn: () => unknown) => fn(),
}));
vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }),
}));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({ currentUser: { id: 1, username: 'po', display_name: 'PO', role: 'PRODUCT_OWNER' } }),
}));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: {} }) }));
vi.mock('../components/BurndownWidget', () => ({ BurndownWidget: () => null }));
vi.mock('../components/RepoHealthBanner', () => ({ RepoHealthBanner: () => null }));

import { TasksPage } from './TasksPage';

describe('TasksPage Suchzeile-Layout (TW-560)', () => {
  const originalResizeObserver = globalThis.ResizeObserver;

  beforeAll(() => {
    globalThis.ResizeObserver = class {
      observe() {}
      disconnect() {}
      unobserve() {}
    } as unknown as typeof ResizeObserver;
  });

  afterAll(() => {
    globalThis.ResizeObserver = originalResizeObserver;
  });

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    apiMock.getTasks.mockResolvedValue([]);
    apiMock.getProjects.mockResolvedValue([]);
    apiMock.getTaskReleaseOptions.mockResolvedValue([]);
    apiMock.getBurndownStats.mockResolvedValue(null);
    apiMock.getApplications.mockResolvedValue([]);
    apiMock.getSuperpowersSkills.mockResolvedValue([]);
  });

  it('nutzt im Suchcontainer kein ungültiges min-w-18rem und bricht die Suchzeile mobil auf volle Breite um', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/tasks']}>
          <TasksPage />
        </MemoryRouter>
      </PrimeReactProvider>,
    );

    const searchInput = await screen.findByPlaceholderText(/Suche oder TQL/i);
    const iconField = searchInput.closest('.p-icon-field');
    expect(iconField).not.toBeNull();
    const searchContainer = iconField!.parentElement as HTMLElement | null;
    expect(searchContainer).not.toBeNull();
    expect(searchContainer).not.toHaveClass('min-w-18rem');
    expect(searchContainer).not.toHaveClass('min-w-12rem');
    expect(searchContainer).toHaveClass('w-full', 'sm:w-auto', 'sm:flex-1');
    expect(searchContainer!.style.minWidth).toBe('min(100%, 18rem)');

    const filterRow = searchContainer!.parentElement;
    expect(filterRow).toHaveClass('flex', 'flex-wrap');
    expect(searchInput).toHaveClass('w-full');
  });

  it('TW-561: jeder Icon-Knopf der Seite hat einen zugänglichen Namen (u. a. Neu laden, TQL-Hilfe)', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/tasks']}>
          <TasksPage />
        </MemoryRouter>
      </PrimeReactProvider>,
    );

    await screen.findByPlaceholderText(/Suche oder TQL/i);
    expect(screen.getByRole('button', { name: 'Neu laden' })).toHaveClass('p-button-icon-only');
    expect(screen.getByRole('button', { name: 'TQL Abfragesprache Hilfe' })).toHaveClass('p-button-icon-only');
    for (const btn of document.querySelectorAll('button.p-button-icon-only')) {
      expect(btn).toHaveAccessibleName();
    }
  });
});
