import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const getTask = vi.hoisted(() => vi.fn());
const cancelExecutionRun = vi.hoisted(() => vi.fn());
const getExecutionRuns = vi.hoisted(() => vi.fn().mockResolvedValue([]));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));
const userMock = vi.hoisted(() => ({ currentUser: { display_name: 'PO', role: 'PRODUCT_OWNER' } }));

vi.mock('../api/client', () => ({
  api: new Proxy(
    {},
    {
      get: (_t, key) => {
        if (key === 'getTask') return getTask;
        if (key === 'cancelExecutionRun') return cancelExecutionRun;
        if (key === 'getExecutionRuns') return getExecutionRuns;
        if (key === 'getIncidents') return () => Promise.resolve({ items: [], total: 0 });
        return () => Promise.resolve([]);
      },
    },
  ),
}));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/UserContext', () => ({ useUser: () => userMock }));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: {} }) }));
vi.mock('./CommentStream', () => ({ CommentStream: () => null }));
vi.mock('./AttachmentPanel', () => ({ AttachmentPanel: () => null }));
vi.mock('./ThreadDialog', () => ({ ThreadDialog: () => null }));
vi.mock('./DuplicateTaskDialog', () => ({ DuplicateTaskDialog: () => null }));
vi.mock('./AutomationRunPanel', () => ({ AutomationRunPanel: () => null }));

import { TaskDialog } from './TaskDialog';

const runningTask = {
  id: 't572',
  task_key: 'TW-572',
  title: 'Lauf abbrechen',
  description: '',
  status: 'IN_PROGRESS',
  priority: 'MEDIUM',
  category: 'BACKEND_SERVICE',
  required_skill: 'none',
  tags: [],
  story_points: 1,
  has_active_ai_run: true,
  active_ai_run_id: 'run-572',
  has_ai_result: false,
} as any;

describe('TaskDialog – Laufenden KI-Lauf abbrechen (TW-572)', () => {
  it('zeigt im Task-Detail den Knopf „Lauf abbrechen“ mit Bestätigungsdialog und bricht nach Bestätigung ab', async () => {
    userMock.currentUser = { display_name: 'PO', role: 'PRODUCT_OWNER' };
    cancelExecutionRun.mockReset();
    getTask.mockReset();
    cancelExecutionRun.mockResolvedValue({
      cancelled: true,
      state: 'CANCELLED',
      message: 'KI-Lauf wurde abgebrochen. Worktree und Task-Status bleiben unverändert.',
      run: { id: 'run-572', status: 'CANCELLED', cli_outcome: 'ABGEBROCHEN' },
    });
    getTask.mockResolvedValue({ ...runningTask, has_active_ai_run: false, active_ai_run_id: null });
    const onAiRunFinished = vi.fn();
    const confirmSpy = vi.spyOn(window, 'confirm');

    render(
      <TaskDialog
        visible
        onHide={() => undefined}
        onSave={() => undefined}
        task={runningTask}
        onOpenAiImplement={() => undefined}
        onAiRunFinished={onAiRunFinished}
      />,
    );

    const cancelBtn = screen.getByRole('button', { name: /Lauf abbrechen/ });
    fireEvent.click(cancelBtn);

    expect(confirmSpy).not.toHaveBeenCalled();
    expect(cancelExecutionRun).not.toHaveBeenCalled();
    expect(await screen.findByText(/KI-Lauf abbrechen\?/)).toBeTruthy();

    fireEvent.click(screen.getByTestId('confirm-cancel-run-btn'));
    await waitFor(() => expect(cancelExecutionRun).toHaveBeenCalledWith('run-572'));
    await waitFor(() => expect(onAiRunFinished).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByRole('button', { name: /Lauf abbrechen/ })).toBeNull());
    // Task bleibt in IN_PROGRESS und kann neu gestartet werden
    expect(screen.getByRole('button', { name: /KI-Umsetzung starten/ })).toBeTruthy();
    confirmSpy.mockRestore();
  });

  it('zeigt bei bereits beendetem Job am Worker eine verständliche Meldung ohne Fehler im Lauf', async () => {
    userMock.currentUser = { display_name: 'Admin', role: 'ADMIN' };
    cancelExecutionRun.mockReset();
    getTask.mockReset();
    cancelExecutionRun.mockResolvedValue({
      cancelled: false,
      state: 'ALREADY_FINISHED',
      message: 'Der Job auf dem Worker war bereits beendet. Der Lauf bleibt unverändert.',
      run: { id: 'run-572', status: 'PENDING' },
    });
    getTask.mockResolvedValue(runningTask);

    render(
      <TaskDialog
        visible
        onHide={() => undefined}
        onSave={() => undefined}
        task={runningTask}
        onOpenAiImplement={() => undefined}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /Lauf abbrechen/ }));
    fireEvent.click(await screen.findByTestId('confirm-cancel-run-btn'));

    await waitFor(() => expect(cancelExecutionRun).toHaveBeenCalledWith('run-572'));
    expect(await screen.findByText(/bereits beendet/i)).toBeTruthy();
  });

  it('blendet „Lauf abbrechen“ für andere Rollen (DEVELOPER) aus', () => {
    userMock.currentUser = { display_name: 'Dev', role: 'DEVELOPER' };
    render(
      <TaskDialog
        visible
        onHide={() => undefined}
        onSave={() => undefined}
        task={runningTask}
        onOpenAiImplement={() => undefined}
      />,
    );
    expect(screen.queryByRole('button', { name: /Lauf abbrechen/ })).toBeNull();
  });
});
