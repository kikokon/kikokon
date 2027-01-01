import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { AutomationOverview, AutomationOverviewItem, Project } from '../types';

const apiMock = vi.hoisted(() => ({
  getTaskReleaseOptions: vi.fn().mockResolvedValue([]),
  getApplications: vi.fn().mockResolvedValue([]),
  getAutomationOverview: vi.fn(),
  actFromAutomationOverview: vi.fn(),
  cancelQueuedExecution: vi.fn(),
  restartOnWorker: vi.fn(),
  cleanupRetiredWorktree: vi.fn(),
  forgetRetiredWorktree: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
const navigateMock = vi.hoisted(() => vi.fn());

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('react-router-dom', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router-dom')>()),
  useNavigate: () => navigateMock,
}));

import { AutomationOverviewPanel, countSummary } from './AutomationOverviewPanel';

function item(overrides: Partial<AutomationOverviewItem>): AutomationOverviewItem {
  return {
    kind: 'TASK', kind_label: 'Task', id: 'a1', project_id: 'p1', project_name: 'Eins', target_id: 't1',
    target_label: 'TW-1 Endpunkt', current_task_id: 't1', current_task_label: 'TW-1 Endpunkt',
    route: '/tasks?task=t1', state: 'ACTIVE', display_state: 'RUNNING', display_label: 'Läuft',
    step_label: 'Umsetzung', halt_code: '', halt_reason: '', halt_ref: '', pause_requested: false, triggered_by: 'dana',
    created_at: '2026-12-24T08:00:00Z', heartbeat_at: '2026-12-24T08:05:00Z', finished_at: null, stale: false,
    profile_id: 'claude', profile_name: 'Claude', execution_run_id: 'e1', execution_run_phase: 'LAEUFT',
    parent_kind: '', parent_id: '', parent_label: '', actions: [{ id: 'cancel', label: 'Abbrechen' }],
    ...overrides,
  };
}

function overview(overrides: Partial<AutomationOverview> = {}): AutomationOverview {
  return {
    total: 3, limit: 25, offset: 0,
    counts: { RUNNING: 2, WAITING: 0, HALTED: 1, PAUSED: 0 },
    items: [
      item({}),
      item({
        kind: 'CONCEPT', kind_label: 'Konzept', id: 'c1', project_name: 'Zwei', target_label: 'KT-1 Konzept',
        route: '/projects?project=p2&thread=k1', state: 'HALTED', display_state: 'HALTED', display_label: 'Hält an',
        triggered_by: 'alex', actions: [{ id: 'resume', label: 'Fortsetzen' }, { id: 'cancel', label: 'Abbrechen' }],
      }),
      item({
        kind: 'RELEASE', kind_label: 'Projekt/Release', id: 'r1', target_label: 'Release 1.0', route: '/projects?project=p1',
        stale: true, triggered_by: 'alex', actions: [{ id: 'pause', label: 'Pausieren' }, { id: 'cancel', label: 'Abbrechen' }],
      }),
    ],
    load: {
      by_profile: [{ key: 'claude', label: 'Claude', total: 3, RUNNING: 2, WAITING: 0, HALTED: 1, PAUSED: 0 }],
      by_user: [
        { key: 'alex', label: 'alex', total: 2, RUNNING: 1, WAITING: 0, HALTED: 1, PAUSED: 0 },
        { key: 'dana', label: 'dana', total: 1, RUNNING: 1, WAITING: 0, HALTED: 0, PAUSED: 0 },
      ],
    },
    stale_after_seconds: 180,
    queue: {
      holder: {
        id: 'e1', title: 'Worker-CLI', model_name: 'claude', phase: 'LAEUFT', task_id: 't1', task_label: 'TW-1 Endpunkt',
        project_id: 'p1', project_name: 'Eins', triggered_by: 'dana', created_at: '2026-12-24T08:00:00Z',
        started_at: '2026-12-24T08:01:00Z', automation_run_id: 'a1', profile_name: 'Claude', position: null,
        wait_minutes: null, near_limit: false,
      },
      waiting: [{
        id: 'e2', title: 'Wartender Lauf', model_name: 'claude', phase: 'WARTET', task_id: 't2', task_label: 'TW-2 Maske',
        project_id: 'p1', project_name: 'Eins', triggered_by: 'dana', created_at: '2026-12-24T05:00:00Z',
        started_at: null, automation_run_id: null, profile_name: '', position: 1, wait_minutes: 150, near_limit: true,
      }],
      max_wait_minutes: 180,
      warn_after_minutes: 144,
      can_reorder: false,
    },
    can_act: true,
    ...overrides,
  };
}

function renderPanel() {
  return render(
    <PrimeReactProvider>
      <MemoryRouter>
        <AutomationOverviewPanel projects={[]} />
      </MemoryRouter>
    </PrimeReactProvider>,
  );
}

describe('AutomationOverviewPanel (TW-496)', () => {
  beforeEach(() => {
    localStorage.removeItem('tw_automation_filters');
    vi.clearAllMocks();
    apiMock.getAutomationOverview.mockResolvedValue(overview());
  });

  it('zeigt laufende und gebundene Läufe je Worker und die gemeinsame Warteschlange', async () => {
    const data = overview({ can_act: false });
    const running = data.queue.holder!;
    const waiting = { ...data.queue.waiting[0], worker_name: 'A', wait_reason: 'Der gebundene Worker ist belegt.' };
    data.items[0].worker_name = 'A';
    data.queue.waiting = [waiting];
    data.workers = [
      { name: 'A', reachable: true, occupied: 1, max_parallel: 1, status_checked_at: running.created_at,
        running: [running], waiting: [waiting], hidden: 0, events: [], messages: [] },
      { name: 'B', reachable: false, occupied: 0, max_parallel: 2, status_checked_at: null,
        running: [], waiting: [], hidden: 0, events: [], messages: ['Repo Beispiel fehlt auf Worker B'] },
    ];
    apiMock.getAutomationOverview.mockResolvedValue(data);
    const panel = renderPanel();
    panel.container.style.width = '375px';
    expect(await screen.findByText('belegt 1/1')).toBeVisible();
    expect(screen.getByTestId('queue-holder')).toHaveClass('automation-workers');
    expect(screen.getByRole('region', { name: 'Worker B' })).toBeVisible();
    expect(screen.getByText('läuft auf Worker A')).toBeVisible();
    expect(screen.getByText('nicht erreichbar')).toBeVisible();
    expect(screen.getByText('Repo Beispiel fehlt auf Worker B')).toBeVisible();
    expect(screen.getByRole('region', { name: 'Worker A' })).toHaveTextContent('TW-2 Maske');
    expect(screen.getByTestId('queue-waiting')).toHaveTextContent(waiting.wait_reason);
    expect(screen.queryByText('Es läuft immer nur eine KI-Umsetzung')).toBeNull();
    expect(screen.queryByText('Aus Warteschlange nehmen')).toBeNull();
    data.queue.waiting = [];
    data.workers[0].waiting = [];
    fireEvent.click(screen.getByRole('button', { name: 'Aktualisieren' }));
    expect(await screen.findByText('Niemand wartet.')).toBeVisible();
  });

  it('zeigt das gemeldete Kontingent auf der Worker-Karte, sonst nichts', async () => {
    const card = { reachable: true, occupied: 0, max_parallel: 1, status_checked_at: null, running: [], waiting: [], hidden: 0, events: [], messages: [] };
    const data = overview();
    data.workers = [
      { ...card, name: 'A', quota: [{
        cli: 'codex', label: 'Codex CLI', window_minutes: 300, status: 'exhausted', used_percent: 100,
        resets_at: new Date(Date.now() + 3_600_000).toISOString(), reported_at: new Date(Date.now() - 180_000).toISOString(),
      }] },
      { ...card, name: 'B' },
    ];
    apiMock.getAutomationOverview.mockResolvedValue(data);
    renderPanel();
    expect(await screen.findByRole('region', { name: 'Worker A' })).toHaveTextContent(/5 Stunden: 100 % verbraucht, erschöpft bis .* · Stand vor 3 Min\./);
    expect(within(screen.getByRole('region', { name: 'Worker B' })).queryByRole('list', { name: 'Kontingent' })).toBeNull();
  });

  it('behält den Filter nach dem Neuladen und setzt alle drei Auswahlen zurück', async () => {
    const data = overview();
    data.queue.hidden = 2;
    data.queue.waiting = [];
    apiMock.getAutomationOverview.mockResolvedValue(data);
    const panel = renderPanel();
    fireEvent.click(await screen.findByText('Alle Anwendungen', { selector: 'span' }));
    fireEvent.click(await screen.findByText('Ohne Anwendung', { selector: 'li *' }));
    await waitFor(() => expect(apiMock.getAutomationOverview).toHaveBeenLastCalledWith(
      expect.objectContaining({ application_id: '__NONE__' }),
    ));
    panel.unmount();
    renderPanel();
    expect(await screen.findByText('2 weitere Läufe ausgeblendet')).toBeVisible();
    expect(screen.getByText('Ohne Anwendung', { selector: 'span' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Filter zurücksetzen' }));
    expect(screen.getByText('Alle Anwendungen', { selector: 'span' })).toBeVisible();
    expect(screen.getByText('Alle Projekte', { selector: 'span' })).toBeVisible();
    expect(screen.getByText('Alle Releases', { selector: 'span' })).toBeVisible();
  });

  it('beschränkt die Auswahllisten auf Projekt und Anwendung', async () => {
    apiMock.getApplications.mockResolvedValueOnce([{ id: 'a', name: 'Alpha' }, { id: 'b', name: 'Beta' }]);
    apiMock.getTaskReleaseOptions.mockResolvedValueOnce([
      { id: 'r1', application_id: 'a', label: 'Alpha 1' },
      { id: 'r2', application_id: 'b', label: 'Beta 1' },
    ]);
    render(
      <PrimeReactProvider>
        <MemoryRouter>
          <AutomationOverviewPanel projects={[{
            id: 'p', name: 'Projekt', applications: [{ id: 'a', name: 'Alpha' }],
          } as Project]} />
        </MemoryRouter>
      </PrimeReactProvider>,
    );
    fireEvent.click(await screen.findByText('Alle Projekte', { selector: 'span' }));
    fireEvent.click(await screen.findByText('Projekt', { selector: 'li *' }));
    fireEvent.click(screen.getByText('Alle Anwendungen', { selector: 'span' }));
    expect(await screen.findByText('Alpha', { selector: 'li *' })).toBeInTheDocument();
    expect(screen.queryByText('Beta', { selector: 'li *' })).toBeNull();
    fireEvent.click(screen.getByText('Alpha', { selector: 'li *' }));
    fireEvent.click(screen.getByText('Alle Releases', { selector: 'span' }));
    expect(await screen.findByText('Alpha 1', { selector: 'li *' })).toBeInTheDocument();
    expect(screen.queryByText('Beta 1', { selector: 'li *' })).toBeNull();
    fireEvent.click(screen.getByText('Alpha 1', { selector: 'li *' }));
    await waitFor(() => expect(apiMock.getAutomationOverview).toHaveBeenLastCalledWith(
      expect.objectContaining({ project_id: 'p', application_id: 'a', release_id: 'r1' }),
    ));
  });

  it('nennt ein falsches Worker-Token statt eines Ausfalls (TW-857)', async () => {
    const data = overview();
    const card = {
      reachable: false, occupied: 0, max_parallel: 1, status_checked_at: null, running: [], waiting: [], hidden: 0,
      events: [], messages: [],
    };
    data.workers = [{ ...card, name: 'A', token_rejected: true }, { ...card, name: 'B' }];
    apiMock.getAutomationOverview.mockResolvedValue(data);
    renderPanel();
    expect(await screen.findByRole('region', { name: 'Worker A' })).toHaveTextContent('Token passt nicht');
    expect(screen.getByRole('region', { name: 'Worker B' })).toHaveTextContent('nicht erreichbar');
  });

  it('fasst die Zustände im Zähler zusammen', () => {
    expect(countSummary({ RUNNING: 3, WAITING: 0, HALTED: 2, PAUSED: 1 })).toBe('3 laufen · 2 angehalten · 1 pausiert');
    expect(countSummary({ RUNNING: 1, WAITING: 1, HALTED: 0, PAUSED: 0 })).toBe('1 läuft · 1 wartet');
    expect(countSummary({ RUNNING: 0, WAITING: 0, HALTED: 0, PAUSED: 0 })).toBe('Keine offenen Automatikläufe');
  });

  it('fragt vor dem Neubeginn und vor dem Verwerfen des alten Worktrees getrennt nach', async () => {
    const data = overview({ can_act: false, can_repair: true });
    data.queue.waiting[0].can_restart = true;
    data.queue.waiting[0].summary = 'Worker A ist nicht erreichbar.';
    data.queue.retired = [{ id: 2, task_label: 'TW-2 Maske', worker_name: 'A' }];
    apiMock.getAutomationOverview.mockResolvedValue(data);
    apiMock.cleanupRetiredWorktree.mockResolvedValue({ question: 'Worktree auf A verwerfen?', confirmation: 'bestätigt' });
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: 'Auf anderem Worker neu beginnen' }));
    expect(screen.getByText('Worker A ist nicht erreichbar.')).toBeInTheDocument();
    expect(apiMock.restartOnWorker).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Neu beginnen' }));
    await waitFor(() => expect(apiMock.restartOnWorker).toHaveBeenCalledWith('e2'));
    fireEvent.click(await screen.findByRole('button', { name: 'Alten Worktree verwerfen' }));
    expect(await screen.findByText('Worktree auf A verwerfen?')).toBeInTheDocument();
    expect(apiMock.cleanupRetiredWorktree).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Verwerfen' }));
    await waitFor(() => expect(apiMock.cleanupRetiredWorktree).toHaveBeenCalledWith(2, 'bestätigt'));
  });

  it('streicht den Auftrag eines ausgefallenen Workers nur als ADMIN und nach Rückfrage', async () => {
    const data = overview({ can_act: true, can_repair: true });
    data.queue.retired = [{ id: 2, task_label: 'ai/tw-2 (Task gelöscht)', worker_name: 'A' }];
    apiMock.getAutomationOverview.mockResolvedValue(data);
    apiMock.forgetRetiredWorktree.mockResolvedValue({ question: 'Der Worktree bleibt auf dem Rechner.', confirmation: 'ja' });
    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: 'Auftrag streichen' }));
    expect(await screen.findByText('Der Worktree bleibt auf dem Rechner.')).toBeInTheDocument();
    expect(apiMock.forgetRetiredWorktree).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Streichen' }));
    await waitFor(() => expect(apiMock.forgetRetiredWorktree).toHaveBeenCalledWith(2, 'ja'));
  });

  it('bietet das Streichen ohne ADMIN nicht an', async () => {
    const data = overview({ can_act: false, can_repair: true });
    data.queue.retired = [{ id: 2, task_label: 'TW-2 Maske', worker_name: 'A' }];
    apiMock.getAutomationOverview.mockResolvedValue(data);
    renderPanel();
    expect(await screen.findByRole('button', { name: 'Alten Worktree verwerfen' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Auftrag streichen' })).toBeNull();
  });

  it('zeigt Task-, Konzept- und Release-Lauf gemeinsam, Last-Sicht und Warteschlange', async () => {
    renderPanel();
    expect(await screen.findByText('TW-1 Endpunkt', { selector: 'td *' })).toBeInTheDocument();
    expect(screen.getByText('KT-1 Konzept')).toBeInTheDocument();
    expect(screen.getByText('Release 1.0')).toBeInTheDocument();
    expect(screen.getByText('2 laufen · 1 angehalten')).toBeInTheDocument();
    expect(screen.getByText('hängt')).toBeInTheDocument();
    expect(screen.getByTestId('load-by-user')).toHaveTextContent('alex');
    expect(screen.getByTestId('queue-holder')).toHaveTextContent('TW-1 Endpunkt');
    expect(screen.getByTestId('queue-waiting')).toHaveTextContent('Wartender Lauf');
    expect(screen.getByText(/nähert sich der Höchstwartezeit/)).toBeInTheDocument();
    expect(apiMock.getAutomationOverview).toHaveBeenCalledWith(expect.objectContaining({ state: 'OPEN', offset: 0 }));
  });

  it('pausiert aus der Liste und zeigt den neuen Zustand sofort', async () => {
    apiMock.actFromAutomationOverview.mockResolvedValue(item({ kind: 'RELEASE', id: 'r1', pause_requested: true }));
    renderPanel();
    const row = (await screen.findByText('Release 1.0')).closest('tr') as HTMLElement;
    const refreshed = overview();
    refreshed.items[2] = item({
      kind: 'RELEASE', id: 'r1', target_label: 'Release 1.0', display_state: 'PAUSED', display_label: 'Pausiert',
      actions: [{ id: 'resume', label: 'Fortsetzen' }],
    });
    apiMock.getAutomationOverview.mockResolvedValue(refreshed);
    fireEvent.click(within(row).getByRole('button', { name: 'Pausieren' }));
    await waitFor(() => expect(apiMock.actFromAutomationOverview).toHaveBeenCalledWith('RELEASE', 'r1', 'pause', ''));
    const updated = (await screen.findByText('Release 1.0')).closest('tr') as HTMLElement;
    await waitFor(() => expect(within(updated).getByText('Pausiert')).toBeInTheDocument());
  });

  it('schickt den angezeigten Halt mit und lädt nach einer Ablehnung neu', async () => {
    const halt = { state: 'HALTED', actions: [{ id: 'resume', label: 'Fortsetzen' }] } as Partial<AutomationOverviewItem>;
    apiMock.getAutomationOverview
      .mockResolvedValueOnce(overview({ items: [item({ ...halt, halt_reason: 'Not-Aus', halt_ref: 'halt-1' })] }))
      .mockResolvedValue(overview({ items: [item({ ...halt, halt_reason: 'Zwei Läufe', halt_ref: 'halt-2' })] }));
    apiMock.actFromAutomationOverview.mockRejectedValue(new Error('Der Halt hat sich inzwischen geändert.'));
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Fortsetzen' }));
    expect(await screen.findByText('Zwei Läufe')).toBeInTheDocument();
    expect(notifyMock.error).toHaveBeenCalledWith('Der Halt hat sich inzwischen geändert.');
    expect(apiMock.actFromAutomationOverview).toHaveBeenCalledWith('TASK', 'a1', 'resume', 'halt-1');
  });

  it('führt aus jeder Zeile zurück an die Startstelle', async () => {
    renderPanel();
    const row = (await screen.findByText('KT-1 Konzept')).closest('tr') as HTMLElement;
    fireEvent.click(within(row).getByRole('button', { name: 'Öffnen' }));
    expect(navigateMock).toHaveBeenCalledWith('/projects?project=p2&thread=k1');
  });

  it('zeigt Nicht-Admins keine Steueraktionen', async () => {
    apiMock.getAutomationOverview.mockResolvedValue(overview({ can_act: false }));
    renderPanel();
    await screen.findByText('Release 1.0');
    expect(screen.queryByRole('button', { name: 'Pausieren' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Abbrechen' })).not.toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Öffnen' })).toHaveLength(3);
  });

  it('nutzt responsiveLayout="stack" mit Breakpoint 575.98px für die Automatiklauf-Tabelle (TW-587)', async () => {
    renderPanel();
    expect(await screen.findByText('TW-1 Endpunkt', { selector: 'td *' })).toBeInTheDocument();
    expect(document.querySelector('.p-datatable')).toHaveClass('p-datatable-responsive-stack');
  });
});
