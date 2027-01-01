import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { Task } from '../types';

const SAMPLE_TASKS: Task[] = [
  {
    id: 'task-dummy',
    task_key: 'TW-306',
    title: 'Klick-Dummy Suchmaske',
    description: '',
    status: 'REVIEW',
    ui_phase: 'DUMMY',
    dummy_state: { round: 2 },
    priority: 'HIGH',
    category: 'FRONTEND_UI',
    required_skill: 'dummy-web',
    device_target: '',
    tags: [],
    story_points: 3,
    project_id: 'proj-1',
    project_name: 'Portal',
    created_at: '2026-12-17T10:00:00Z',
    updated_at: '2026-12-17T10:00:00Z',
  },
  {
    id: 'task-impl',
    task_key: 'TW-307',
    title: 'Echte Such-API anbinden',
    description: '',
    status: 'TODO',
    ui_phase: 'UMSETZUNG',
    dummy_state: { archived_pr: { number: 123 } },
    priority: 'HIGH',
    category: 'FRONTEND_UI',
    required_skill: 'jakarta-angular',
    device_target: '',
    tags: [],
    story_points: 5,
    project_id: 'proj-1',
    project_name: 'Portal',
    created_at: '2026-12-17T10:00:00Z',
    updated_at: '2026-12-17T10:00:00Z',
  },
];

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

describe('TasksPage Phasenanzeige (TW-306)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    apiMock.getTasks.mockResolvedValue(SAMPLE_TASKS);
    apiMock.getProjects.mockResolvedValue([]);
    apiMock.getTaskReleaseOptions.mockResolvedValue([]);
    apiMock.getBurndownStats.mockResolvedValue(null);
    apiMock.getApplications.mockResolvedValue([]);
    apiMock.getSuperpowersSkills.mockResolvedValue([]);
  });

  it('zeigt auf Board-Karten explizite Phasen-Badges (Klick-Dummy / Umsetzung) samt Phasen-Status und filtert nach Phase', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/tasks']}>
          <TasksPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    const dummyTitle = await screen.findByText('Klick-Dummy Suchmaske');
    // TW-563: Kartentitel ist mobil ein 44-px-Touch-Ziel
    expect(dummyTitle.closest('button')).toHaveClass('tw-touch-target');
    const dummyCard = dummyTitle.closest('[data-task-id="task-dummy"]') as HTMLElement;
    expect(within(dummyCard).getByText('Klick-Dummy')).toBeInTheDocument();
    expect(within(dummyCard).getByText('Oberfläche prüfen')).toBeInTheDocument();

    const implTitle = screen.getByText('Echte Such-API anbinden');
    const implCard = implTitle.closest('[data-task-id="task-impl"]') as HTMLElement;
    expect(within(implCard).getByText('Umsetzung')).toBeInTheDocument();
    expect(within(implCard).getByText('Dummy freigegeben')).toBeInTheDocument();

    // Phasen-Filter in der Toolbar
    const phaseFilter = screen.getByLabelText('Phase filtern').closest('.p-dropdown')!;
    fireEvent.click(phaseFilter);
    fireEvent.click(await screen.findByRole('option', { name: 'Klick-Dummy', hidden: true }));

    expect(screen.getByText('Klick-Dummy Suchmaske')).toBeInTheDocument();
    expect(screen.queryByText('Echte Such-API anbinden')).not.toBeInTheDocument();
  });
});
