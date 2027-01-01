import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import { createRef } from 'react';
import type { Task } from '../types';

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
import { BoardThreadOverlay } from '../components/BoardThreadOverlay';

const makeTask = (id: string, status: Task['status']): Task => ({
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
  thread_id: 'thread-1',
  project_id: 'proj-1',
  project_name: 'KIKokon',
  created_at: '2026-12-18T00:00:00Z',
  updated_at: '2026-12-18T00:00:00Z',
});

describe('TasksPage Board-Spaltenreihenfolge (TW-325)', () => {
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

  it('zeigt nach IN ARBEIT zuerst FREIGEGEBEN (PR) und danach REVIEW / TEST', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/tasks']}>
          <TasksPage />
        </MemoryRouter>
      </PrimeReactProvider>,
    );

    const expectedLabels = [
      'BEREIT',
      'SCHÄRFUNG',
      'IN ARBEIT',
      'FREIGEGEBEN (PR)',
      'REVIEW / TEST',
      'ERLEDIGT',
    ];

    const headers = await Promise.all(expectedLabels.map((label) => screen.findByText(label)));
    const orderedByDom = [...headers]
      .sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1))
      .map((el) => el.textContent?.trim());

    expect(orderedByDom).toEqual(expectedLabels);
  });

  it('verbindet Thread-Linien von FREIGEGEBEN (PR) nach REVIEW / TEST in Spaltenrichtung', () => {
    const rafSpy = vi
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation((cb: FrameRequestCallback) => {
        cb(0);
        return 1;
      });

    try {
      const container = document.createElement('div');
      container.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1000, height: 400, right: 1000, bottom: 400, x: 0, y: 0, toJSON: () => ({}) });

      const approvedCard = document.createElement('div');
      approvedCard.setAttribute('data-task-id', 'approved-1');
      approvedCard.getBoundingClientRect = () => ({ left: 300, top: 50, width: 100, height: 80, right: 400, bottom: 130, x: 300, y: 50, toJSON: () => ({}) });

      const reviewCard = document.createElement('div');
      reviewCard.setAttribute('data-task-id', 'review-1');
      reviewCard.getBoundingClientRect = () => ({ left: 550, top: 50, width: 100, height: 80, right: 650, bottom: 130, x: 550, y: 50, toJSON: () => ({}) });

      container.append(approvedCard, reviewCard);
      const containerRef = createRef<HTMLDivElement>() as { current: HTMLDivElement | null };
      containerRef.current = container;

      const { container: svgHost } = render(
        <BoardThreadOverlay
          containerRef={containerRef}
          tasks={[makeTask('review-1', 'REVIEW'), makeTask('approved-1', 'APPROVED')]}
          enabled
          hoveredTaskId={null}
          focusedThreadId={null}
          triggerKey="1"
        />,
      );

      const path = svgHost.querySelector('svg > path');
      expect(path).not.toBeNull();
      // Start at approvedCard.right (400), end at reviewCard.left (550)
      expect(path!.getAttribute('d')).toMatch(/^M 400 90 C .* 550 90$/);
    } finally {
      rafSpy.mockRestore();
    }
  });
});
