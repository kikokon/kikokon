import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { PlanningSession, Task } from '../types';

const apiMock = vi.hoisted(() => ({
  listPlanningSessions: vi.fn(),
  createPlanningSession: vi.fn(),
  getPlanningSession: vi.fn(),
  sendPlanningMessage: vi.fn(),
  savePlanningProposal: vi.fn(),
  confirmPlanningSession: vi.fn(),
  cancelPlanningSession: vi.fn(),
}));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('./MarkdownViewer', () => ({ MarkdownViewer: ({ content }: { content: string }) => <div>{content}</div> }));

import { PlanningSessionPanel } from './PlanningSessionPanel';

const TASKS = [
  { id: 't1', task_key: 'TW-1', title: 'Endpunkt', status: 'TODO', priority: 'HIGH' },
  { id: 't2', task_key: 'TW-2', title: 'Maske', status: 'TODO', priority: 'LOW' },
  { id: 't3', task_key: 'TW-3', title: 'Doku', status: 'REFINEMENT', priority: 'LOW' },
] as unknown as Task[];

function makeSession(overrides: Partial<PlanningSession> = {}): PlanningSession {
  return {
    id: 's1',
    project_id: 'p1',
    status: 'OPEN',
    selection_mode: 'STATUS',
    selection_statuses: ['TODO', 'REFINEMENT'],
    tql_query: '',
    task_ids: ['t1', 't2', 't3'],
    task_count: 3,
    messages: [{ role: 'SYSTEM', content: 'Planungssitzung angelegt mit 3 Task(s).' }],
    proposal: {},
    job: {},
    created_by: 'morgan',
    created_at: '2026-12-08T08:00:00Z',
    updated_at: '2026-12-08T08:00:00Z',
    context: {
      tasks: TASKS.map((t) => ({ id: t.id, task_key: t.task_key!, title: t.title, status: t.status, links: [] })),
      stages: [],
    },
    ...overrides,
  };
}

const PROPOSAL = {
  releases: [
    { version: '1.5.0', title: 'API zuerst', order: 1, target_stage: '', goal: 'Export', target_date: '2027-01-31', target_date_kind: 'SOFT' as const, constraints: '', task_keys: ['TW-1'], rationale: 'Die Maske braucht den Endpunkt.' },
    { version: '1.6.0', title: 'Oberfläche', order: 2, target_stage: '', goal: 'Maske', target_date: null, target_date_kind: 'SOFT' as const, constraints: '', task_keys: ['TW-2'], rationale: 'Baut auf 1.5.0 auf.' },
  ],
  unassigned: [{ task_key: 'TW-3', reason: 'Noch nicht geschärft' }],
  notes: '',
  source: 'KI',
};

function renderPanel(props: Partial<Parameters<typeof PlanningSessionPanel>[0]> = {}) {
  const onConfirmed = vi.fn();
  render(
    <PrimeReactProvider>
      <PlanningSessionPanel projectId="p1" tasks={TASKS} onConfirmed={onConfirmed} {...props} />
    </PrimeReactProvider>,
  );
  return { onConfirmed };
}

describe('PlanningSessionPanel (TW-123)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    apiMock.listPlanningSessions.mockResolvedValue([]);
    apiMock.sendPlanningMessage.mockResolvedValue(makeSession({ job: { status: 'RUNNING' } }));
  });

  it('startet eine Sitzung über die Statusauswahl und lässt die KI gleich beginnen', async () => {
    const created = makeSession();
    apiMock.createPlanningSession.mockResolvedValue(created);
    apiMock.getPlanningSession.mockResolvedValue(makeSession({ job: { status: 'RUNNING' } }));
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Planungssitzung starten' }));
    await waitFor(() => expect(apiMock.createPlanningSession).toHaveBeenCalledWith('p1', { statuses: ['TODO', 'REFINEMENT'] }));
    await waitFor(() => expect(apiMock.sendPlanningMessage).toHaveBeenCalledWith('p1', 's1', ''));
    expect(await screen.findByText('Die KI arbeitet…')).toBeInTheDocument();
  });

  it('wertet eine TQL-Abfrage im Browser aus und schickt ihre Treffer', async () => {
    apiMock.createPlanningSession.mockResolvedValue(makeSession());
    apiMock.getPlanningSession.mockResolvedValue(makeSession());
    renderPanel();

    const input = await screen.findByLabelText('oder TQL-Abfrage');
    fireEvent.change(input, { target: { value: 'priority = HIGH' } });
    expect(screen.getByTestId('planning-tql-result')).toHaveTextContent('1 Task(s) gefunden');
    fireEvent.click(screen.getByRole('button', { name: 'Planungssitzung starten' }));
    await waitFor(() => expect(apiMock.createPlanningSession).toHaveBeenCalledWith('p1', { tql_query: 'priority = HIGH', task_ids: ['t1'] }));
  });

  it('plant beim Einstieg aus dem Gate-Dialog nur den übergebenen Task', async () => {
    apiMock.createPlanningSession.mockResolvedValue(makeSession());
    apiMock.getPlanningSession.mockResolvedValue(makeSession());
    renderPanel({ preselectedTask: { id: 't2', task_key: 'TW-2', title: 'Maske' } });

    fireEvent.click(await screen.findByRole('button', { name: 'Nur TW-2 planen' }));
    await waitFor(() => expect(apiMock.createPlanningSession).toHaveBeenCalledWith('p1', expect.objectContaining({ task_ids: ['t2'] })));
  });

  it('zeigt Rückfragen der KI als Knöpfe und schickt die gewählte Antwort', async () => {
    const asking = makeSession({
      messages: [
        { role: 'SYSTEM', content: 'angelegt' },
        { role: 'ASSISTANT', content: 'Ich brauche den Termin.\n\n```questions\n[{"question": "Wann live?", "options": ["Januar", "Egal"]}]\n```' },
      ],
      job: { status: 'DONE' },
    });
    apiMock.listPlanningSessions.mockResolvedValue([asking]);
    apiMock.getPlanningSession.mockResolvedValue(asking);
    renderPanel();

    expect(await screen.findByText('Ich brauche den Termin.')).toBeInTheDocument();
    expect(screen.getByText(/Noch kein Vorschlag/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Januar' }));
    await waitFor(() => expect(apiMock.sendPlanningMessage).toHaveBeenCalledWith('p1', 's1', 'Wann live? Januar'));
  });

  it('lässt den PO den Vorschlag ändern und speichert erst dann; angelegt wird dabei nichts', async () => {
    const proposed = makeSession({ proposal: PROPOSAL, job: { status: 'DONE' } });
    apiMock.listPlanningSessions.mockResolvedValue([proposed]);
    apiMock.getPlanningSession.mockResolvedValue(proposed);
    apiMock.savePlanningProposal.mockImplementation(async (_p, _s, proposal) => makeSession({ proposal, job: { status: 'DONE' } }));
    renderPanel();

    const first = await screen.findByTestId('planning-release-0');
    expect(within(first).getByText(/Die Maske braucht den Endpunkt/)).toBeInTheDocument();
    expect(screen.getByTestId('planning-unassigned')).toHaveTextContent('TW-3 · Doku');
    const save = screen.getByRole('button', { name: 'Änderungen speichern' });
    expect(save).toBeDisabled();

    fireEvent.change(within(first).getByLabelText('Ziel'), { target: { value: 'Export bis Januar' } });
    expect(screen.getByText('geändert, noch nicht gespeichert')).toBeInTheDocument();
    fireEvent.click(save);

    await waitFor(() => expect(apiMock.savePlanningProposal).toHaveBeenCalledTimes(1));
    expect(apiMock.savePlanningProposal.mock.calls[0][2].releases[0].goal).toBe('Export bis Januar');
    expect(apiMock.confirmPlanningSession).not.toHaveBeenCalled();
  });

  it('bestätigt erst nach Rückfrage und meldet danach, was angelegt wurde', async () => {
    const proposed = makeSession({ proposal: PROPOSAL, job: { status: 'DONE' } });
    apiMock.listPlanningSessions.mockResolvedValue([proposed]);
    apiMock.getPlanningSession.mockResolvedValue(proposed);
    apiMock.confirmPlanningSession.mockResolvedValue(
      makeSession({
        status: 'CONFIRMED',
        messages: [{ role: 'SYSTEM', content: 'Bestätigt von morgan: 2 Release(s) angelegt, 2 Task(s) zugeordnet.' }],
        proposal: { ...PROPOSAL, result: [{ release_id: 'r1', version: '1.5.0', created: true, task_keys: ['TW-1'] }] },
      }),
    );
    const { onConfirmed } = renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Bestätigen' }));
    expect(apiMock.confirmPlanningSession).not.toHaveBeenCalled(); // vor der Rückfrage entsteht nichts
    expect(await screen.findByText(/2 Release\(s\) werden angelegt und 2 Task\(s\) zugeordnet/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Jetzt anlegen' }));

    await waitFor(() => expect(apiMock.confirmPlanningSession).toHaveBeenCalledWith('p1', 's1'));
    await waitFor(() => expect(onConfirmed).toHaveBeenCalledTimes(1));
    expect(await screen.findByTestId('planning-confirmed')).toHaveTextContent('1.5.0 (neu angelegt): TW-1');
  });

  it('zeigt einen Fehler der KI-Runde und des Servers, ohne die Sitzung zu verlieren', async () => {
    const failed = makeSession({ proposal: PROPOSAL, job: { status: 'FAILED', error: 'Der Vorschlag ist nicht stimmig: TW-2 wartet auf TW-1.' } });
    apiMock.listPlanningSessions.mockResolvedValue([failed]);
    apiMock.getPlanningSession.mockResolvedValue(failed);
    apiMock.confirmPlanningSession.mockRejectedValue(new Error('TW-2 ist inzwischen abgeschlossen.'));
    const { onConfirmed } = renderPanel();

    expect(await screen.findByText(/nicht stimmig/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Bestätigen' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Jetzt anlegen' }));
    expect(await screen.findByText('TW-2 ist inzwischen abgeschlossen.')).toBeInTheDocument();
    expect(onConfirmed).not.toHaveBeenCalled();
    expect(screen.getByTestId('planning-release-0')).toBeInTheDocument();
  });

  it('bricht die Sitzung ab und bietet danach eine neue an', async () => {
    const open = makeSession({ job: { status: 'DONE' } });
    apiMock.listPlanningSessions.mockResolvedValue([open]);
    apiMock.getPlanningSession.mockResolvedValue(open);
    apiMock.cancelPlanningSession.mockResolvedValue(makeSession({ status: 'CANCELLED' }));
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Sitzung abbrechen' }));
    await waitFor(() => expect(apiMock.cancelPlanningSession).toHaveBeenCalledWith('p1', 's1'));
    expect(await screen.findByText(/Es wurde nichts angelegt/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Planungssitzung starten' })).toBeInTheDocument();
  });
});
