import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

const getTask = vi.hoisted(() => vi.fn(() => Promise.resolve({})));
const changeDummyPhase = vi.hoisted(() => vi.fn());
const applyDummySummary = vi.hoisted(() => vi.fn());
const discardDummySummary = vi.hoisted(() => vi.fn());
const retryDummySummary = vi.hoisted(() => vi.fn());

vi.mock('../api/client', () => ({
  api: new Proxy(
    {},
    {
      get: (_t, key) => {
        if (key === 'getTask') return getTask;
        if (key === 'changeDummyPhase') return changeDummyPhase;
        if (key === 'applyDummySummary') return applyDummySummary;
        if (key === 'discardDummySummary') return discardDummySummary;
        if (key === 'retryDummySummary') return retryDummySummary;
        if (key === 'getIncidents') return () => Promise.resolve({ items: [], total: 0 });
        return () => Promise.resolve([]);
      },
    },
  ),
}));
vi.mock('../context/ToastContext', () => ({
  useNotify: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }),
}));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: {} }) }));
vi.mock('./CommentStream', () => ({ CommentStream: () => null }));
vi.mock('./AttachmentPanel', () => ({ AttachmentPanel: () => null }));
vi.mock('./ThreadDialog', () => ({ ThreadDialog: () => null }));
vi.mock('./DuplicateTaskDialog', () => ({ DuplicateTaskDialog: () => null }));

import { TaskDialog } from './TaskDialog';

const mergedDummyTask = {
  id: 't311',
  task_key: 'TW-311',
  title: 'Bestellübersicht',
  description: 'Bestehende Beschreibung',
  status: 'REVIEW',
  ui_phase: 'DUMMY',
  priority: 'MEDIUM',
  category: 'FRONTEND_UI',
  required_skill: 'none',
  tags: [],
  story_points: 2,
  forgejo_pr_number: 123,
  forgejo_pr_url: 'https://forgejo.test/pulls/123',
  forgejo_pr_merged: true,
  dummy_state: { round: 2 },
} as any;

describe('TaskDialog – Dummy-Abstimmung zusammenfassen (TW-311)', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it('startet beim Freigeben die KI-Zusammenfassung, pollt das Ergebnis, lässt bearbeiten und übernimmt in die Beschreibung', async () => {
    vi.useFakeTimers();
    const runningTask = {
      ...mergedDummyTask,
      ui_phase: 'UMSETZUNG',
      status: 'TODO',
      forgejo_pr_number: null,
      forgejo_pr_url: '',
      forgejo_pr_merged: false,
      dummy_state: {
        round: 2,
        archived_prs: [{ number: 123 }],
        approved_by: 'morgan',
        approval_summary: {
          status: 'RUNNING',
          round: 2,
          run_id: 'run-1',
          comment_count: 3,
        },
      },
    };
    const doneTask = {
      ...runningTask,
      dummy_state: {
        ...runningTask.dummy_state,
        approval_summary: {
          status: 'DONE',
          round: 2,
          run_id: 'run-1',
          comment_count: 3,
          model: 'worker-claude-cli',
          proposal: '## Am Dummy abgestimmt (Runde 2)\n\n- Suchfeld oben links.',
        },
      },
    };
    const appliedTask = {
      ...doneTask,
      description: 'Bestehende Beschreibung\n\n## Am Dummy abgestimmt (Runde 2)\n\n- Suchfeld oben links.\n- Export ausblenden.',
      dummy_state: {
        round: 2,
        archived_prs: [{ number: 123 }],
        approved_by: 'morgan',
      },
    };

    changeDummyPhase.mockResolvedValueOnce(runningTask);
    getTask.mockResolvedValue(doneTask);
    applyDummySummary.mockResolvedValueOnce(appliedTask);

    const onSelectTask = vi.fn();
    const onSaved = vi.fn();
    render(
      <TaskDialog
        visible
        onHide={() => undefined}
        onSave={() => undefined}
        onSelectTask={onSelectTask}
        onSaved={onSaved}
        task={mergedDummyTask}
      />,
    );

    const phaseBar = screen.getByTestId('dummy-phase-bar');
    fireEvent.click(within(phaseBar).getByRole('button', { name: 'Dummy freigeben' }));

    await act(async () => {
      await Promise.resolve();
    });
    expect(changeDummyPhase).toHaveBeenCalledWith('t311', 'approve');
    expect(screen.getByTestId('dummy-approval-summary')).toHaveTextContent(/fasst die Kundenkommentare/i);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(4000);
    });
    expect(getTask).toHaveBeenCalledWith('t311');

    const box = screen.getByTestId('dummy-approval-summary');
    expect(box).toHaveTextContent(/Am Dummy abgestimmt \(Runde 2\)/);
    const textarea = within(box).getByRole('textbox');
    expect(textarea).toHaveValue('## Am Dummy abgestimmt (Runde 2)\n\n- Suchfeld oben links.');

    fireEvent.change(textarea, {
      target: { value: '## Am Dummy abgestimmt (Runde 2)\n\n- Suchfeld oben links.\n- Export ausblenden.' },
    });
    fireEvent.click(within(box).getByRole('button', { name: 'In Beschreibung übernehmen' }));

    await act(async () => {
      await Promise.resolve();
    });
    expect(applyDummySummary).toHaveBeenCalledWith(
      't311',
      '## Am Dummy abgestimmt (Runde 2)\n\n- Suchfeld oben links.\n- Export ausblenden.',
      undefined,
    );
    expect(screen.queryByTestId('dummy-approval-summary')).toBeNull();
    expect(onSelectTask).toHaveBeenLastCalledWith(appliedTask);
    expect(onSaved).toHaveBeenCalled();
  });

  it('bietet bei Fehler Erneut zusammenfassen und Verwerfen an', async () => {
    const failedTask = {
      ...mergedDummyTask,
      ui_phase: 'UMSETZUNG',
      status: 'TODO',
      dummy_state: {
        round: 1,
        approval_summary: {
          status: 'FAILED',
          round: 1,
          error: 'Worker schläft',
        },
      },
    };
    const retriedTask = {
      ...failedTask,
      dummy_state: {
        round: 1,
        approval_summary: { status: 'RUNNING', round: 1, run_id: 'run-2' },
      },
    };
    const clearedTask = { ...failedTask, dummy_state: { round: 1 } };

    let finishRetry!: (value: typeof retriedTask) => void;
    const retryResponse = new Promise<typeof retriedTask>((resolve) => {
      finishRetry = resolve;
    });
    retryDummySummary.mockReturnValueOnce(retryResponse);
    getTask.mockResolvedValue(retriedTask);
    discardDummySummary.mockResolvedValueOnce(clearedTask);

    const onSelectTask = vi.fn();
    render(
      <TaskDialog
        visible
        onHide={() => undefined}
        onSave={() => undefined}
        onSelectTask={onSelectTask}
        task={failedTask}
      />,
    );

    const box = screen.getByTestId('dummy-approval-summary');
    expect(box).toHaveTextContent('Worker schläft');

    fireEvent.click(within(box).getByRole('button', { name: 'Erneut zusammenfassen' }));
    await waitFor(() => expect(retryDummySummary).toHaveBeenCalledWith('t311'));
    expect(within(box).getByRole('button', { name: 'Verwerfen' })).toBeDisabled();

    await act(async () => {
      finishRetry(retriedTask);
    });
    const runningBox = screen.getByTestId('dummy-approval-summary');
    expect(runningBox).toHaveTextContent(/fasst die Kundenkommentare/i);
    const discard = within(runningBox).getByRole('button', { name: 'Verwerfen' });
    expect(discard).toBeEnabled();

    fireEvent.click(discard);
    await waitFor(() => expect(discardDummySummary).toHaveBeenCalledWith('t311'));
    await waitFor(() => expect(screen.queryByTestId('dummy-approval-summary')).toBeNull());
  });
});
