import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { PrimeReactProvider } from 'primereact/api';
import type { AutomationOverview, AutomationOverviewItem } from '../types';

const apiMock = vi.hoisted(() => ({
  getAutomationOverview: vi.fn(),
  actFromAutomationOverview: vi.fn(),
  cancelQueuedExecution: vi.fn(),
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
    step_label: 'Umsetzung', halt_code: '', halt_reason: '', pause_requested: false, triggered_by: 'dana',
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
    vi.clearAllMocks();
    apiMock.getAutomationOverview.mockResolvedValue(overview());
  });

  it('fasst die Zustände im Zähler zusammen', () => {
    expect(countSummary({ RUNNING: 3, WAITING: 0, HALTED: 2, PAUSED: 1 })).toBe('3 laufen · 2 angehalten · 1 pausiert');
    expect(countSummary({ RUNNING: 1, WAITING: 1, HALTED: 0, PAUSED: 0 })).toBe('1 läuft · 1 wartet');
    expect(countSummary({ RUNNING: 0, WAITING: 0, HALTED: 0, PAUSED: 0 })).toBe('Keine offenen Automatikläufe');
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
    await waitFor(() => expect(apiMock.actFromAutomationOverview).toHaveBeenCalledWith('RELEASE', 'r1', 'pause'));
    const updated = (await screen.findByText('Release 1.0')).closest('tr') as HTMLElement;
    await waitFor(() => expect(within(updated).getByText('Pausiert')).toBeInTheDocument());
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
});
