import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { Task } from '../types';

const DONE_TASK: Task = {
  id: 'task-done',
  task_key: 'TW-324',
  title: 'Status-Label prüfen',
  description: '',
  status: 'DONE',
  ui_phase: '',
  priority: 'MEDIUM',
  category: 'FRONTEND_UI',
  required_skill: 'none',
  device_target: '',
  tags: [],
  story_points: 1,
  project_id: 'proj-1',
  project_name: 'KIKokon',
  created_at: '2026-12-18T00:00:00Z',
  updated_at: '2026-12-18T00:00:00Z',
};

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
vi.mock('../components/BoardThreadOverlay', () => ({ BoardThreadOverlay: () => null }));
vi.mock('../components/BurndownWidget', () => ({ BurndownWidget: () => null }));
vi.mock('../components/RepoHealthBanner', () => ({ RepoHealthBanner: () => null }));

import { TasksPage } from './TasksPage';

describe('TasksPage Statusbezeichnung (TW-324)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    apiMock.getTasks.mockResolvedValue([DONE_TASK]);
    apiMock.getProjects.mockResolvedValue([]);
    apiMock.getTaskReleaseOptions.mockResolvedValue([]);
    apiMock.getBurndownStats.mockResolvedValue(null);
    apiMock.getApplications.mockResolvedValue([]);
    apiMock.getSuperpowersSkills.mockResolvedValue([]);
  });

  it('nennt den Status DONE im Filter-Dropdown, Board und in der Tabelle einheitlich „Erledigt“', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/tasks']}>
          <TasksPage />
        </MemoryRouter>
      </PrimeReactProvider>,
    );

    expect(await screen.findByText('Status-Label prüfen')).toBeInTheDocument();
    expect(screen.getByText('ERLEDIGT')).toBeInTheDocument();

    const filterTrigger = screen
      .getByText('Alle Status', { selector: '.p-dropdown-label' })
      .closest('.p-dropdown')!;
    fireEvent.click(filterTrigger);
    expect(await screen.findByRole('option', { name: 'Erledigt', hidden: true })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Abgeschlossen', hidden: true })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Tabelle' }));
    expect(await screen.findByText('Erledigt', { selector: '.p-tag-value' })).toBeInTheDocument();
  });
});
