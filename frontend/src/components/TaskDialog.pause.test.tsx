import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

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
  id: 't387', task_key: 'TW-387', title: 'Not-Aus', description: '', status: 'IN_PROGRESS', priority: 'MEDIUM',
  category: 'BACKEND_SERVICE', required_skill: 'none', tags: [], story_points: 1,
  has_active_ai_run: true, has_ai_result: false, is_paused: false,
} as any;

describe('TaskDialog – Not-Aus bei aktivem Lauf', () => {
  it('stürzt beim Anhaken nicht ab und speichert den Not-Aus', async () => {
    getTask.mockResolvedValue(task);
    const onSave = vi.fn().mockResolvedValue(true);
    render(
      <TaskDialog visible onHide={() => undefined} onSave={onSave} task={task}
        onOpenAiImplement={() => undefined} />,
    );
    // Deaktivierter KI-Knopf mit Tooltip (showOnDisabled) während des Laufs
    expect(screen.getByRole('button', { name: /KI-Umsetzung läuft/ })).toBeTruthy();
    fireEvent.click(screen.getByLabelText('Not-Aus / Pausieren'));
    expect(screen.queryByRole('button', { name: /KI-Umsetzung läuft/ })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Speichern/ }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ is_paused: true }), expect.anything()));
  });
});
