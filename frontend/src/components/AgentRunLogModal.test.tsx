import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const apiMock = vi.hoisted(() => ({ getExecutionRuns: vi.fn(), getTasks: vi.fn(), postComment: vi.fn() }));
vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }),
}));
vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { display_name: 'Morgan' } }) }));

import { AgentRunLogModal } from './AgentRunLogModal';
import { RunResultTransfer } from './RunResultTransfer';

const long = 'Spike-Ergebnis: ' + 'Stage-Rollen fehlen. '.repeat(40) + 'ENDE-DES-BERICHTS';
const run = {
  id: 'r1', title: 'Spike', model_name: 'codex', skill_used: 'verification-audit', status: 'SUCCESS',
  summary: long, total_duration_ms: 1, total_tokens: 0, created_at: '2026-12-05T20:29:00Z',
  steps: [{ step_index: 1, step_type: 'COMPLETED', title: 'CLI-Ausführung abgeschlossen', detail: long.slice(0, 500), status: 'SUCCESS' }],
} as any;

describe('AgentRunLogModal', () => {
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
  });
});
