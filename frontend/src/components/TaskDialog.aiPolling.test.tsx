import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';

const getTask = vi.hoisted(() => vi.fn());
vi.mock('../api/client', () => ({
  api: new Proxy(
    {},
    {
      get: (_t, key) => {
        if (key === 'getTask') return getTask;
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

const task = {
  id: 't114', task_key: 'TW-114', title: 'Modell', description: '', status: 'IN_PROGRESS', priority: 'MEDIUM',
  category: 'BACKEND_SERVICE', required_skill: 'none', tags: [], story_points: 1,
  has_active_ai_run: true, has_ai_result: true,
} as any;

describe('TaskDialog – KI-Lauf im Hintergrund', () => {
  afterEach(() => vi.useRealTimers());

  it('aktualisiert den KI-Knopf, sobald der Lauf fertig ist', async () => {
    vi.useFakeTimers();
    getTask.mockResolvedValue({
      ...task, status: 'REVIEW', has_active_ai_run: false,
      last_run_usage: { model: 'opus', duration_ms: null, usage: { total_tokens: 0 } },
    });
    const onAiRunFinished = vi.fn();
    render(
      <TaskDialog visible onHide={() => undefined} onSave={() => undefined} task={task}
        onOpenAiImplement={() => undefined} onAiRunFinished={onAiRunFinished} />,
    );
    expect(screen.getByRole('button', { name: /KI-Umsetzung läuft/ })).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(getTask).toHaveBeenCalledWith('t114');
    expect(screen.queryByRole('button', { name: /KI-Umsetzung läuft/ })).toBeNull();
    expect(screen.getByRole('button', { name: /Worktree & Test-Preview/ })).toBeTruthy();
    expect(onAiRunFinished).toHaveBeenCalledTimes(1);
    const usage = screen.getByTestId('run-usage').textContent;
    expect(usage).toContain('Modell: opus');
    expect(usage).toContain('Dauer: nicht gemeldet');
    expect(usage).toContain('Tokens gesamt: 0');
  });
});
