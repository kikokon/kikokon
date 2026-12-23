import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { DEFAULT_SYSTEM_SETTINGS, SettingsProvider } from '../context/SettingsContext';
import { DashboardPage } from './DashboardPage';

vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({ activeProjectId: null }),
}));

function mockDashboardApis(options?: {
  imageTag?: string;
  forgejoBaseUrl?: string;
}) {
  vi.spyOn(api, 'getTasks').mockResolvedValue([]);
  vi.spyOn(api, 'getProjects').mockResolvedValue([]);
  vi.spyOn(api, 'getPromptLogs').mockResolvedValue([]);
  vi.spyOn(api, 'getPulseSummary').mockResolvedValue({
    total_entries: 0,
    average_friction: 0,
    role_distribution: {},
    category_distribution: {},
    recent_entries: [],
  });
  vi.spyOn(api, 'getBuildRuns').mockResolvedValue([]);
  vi.spyOn(api, 'getSettings').mockResolvedValue({
    ...DEFAULT_SYSTEM_SETTINGS,
    forgejo_base_url: options?.forgejoBaseUrl ?? '',
  });
  vi.spyOn(api, 'getPipelineStatus').mockResolvedValue({
    latest_build: options?.imageTag
      ? {
          id: 'b-1',
          commit_sha: '1234567890abcdef',
          commit_message: 'build',
          branch: 'main',
          workflow_name: 'CI',
          status: 'SUCCESS',
          deployed_to_pi: true,
          image_tag: options.imageTag,
          duration_seconds: 10,
          task_count: 0,
          created_at: '2026-12-20T10:00:00Z',
          updated_at: '2026-12-20T10:00:10Z',
        }
      : null,
    total_builds: options?.imageTag ? 1 : 0,
    success_rate_percent: 100,
    current_commit_sha: '1234567',
    is_deployed: true,
  });
}

describe('DashboardPage Container-Registry-Anzeige (TW-423)', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('zeigt neutralen Hinweis ohne private Adresse, wenn weder Build noch Forgejo-URL konfiguriert sind', async () => {
    mockDashboardApis();
    render(
      <MemoryRouter>
        <SettingsProvider>
          <DashboardPage />
        </SettingsProvider>
      </MemoryRouter>,
    );

    expect(await screen.findByText('Nicht konfiguriert')).toBeVisible();
    expect(document.body.textContent).not.toContain('192.168.');
    expect(document.body.textContent).not.toContain('team');
  });

  it('zeigt die konfigurierte Forgejo-URL aus den Einstellungen, wenn noch kein Build vorliegt', async () => {
    mockDashboardApis({ forgejoBaseUrl: 'https://git.example.org' });
    render(
      <MemoryRouter>
        <SettingsProvider>
          <DashboardPage />
        </SettingsProvider>
      </MemoryRouter>,
    );

    expect(await screen.findByText('https://git.example.org')).toBeVisible();
  });

  it('bevorzugt das Image-Tag des letzten Builds gegenüber der allgemeinen Forgejo-URL', async () => {
    mockDashboardApis({
      forgejoBaseUrl: 'https://git.example.org',
      imageTag: 'registry.example.org/org/kikokon-backend:staging',
    });
    render(
      <MemoryRouter>
        <SettingsProvider>
          <DashboardPage />
        </SettingsProvider>
      </MemoryRouter>,
    );

    expect(
      await screen.findByText('registry.example.org/org/kikokon-backend:staging'),
    ).toBeVisible();
  });
});
