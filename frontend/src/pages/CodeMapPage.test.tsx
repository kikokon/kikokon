import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { ProjectCodeMap } from '../types';

const SAMPLE_MAP: ProjectCodeMap = {
  project_id: 'proj-1',
  project_name: 'KIKokon',
  has_repo_path: true,
  has_git_url: true,
  repo_path: '/home/runner/repos/ai-taskmanager',
  cache: {
    has_scan: true,
    scanned_at: '2026-12-02T06:00:00Z',
    source: 'worker',
    base_branch: 'main',
    commit_sha: 'c418f6812345',
    total_tracked_files: 3,
    truncated: false,
  },
  summary: {
    wings_count: 2,
    rooms_count: 2,
    total_files: 3,
    active_tasks_count: 1,
    running_ai_count: 1,
    planned_tasks_count: 1,
    hotspot_rooms_count: 1,
    hotspot_files_count: 1,
  },
  wings: [
    {
      key: 'backend',
      label: 'Backend & Fachlogik',
      rooms_count: 1,
      files_count: 2,
      rooms: [
        {
          key: 'backend/apps/tasks',
          label: 'App: tasks',
          wing_key: 'backend',
          wing_label: 'Backend & Fachlogik',
          file_count: 2,
          total_bytes: 12400,
          heat: 'HOTSPOT',
          active_tasks: [
            {
              id: 't-1',
              task_key: 'TW-101',
              title: 'Überschneidung prüfen',
              status: 'IN_PROGRESS',
              priority: 'HIGH',
              has_running_ai: true,
              release_version: 'v1.5.0',
              thread_key: 'TH-10',
              touched_files_in_room: ['backend/apps/tasks/overlap.py'],
            },
          ],
          planned_tasks: [
            {
              id: 't-2',
              task_key: 'TW-102',
              title: 'Weiteres Overlap-Feature',
              status: 'TODO',
              priority: 'MEDIUM',
              has_running_ai: false,
              release_version: null,
              thread_key: null,
              touched_files_in_room: ['backend/apps/tasks/overlap.py'],
            },
          ],
          recent_merged_tasks: [],
          hotspot_files: [
            {
              path: 'backend/apps/tasks/overlap.py',
              task_keys: ['TW-101', 'TW-102'],
            },
          ],
          files: [
            {
              path: 'backend/apps/tasks/overlap.py',
              size: 8200,
              active_task_keys: ['TW-101'],
              planned_task_keys: ['TW-102'],
              merged_task_keys: [],
              has_running_ai: true,
              is_hotspot: true,
            },
            {
              path: 'backend/apps/tasks/models.py',
              size: 4200,
              active_task_keys: [],
              planned_task_keys: [],
              merged_task_keys: [],
              has_running_ai: false,
              is_hotspot: false,
            },
          ],
        },
      ],
    },
    {
      key: 'frontend',
      label: 'Frontend & Oberfläche',
      rooms_count: 1,
      files_count: 1,
      rooms: [
        {
          key: 'frontend/src/pages',
          label: 'Seiten (Pages)',
          wing_key: 'frontend',
          wing_label: 'Frontend & Oberfläche',
          file_count: 1,
          total_bytes: 5100,
          heat: 'QUIET',
          active_tasks: [],
          planned_tasks: [],
          recent_merged_tasks: [],
          hotspot_files: [],
          files: [
            {
              path: 'frontend/src/pages/CodeMapPage.tsx',
              size: 5100,
              active_task_keys: [],
              planned_task_keys: [],
              merged_task_keys: [],
              has_running_ai: false,
              is_hotspot: false,
            },
          ],
        },
      ],
    },
  ],
};

const apiMock = vi.hoisted(() => ({
  getProjectCodeMap: vi.fn(),
  scanProjectCodeMap: vi.fn(),
}));

const notifyMock = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({
    projects: [
      {
        id: 'proj-1',
        name: 'KIKokon',
        description: '',
        git_url: 'http://forgejo.test/tw.git',
        repo_path: '/home/runner/repos/ai-taskmanager',
        status: 'ACTIVE',
        is_self: true,
        stages: [],
      },
    ],
    activeProjectId: 'proj-1',
    setActiveProjectId: vi.fn(),
  }),
}));
vi.mock('../context/SettingsContext', () => ({
  useSettings: () => ({
    settings: { ui_polling_seconds: 30 },
  }),
}));

import { CodeMapPage } from './CodeMapPage';

describe('CodeMapPage (/code-map)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.getProjectCodeMap.mockResolvedValue(SAMPLE_MAP);
    apiMock.scanProjectCodeMap.mockResolvedValue({
      ...SAMPLE_MAP,
      scan_result: {
        success: true,
        worker_sleeping: false,
        source: 'worker',
        message: 'Grundriss vom Worker geladen.',
      },
    });
  });

  it('rendert Flügel, Räume und Hotspots und öffnet beim Klick den Raum-Detail-Drawer', async () => {
    render(
      <PrimeReactProvider>
        <MemoryRouter>
          <CodeMapPage />
        </MemoryRouter>
      </PrimeReactProvider>
    );

    expect(await screen.findByText('Backend & Fachlogik')).toBeTruthy();
    expect(screen.getByText('Frontend & Oberfläche')).toBeTruthy();
    expect(screen.getByText('App: tasks')).toBeTruthy();
    expect(screen.getByText('Seiten (Pages)')).toBeTruthy();

    // Filter „Nur Hotspots“ blendet ruhige Räume aus
    fireEvent.click(screen.getByRole('button', { name: /Nur Hotspots/ }));
    expect(screen.queryByText('Seiten (Pages)')).toBeNull();
    expect(screen.getByText('App: tasks')).toBeTruthy();

    // Klick auf den Raum öffnet Detail-Drawer mit aktiver Baustelle und Datei-Hotspot
    fireEvent.click(screen.getByText('App: tasks'));
    expect(await screen.findByText('Überschneidung prüfen')).toBeTruthy();
    expect(screen.getAllByText('backend/apps/tasks/overlap.py').length).toBeGreaterThan(0);

    // Scan-Button aktualisiert Grundriss
    fireEvent.click(screen.getByRole('button', { name: 'Grundriss aktualisieren' }));
    await waitFor(() => {
      expect(apiMock.scanProjectCodeMap).toHaveBeenCalledWith('proj-1', false);
    });
    expect(notifyMock.success).toHaveBeenCalled();
  });
});
