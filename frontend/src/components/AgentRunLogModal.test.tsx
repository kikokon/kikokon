import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const apiMock = vi.hoisted(() => ({
  getExecutionRuns: vi.fn(),
  getTasks: vi.fn(),
  postComment: vi.fn(),
  cancelExecutionRun: vi.fn(),
}));
const userMock = vi.hoisted(() => ({ currentUser: { display_name: 'Morgan', role: 'PRODUCT_OWNER' } }));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({
  useNotify: () => notifyMock,
}));
vi.mock('../context/UserContext', () => ({ useUser: () => userMock }));

import { AgentRunLogModal } from './AgentRunLogModal';
import { RunResultTransfer } from './RunResultTransfer';

const long = 'Spike-Ergebnis: ' + 'Stage-Rollen fehlen. '.repeat(40) + 'ENDE-DES-BERICHTS';
const run = {
  id: 'r1', title: 'Spike', model_name: 'codex', skill_used: 'verification-audit', status: 'SUCCESS',
  summary: long, total_duration_ms: 1, total_tokens: 0, created_at: '2026-12-05T20:29:00Z',
  steps: [{ step_index: 1, step_type: 'COMPLETED', title: 'CLI-Ausführung abgeschlossen', detail: long.slice(0, 500), status: 'SUCCESS' }],
} as any;

describe('AgentRunLogModal', () => {
  it('unterscheidet gemeldete Nullwerte von fehlenden Angaben', async () => {
    apiMock.getExecutionRuns.mockResolvedValue([{
      ...run, model: null, duration_ms: 0,
      usage: { input_tokens: 0, output_tokens: 3, cache_read_tokens: 42, cache_write_tokens: null, total_tokens: null },
    }]);
    render(<AgentRunLogModal visible onHide={() => undefined} taskId="t1" />);
    const text = (await screen.findByTestId('run-usage')).textContent;
    expect(text).toContain('Modell: nicht gemeldet');
    expect(text).toContain('Dauer: 0 ms');
    expect(text).toContain('Eingabe: 0');
    expect(text).toContain('Ausgabe: 3');
    expect(text).toContain('Cache gelesen: 42');
    expect(text).toContain('Cache geschrieben: nicht gemeldet');
    expect(text).toContain('Tokens gesamt: nicht gemeldet');
  });

  it('zeigt das vollständige Ergebnis, nicht nur den gekürzten Schritt', async () => {
    apiMock.getExecutionRuns.mockResolvedValue([run]);
    render(<AgentRunLogModal visible onHide={() => undefined} taskId="t1" />);
    await waitFor(() => expect(screen.getByTestId('run-result').textContent).toContain('ENDE-DES-BERICHTS'));
    expect(screen.getByRole('button', { name: /Ergebnis übernehmen/ })).toBeTruthy();
  });
});

describe('RunResultTransfer', () => {
  it('hängt das ganze Ergebnis als Kommentar an den gewählten Task', async () => {
    apiMock.getTasks.mockResolvedValue([
      { id: 't1', task_key: 'TW-112', title: 'Spike', status: 'REVIEW' },
      { id: 't2', task_key: 'TW-107', title: 'Releaseplanung', status: 'REFINEMENT' },
    ]);
    apiMock.postComment.mockResolvedValue({});
    render(<RunResultTransfer run={run} taskId="t1" />);
    fireEvent.click(screen.getByRole('button', { name: /Ergebnis übernehmen/ }));
    await waitFor(() => expect(apiMock.getTasks).toHaveBeenCalled());
    fireEvent.click(screen.getByTestId('run-transfer').querySelector('.p-dropdown-trigger') as Element);
    fireEvent.click(await screen.findByText('TW-107 · Releaseplanung'));
    expect(screen.queryByText('TW-112 · Spike')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Als Kommentar anhängen/ }));
    await waitFor(() => expect(apiMock.postComment).toHaveBeenCalled());
    const payload = apiMock.postComment.mock.calls[0][0];
    expect(payload.task_id).toBe('t2');
    expect(payload.author_name).toBe('Morgan');
    expect(payload.kind).toBe('VORPRUEFUNG'); // Ergebnis eines KI-Laufs ist Kontext, kein Auftrag
    expect(payload.content).toContain('TW-112');
    expect(payload.content).toContain('ENDE-DES-BERICHTS');
  });
});

describe('AgentRunLogModal: Phase und Ausgang', () => {
  it('zeigt bei einem wartenden Lauf die Phase statt des Status', async () => {
    apiMock.getExecutionRuns.mockResolvedValue([
      { ...run, id: 'r2', status: 'PENDING', phase: 'WARTET', summary: '', total_duration_ms: 0, created_at: new Date().toISOString(), steps: [] },
    ]);
    render(<AgentRunLogModal visible onHide={() => undefined} taskId="t1" />);
    await waitFor(() => expect(screen.getByTestId('run-phase').textContent).toContain('Wartet seit'));
  });

  it('zeigt Ausgang der CLI, Worktree und Testnachweis getrennt vom Status', async () => {
    apiMock.getExecutionRuns.mockResolvedValue([
      {
        ...run, id: 'r3', status: 'WARNING', cli_outcome: 'ZEITLIMIT', cli_exit_code: null,
        worktree_has_changes: true, changed_files_count: 4, test_evidence: 'Ran 12 tests in 1.0s OK',
        steps: [{ step_index: 1, type: 'ERROR', title: 'CLI-Fehler', detail: 'Zeitlimit' }],
      },
    ]);
    render(<AgentRunLogModal visible onHide={() => undefined} taskId="t1" />);
    await waitFor(() => expect(screen.getByTestId('run-facts').textContent).toContain('Zeitlimit erreicht'));
    const facts = screen.getByTestId('run-facts').textContent || '';
    expect(facts).toContain('4 Datei(en) geändert');
    expect(facts).toContain('Ran 12 tests in 1.0s OK');
    expect(screen.queryByTestId('run-phase')).toBeNull();
    expect(screen.queryByTestId('run-current-activity')).toBeNull();
  });

  it('zeigt oben die Aktuell-Zeile und die neuen Fortschrittsschritte im laufenden Runlog (TW-527)', async () => {
    apiMock.getExecutionRuns.mockResolvedValue([
      {
        ...run,
        id: 'r4',
        status: 'PENDING',
        phase: 'LAEUFT',
        summary: '',
        total_duration_ms: 0,
        created_at: new Date().toISOString(),
        started_at: new Date().toISOString(),
        steps: [
          { step_index: 1, type: 'STARTED', title: 'CLI gestartet', detail: '' },
          { step_index: 2, type: 'PROGRESS', title: 'liest backend/router.py', detail: '' },
          { step_index: 3, type: 'PROGRESS', title: 'Tests: python manage.py test', detail: 'bearbeitet backend/router.py' },
        ],
      },
    ]);
    render(<AgentRunLogModal visible onHide={() => undefined} taskId="t1" />);
    await waitFor(() => expect(screen.getByTestId('run-current-activity').textContent).toContain('Aktuell:'));
    expect(screen.getByTestId('run-current-activity').textContent).toContain('Tests: python manage.py test');
    expect(screen.getByText('liest backend/router.py')).toBeTruthy();
  });
});

describe('AgentRunLogModal: Lauf abbrechen (TW-572)', () => {
  const pendingRun = {
    ...run,
    id: 'r-cancel-1',
    status: 'PENDING',
    phase: 'LAEUFT',
    summary: '',
    total_duration_ms: 0,
    created_at: '2026-12-26T08:00:00Z',
    started_at: '2026-12-26T08:00:05Z',
    steps: [{ step_index: 1, type: 'STARTED', title: 'Gestartet', detail: '' }],
  };

  it('bietet für PO den Knopf „Lauf abbrechen“ mit Bestätigungsdialog und zeigt den abgebrochenen Stand', async () => {
    userMock.currentUser = { display_name: 'Morgan', role: 'PRODUCT_OWNER' };
    apiMock.cancelExecutionRun.mockReset();
    apiMock.getExecutionRuns.mockResolvedValue([pendingRun]);
    const cancelledRun = {
      ...pendingRun,
      status: 'CANCELLED',
      phase: '',
      cli_outcome: 'ABGEBROCHEN',
      cancelled_by: 'Morgan',
      cancelled_at: '2026-12-26T08:02:00Z',
      summary: 'Lauf abgebrochen von Morgan.',
      total_duration_ms: 115000,
      steps: [
        ...pendingRun.steps,
        { step_index: 2, type: 'CANCELLED', title: 'Lauf abgebrochen', detail: 'Abgebrochen von Morgan.' },
      ],
    };
    apiMock.cancelExecutionRun.mockResolvedValue({
      cancelled: true,
      state: 'CANCELLED',
      message: 'KI-Lauf wurde abgebrochen. Worktree und Task-Status bleiben unverändert.',
      run: cancelledRun,
    });
    const confirmSpy = vi.spyOn(window, 'confirm');

    render(<AgentRunLogModal visible onHide={() => undefined} taskId="t1" />);
    const cancelBtn = await screen.findByRole('button', { name: /Lauf abbrechen/ });
    fireEvent.click(cancelBtn);

    // Kein natives window.confirm; stattdessen Bestätigungsdialog vor dem API-Aufruf
    expect(confirmSpy).not.toHaveBeenCalled();
    expect(apiMock.cancelExecutionRun).not.toHaveBeenCalled();
    expect(await screen.findByText(/KI-Lauf abbrechen\?/)).toBeTruthy();

    fireEvent.click(screen.getByTestId('confirm-cancel-run-btn'));
    await waitFor(() => expect(apiMock.cancelExecutionRun).toHaveBeenCalledWith('r-cancel-1'));
    await waitFor(() => expect(screen.getByTestId('run-status-tag').textContent).toContain('Abgebrochen'));
    expect(screen.getByTestId('run-facts').textContent).toContain('Morgan');
    confirmSpy.mockRestore();
  });

  it('meldet HTTP 404 vom Worker verständlich und lässt den Lauf unverändert', async () => {
    userMock.currentUser = { display_name: 'Admin', role: 'ADMIN' };
    apiMock.cancelExecutionRun.mockReset();
    apiMock.getExecutionRuns.mockResolvedValue([pendingRun]);
    apiMock.cancelExecutionRun.mockResolvedValue({
      cancelled: false,
      state: 'NOT_FOUND',
      message: 'Der Job oder die Abbruch-Route ist auf dem Worker nicht bekannt (HTTP 404). Der Lauf bleibt unverändert.',
      run: pendingRun,
    });

    render(<AgentRunLogModal visible onHide={() => undefined} taskId="t1" />);
    fireEvent.click(await screen.findByRole('button', { name: /Lauf abbrechen/ }));
    fireEvent.click(await screen.findByTestId('confirm-cancel-run-btn'));

    await waitFor(() => expect(apiMock.cancelExecutionRun).toHaveBeenCalledWith('r-cancel-1'));
    expect(await screen.findByText(/HTTP 404/)).toBeTruthy();
    expect(screen.getByTestId('run-phase')).toBeTruthy();
  });

  it('zeigt den Abbrechen-Knopf für DEVELOPER nicht an', async () => {
    userMock.currentUser = { display_name: 'Dev', role: 'DEVELOPER' };
    apiMock.getExecutionRuns.mockResolvedValue([pendingRun]);

    render(<AgentRunLogModal visible onHide={() => undefined} taskId="t1" />);
    await waitFor(() => expect(screen.getByTestId('run-phase')).toBeTruthy());
    expect(screen.queryByRole('button', { name: /Lauf abbrechen/ })).toBeNull();
  });
});
