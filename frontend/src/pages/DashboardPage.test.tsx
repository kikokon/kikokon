import { render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import { DEFAULT_SYSTEM_SETTINGS, SettingsProvider } from '../context/SettingsContext';
import { DashboardPage } from './DashboardPage';
import type { DashboardOverview } from '../types';

const projectState = vi.hoisted(() => ({ activeProjectId: null as string | null }));

vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({ activeProjectId: projectState.activeProjectId }),
}));

const emptyCard = { items: [], total: 0, error: '' };

function overview(partial: Partial<DashboardOverview> = {}): DashboardOverview {
  return {
    automation: emptyCard,
    ai_runs: emptyCard,
    queue: emptyCard,
    releases: emptyCard,
    card_limit: 10,
    generated_at: '2026-12-24T10:00:00Z',
    ...partial,
  };
}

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
  vi.spyOn(api, 'getDashboardOverview').mockResolvedValue(overview());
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
    expect(api.getPromptLogs).not.toHaveBeenCalled();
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

function renderDashboard() {
  return render(
    <MemoryRouter>
      <SettingsProvider>
        <DashboardPage />
      </SettingsProvider>
    </MemoryRouter>,
  );
}

describe('DashboardPage Statuskarten (TW-411)', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    projectState.activeProjectId = null;
  });

  it('rendert alle vier Karten mit Einträgen, hebt angehaltene Läufe hervor und zeigt den Release-Fortschritt', async () => {
    mockDashboardApis();
    vi.spyOn(api, 'getDashboardOverview').mockResolvedValue(
      overview({
        automation: {
          total: 2,
          error: '',
          items: [
            {
              id: 'a1', kind: 'TASK', kind_label: 'Task', target_label: 'TW-1 Login', route: '/tasks?task=t1',
              step_label: 'Umsetzung', state: 'ACTIVE', display_state: 'RUNNING', display_label: 'Läuft',
              halted: false, halt_reason: '', project_name: 'Eins', created_at: '2026-12-24T09:00:00Z',
            },
            {
              id: 'a2', kind: 'RELEASE', kind_label: 'Projekt/Release', target_label: 'Release 1.0', route: '/projects?project=p1',
              step_label: '', state: 'HALTED', display_state: 'HALTED', display_label: 'Hält an',
              halted: true, halt_reason: 'Wartet auf Merge', project_name: 'Eins', created_at: '2026-12-24T08:00:00Z',
            },
          ],
        },
        ai_runs: {
          total: 1,
          error: '',
          items: [
            {
              id: 'e1', title: 'Worker-CLI', model_name: 'claude', status: 'PENDING', phase: 'WARTET_AUF_ANTWORT',
              running: true, task_id: 't1', task_label: 'TW-1 Login', route: '/tasks?task=t1', duration_ms: 120000,
              created_at: '2026-12-24T09:00:00Z', started_at: '2026-12-24T09:00:00Z', finished_at: null,
            },
          ],
        },
        queue: {
          total: 1,
          error: '',
          items: [
            {
              id: 'q1', source: 'CONCEPT', source_label: 'Konzept-Automatik K-1', queue_state: 'next', task_id: 't2',
              task_label: 'TW-2 Logout', route: '/tasks?task=t2', queued_at: '2026-12-24T09:00:00Z', wait_minutes: 30,
            },
          ],
        },
        releases: {
          total: 2,
          error: '',
          items: [
            {
              id: 'r1', version: '1.0', title: 'Erstes', status: 'PLANNED', status_label: 'Geplant',
              target_date: '2027-01-15', target_date_kind: 'SOFT', done_tasks: 2, total_tasks: 3,
              progress_percent: 67, route: '/projects?project=p1',
            },
            {
              id: 'r2', version: '2.0', title: 'Leer', status: 'PLANNED', status_label: 'Geplant',
              target_date: null, target_date_kind: 'FIXED', done_tasks: 0, total_tasks: 0,
              progress_percent: null, route: '/projects?project=p1',
            },
          ],
        },
      }),
    );
    renderDashboard();

    const automation = await screen.findByTestId('card-automation');
    expect(await within(automation).findByText('Task: TW-1 Login')).toBeVisible();
    expect(within(automation).getByTestId('automation-halted')).toHaveTextContent('Hält an');
    expect(within(automation).getByTestId('automation-halted').className).toContain('bg-orange-50');
    const aiRuns = screen.getByTestId('card-ai-runs');
    expect(within(aiRuns).getByText('Wartet auf Antwort')).toBeVisible();
    expect(within(aiRuns).getByText('Dauer 2 Min.')).toBeVisible();
    const queue = screen.getByTestId('card-queue');
    expect(within(queue).getByText('TW-2 Logout').closest('a')).toHaveAttribute('href', '/tasks?task=t2');
    expect(within(queue).getByText('Konzept-Automatik K-1')).toBeVisible();
    expect(within(queue).getByText('wartet 30 Min.')).toBeVisible();
    const releases = screen.getByTestId('card-releases');
    expect(within(releases).getByText('67 % (2 von 3 Tasks)')).toBeVisible();
    expect(within(releases).getByText('Ziel: 15.01.2027 (unverbindlich)')).toBeVisible();
    expect(within(releases).getByText('keine Tasks')).toBeVisible();
    expect(within(releases).getByText('alle anzeigen').closest('a')).toHaveAttribute('href', '/projects');
    // TW-563: „alle anzeigen“ ist mobil ein 44-px-Touch-Ziel
    expect(within(releases).getByText('alle anzeigen').closest('a')).toHaveClass('tw-touch-target', 'inline-flex');
  });

  it('zeigt Hinweise bei leeren Karten', async () => {
    mockDashboardApis();
    renderDashboard();

    expect(await screen.findByText('Keine laufenden Automatikläufe')).toBeVisible();
    expect(screen.getByText('Keine KI-Läufe in den letzten 24 Stunden')).toBeVisible();
    expect(screen.getByText('Nichts in der Warteschlange')).toBeVisible();
    expect(screen.getByText('Keine offenen Releases')).toBeVisible();
  });

  it('zeigt einen Fehler nur in der betroffenen Karte, die übrigen Karten und das Dashboard laufen weiter', async () => {
    mockDashboardApis();
    vi.spyOn(api, 'getDashboardOverview').mockResolvedValue(
      overview({ queue: { items: [], total: 0, error: 'Diese Karte konnte nicht geladen werden.' } }),
    );
    renderDashboard();

    const queue = await screen.findByTestId('card-queue');
    expect(await within(queue).findByText('Diese Karte konnte nicht geladen werden.')).toBeVisible();
    expect(screen.getByText('Keine laufenden Automatikläufe')).toBeVisible();
  });

  it('lässt das übrige Dashboard stehen, wenn der Endpunkt der Statuskarten ausfällt', async () => {
    mockDashboardApis();
    vi.spyOn(api, 'getDashboardOverview').mockRejectedValue(new Error('500'));
    renderDashboard();

    expect(await screen.findByText('Nicht konfiguriert')).toBeVisible();
    await waitFor(() => expect(screen.getAllByText('Diese Karte konnte nicht geladen werden.')).toHaveLength(4));
  });

  it('lädt die Karten beim Projektwechsel ohne Seiten-Reload für das gewählte Projekt neu', async () => {
    mockDashboardApis();
    const spy = vi.spyOn(api, 'getDashboardOverview').mockResolvedValue(overview());
    const view = renderDashboard();
    await waitFor(() => expect(spy).toHaveBeenCalledWith(null));

    projectState.activeProjectId = 'p-2';
    view.rerender(
      <MemoryRouter>
        <SettingsProvider>
          <DashboardPage />
        </SettingsProvider>
      </MemoryRouter>,
    );

    await waitFor(() => expect(spy).toHaveBeenLastCalledWith('p-2'));
    expect(
      within(screen.getByTestId('card-automation')).getByText('alle anzeigen').closest('a'),
    ).toHaveAttribute('href', '/ai?tab=automation&project_id=p-2');
    expect(
      within(screen.getByTestId('card-releases')).getByText('alle anzeigen').closest('a'),
    ).toHaveAttribute('href', '/projects?project=p-2');
  });
});

describe('DashboardPage Hero-Links ohne verschachtelte Buttons (TW-560)', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    projectState.activeProjectId = null;
  });

  it('rendert „Neuer Task“ und „AI Studio“ als gestylte Links ohne verschachtelte interaktive Elemente', async () => {
    mockDashboardApis();
    const { container } = renderDashboard();

    const newTaskLink = await screen.findByRole('link', { name: /Neuer Task/i });
    expect(newTaskLink).toHaveAttribute('href', '/tasks');
    expect(newTaskLink).toHaveClass('p-button', 'p-component', 'p-button-sm');
    expect(newTaskLink.querySelector('button')).toBeNull();

    const aiStudioLink = screen.getByRole('link', { name: /AI Studio/i });
    expect(aiStudioLink).toHaveAttribute('href', '/ai');
    expect(aiStudioLink).toHaveClass('p-button', 'p-component', 'p-button-outlined', 'p-button-sm');
    expect(aiStudioLink.querySelector('button')).toBeNull();

    expect(container.querySelectorAll('a button, button a, a a, button button')).toHaveLength(0);
  });
});
