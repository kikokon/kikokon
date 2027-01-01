import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { Task, TaskReleaseOption } from '../types';

const apiMock = vi.hoisted(() => ({
  getTasks: vi.fn(),
  getProjects: vi.fn(),
  getBurndownStats: vi.fn(),
  getApplications: vi.fn(),
  getSuperpowersSkills: vi.fn(),
  getTaskReleaseOptions: vi.fn(),
}));
const projectCtx = vi.hoisted(() => ({ activeProjectId: null as string | null }));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({ activeProjectId: projectCtx.activeProjectId, setActiveProjectId: vi.fn() }),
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

const RELEASE_ID = 'rel-app';
const options: TaskReleaseOption[] = [
  { id: 'rel-proj', version: '1.0.0', title: 'Frühling', status: 'PLANNED', scope: 'PROJECT', scope_name: 'Shop', label: 'Projekt Shop · 1.0.0 – Frühling' },
  { id: RELEASE_ID, version: '1.0.0', title: 'Frühling', status: 'PLANNED', scope: 'APPLICATION', scope_name: 'Kasse', label: 'Anwendung Kasse · 1.0.0 – Frühling' },
];

const makeTask = (id: string, status: Task['status'], extra: Partial<Task> = {}): Task => ({
  id,
  task_key: `TW-${id}`,
  title: `Task ${id}`,
  description: '',
  status,
  ui_phase: '',
  priority: 'MEDIUM',
  category: 'FRONTEND_UI',
  required_skill: 'none',
  device_target: '',
  tags: [],
  story_points: 1,
  project_id: null,
  application_id: 'app-1',
  release_id: RELEASE_ID,
  release_version: '1.0.0',
  created_at: '2026-12-18T00:00:00Z',
  updated_at: '2026-12-18T00:00:00Z',
  ...extra,
});

const renderPage = () =>
  render(
    <PrimeReactProvider>
      <MemoryRouter initialEntries={['/tasks']}>
        <TasksPage />
      </MemoryRouter>
    </PrimeReactProvider>,
  );

const domOrder = (elements: HTMLElement[]) =>
  [...elements]
    .sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1))
    .map((el) => el.textContent?.trim());

describe('TasksPage Release-Filter (TW-341)', () => {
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
    projectCtx.activeProjectId = null;
    // Server liefert in Release-Reihenfolge (über Threads und Status hinweg)
    apiMock.getTasks.mockResolvedValue([
      makeTask('b', 'TODO', { release_position: 1, thread_id: 'th-2', thread_title: 'Zwei' }),
      makeTask('c', 'IN_PROGRESS', { release_position: 2, thread_id: 'th-1', thread_title: 'Eins' }),
      makeTask('a', 'TODO', { release_position: 3, thread_id: 'th-1', thread_title: 'Eins' }),
    ]);
    apiMock.getProjects.mockResolvedValue([]);
    apiMock.getBurndownStats.mockResolvedValue(null);
    apiMock.getApplications.mockResolvedValue([]);
    apiMock.getSuperpowersSkills.mockResolvedValue([]);
    apiMock.getTaskReleaseOptions.mockResolvedValue(options);
  });

  it('lädt die Release-Optionen und lädt Tasks nur ohne Release-Filter ohne release_id', async () => {
    renderPage();
    await waitFor(() => expect(apiMock.getTaskReleaseOptions).toHaveBeenCalled());
    await waitFor(() => expect(apiMock.getTasks).toHaveBeenCalled());
    expect(apiMock.getTasks.mock.calls.at(-1)?.[0]?.release_id).toBeUndefined();
  });

  it('filtert per Release, zeigt projektlose Anwendungstasks trotz Projektauswahl und ordnet Karten nach Release-Position', async () => {
    projectCtx.activeProjectId = 'proj-1';
    localStorage.setItem('tw_tasks_filters', JSON.stringify({ selectedReleaseId: RELEASE_ID }));
    renderPage();

    await waitFor(() =>
      expect(apiMock.getTasks).toHaveBeenLastCalledWith(expect.objectContaining({ release_id: RELEASE_ID, project_id: undefined })),
    );
    const badges = await screen.findAllByTitle(/Position im Release/);
    // Spalten bleiben in Statusreihenfolge: BEREIT (b, a) vor IN ARBEIT (c); innerhalb der Spalte Release-Reihenfolge
    expect(domOrder(badges)).toEqual(['R#1', 'R#3', 'R#2']);
  });

  it('zeigt in der Tabelle die globale Release-Reihenfolge über alle Threads und Status', async () => {
    localStorage.setItem('tw_tasks_filters', JSON.stringify({ selectedReleaseId: RELEASE_ID }));
    localStorage.setItem('tw_tasks_group_by_thread', '1');
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /Tabelle/ }));
    await waitFor(() => expect(screen.getAllByTitle(/Position im Release/).length).toBe(3));
    expect(domOrder(screen.getAllByTitle(/Position im Release/))).toEqual(['R#1', 'R#2', 'R#3']);
  });

  describe('Checkbox „Abgeschlossen“', () => {
    const thread = (n: number, extra: object = {}) => ({
      id: `t${n}`, thread_key: `TH-${n}`, title: `Faden ${n}`, status: 'ACTIVE', task_count: 2, closed_task_count: 0, ...extra,
    });

    beforeEach(() => {
      apiMock.getTaskReleaseOptions.mockResolvedValue([
        ...options,
        { ...options[0], id: 'rel-test', status: 'DEPLOYED_TEST', label: 'Projekt Shop · 0.9.0' },
        { ...options[0], id: 'rel-prod', status: 'DEPLOYED_PROD', label: 'Projekt Shop · 0.8.0' },
      ]);
      apiMock.getProjects.mockResolvedValue([
        {
          id: 'proj-1', name: 'Shop', stages: [],
          threads: [
            thread(69),
            thread(7),
            thread(70, { task_count: 0 }),
            thread(8, { closed_task_count: 2 }),
            thread(9, { status: 'ARCHIVED' }),
            thread(10, { status: 'COMPLETED' }),
          ],
        },
      ]);
    });

    const panelItems = () => Array.from(document.querySelectorAll('.p-dropdown-item')).map((el) => el.textContent?.trim());
    const openOptions = async (selectedLabel: string) => {
      const label = (await screen.findAllByText(selectedLabel)).find((el) => el.closest('.p-dropdown'))!;
      fireEvent.click(label.closest('.p-dropdown')!);
      await waitFor(() => expect(panelItems().length).toBeGreaterThan(0));
      return panelItems();
    };

    it('bietet abgeschlossene Threads nur mit Haken an und sortiert nach Nummer', async () => {
      renderPage();
      await waitFor(() => expect(apiMock.getProjects).toHaveBeenCalled());
      expect(await openOptions('Alle Threads')).toEqual([
        'Alle Threads', 'Ohne Thread', 'TH-7 · Faden 7', 'TH-69 · Faden 69', 'TH-70 · Faden 70',
      ]);
      fireEvent.click(screen.getByLabelText('Abgeschlossen'));
      await waitFor(() =>
        expect(panelItems()).toEqual([
          'Alle Threads', 'Ohne Thread', 'TH-7 · Faden 7', 'TH-8 · Faden 8', 'TH-9 · Faden 9', 'TH-10 · Faden 10',
          'TH-69 · Faden 69', 'TH-70 · Faden 70',
        ]),
      );
    });

    it('bietet Releases in Produktion nur mit Haken an', async () => {
      renderPage();
      await waitFor(() => expect(apiMock.getTaskReleaseOptions).toHaveBeenCalled());
      expect(await openOptions('Alle Releases')).toEqual([
        'Alle Releases', options[0].label, options[1].label, 'Projekt Shop · 0.9.0',
      ]);
    });

    it('zeigt ein gespeichertes abgeschlossenes Release an und setzt es beim Entfernen des Hakens zurück', async () => {
      localStorage.setItem('tw_tasks_filters', JSON.stringify({ selectedReleaseId: 'rel-prod' }));
      renderPage();
      expect((await screen.findAllByText('Projekt Shop · 0.8.0')).length).toBeGreaterThan(0);
      fireEvent.click(screen.getByLabelText('Abgeschlossen'));
      expect(apiMock.getTasks).toHaveBeenLastCalledWith(expect.objectContaining({ release_id: 'rel-prod' }));
      fireEvent.click(screen.getByLabelText('Abgeschlossen'));
      await waitFor(() => expect(apiMock.getTasks.mock.calls.at(-1)?.[0]?.release_id).toBeUndefined());
      expect(screen.queryByText('Projekt Shop · 0.8.0')).toBeNull();
    });
  });
});
