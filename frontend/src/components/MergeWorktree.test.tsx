import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ConfirmDialog } from 'primereact/confirmdialog';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '../api/client';
import type { AutomationRun } from '../types';
import { MemoryRouter } from 'react-router-dom';
import { TasksPage } from '../pages/TasksPage';
import { AiAssistantModal } from './AiAssistantModal';
import { AutomationRunPanel } from './AutomationRunPanel';

vi.mock('../context/ToastContext', () => ({ useNotify: () => ({ error: vi.fn() }) }));
vi.mock('../context/UserContext', () => ({ useUser: () => ({ currentUser: { role: 'PRODUCT_OWNER' } }) }));
vi.mock('../context/SettingsContext', () => ({ useSettings: () => ({ settings: { ai_worker_profiles: [] } }) }));
vi.mock('../context/ProjectContext', () => ({ useActiveProject: () => ({ activeProjectId: null }) }));
vi.mock('../context/ReleaseGateContext', () => ({
  useReleaseGate: () => (_context: unknown, action: () => unknown) => action(),
}));
vi.mock('./BurndownWidget', () => ({ BurndownWidget: () => null }));
vi.mock('./BoardThreadOverlay', () => ({ BoardThreadOverlay: () => null }));
vi.mock('./RepoHealthBanner', () => ({ RepoHealthBanner: () => null }));

afterEach(() => vi.restoreAllMocks());

it('bricht den Merge auf dem Board nach der Worktree-Warnung ab', async () => {
  vi.spyOn(api, 'getProjects').mockResolvedValue([]);
  vi.spyOn(api, 'getTaskReleaseOptions').mockResolvedValue([]);
  vi.spyOn(api, 'getApplications').mockResolvedValue([]);
  vi.spyOn(api, 'getBurndownStats').mockResolvedValue({
    total_tasks: 1, completed_tasks: 0, open_tasks: 1, total_points: 1, completed_points: 0,
    remaining_points: 1, percent_done: 0, human_tasks: 0, ai_tasks: 1,
  });
  vi.spyOn(api, 'getTasks').mockResolvedValue([{
    id: 'task-1', task_key: 'TW-1', title: 'Test', description: '', status: 'APPROVED',
    priority: 'MEDIUM', category: 'FRONTEND_UI', required_skill: 'none', ui_phase: '',
    device_target: '', tags: [], story_points: 1, forgejo_pr_number: 12,
    created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
  }]);
  const merge = vi.spyOn(api, 'mergeTaskPullRequest').mockResolvedValue({
    success: false, message: 'Im Worktree ist 1 Datei noch nicht im Pull-Request.', worktree_confirmation: 'warning-1',
  });
  render(<MemoryRouter initialEntries={['/tasks']}><TasksPage /></MemoryRouter>);
  await screen.findByText('Test');
  fireEvent.drop(screen.getByText('ERLEDIGT'), { dataTransfer: { getData: () => 'task-1' } });
  fireEvent.click(await screen.findByRole('button', { name: 'PR mergen & schließen' }));
  await waitFor(() => expect(screen.getByText(/noch nicht im Pull-Request/)).toBeVisible());
  fireEvent.click(await screen.findByRole('button', { name: 'Abbrechen' }));
  await waitFor(() => expect(screen.queryByText(/noch nicht im Pull-Request/)).toBeNull());
  expect(merge).toHaveBeenCalledTimes(1);
});

it('zeigt den Worktree-Halt mit Freigabe und sendet nur die gewählte Aktion', async () => {
  const run: AutomationRun = {
    id: 'run-1', step: 'MERGE', state: 'HALTED', halt_code: 'WORKTREE_CHANGED',
    task_id: 'task-1', task_key: 'TW-1', task_title: 'Test', task_status: 'APPROVED',
    step_label: 'PR mergen', profile_id: '', only_profile: false, instruction: '',
    worktree_path: '', branch: '', base_branch: '', pr_url: '', triggered_by: 'po-test',
    created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
    halt_ref: 'halt-1', halt_reason: '2 Dateien sind noch nicht im Pull-Request.',
    halt_actions: [{ id: 'publish_update', label: 'Freigeben (PR aktualisieren)' }],
    steps: [], history: [],
  };
  vi.spyOn(api, 'getTaskAutomation').mockResolvedValue({
    can_start: false, block_reason: '', run,
  });
  const act = vi.spyOn(api, 'actOnAutomationRun').mockResolvedValue({
    ...run, state: 'ACTIVE',
  });
  render(<AutomationRunPanel task={{ id: 'task-1', status: 'APPROVED' }} />);
  expect(await screen.findByText(/noch nicht im Pull-Request/)).toBeVisible();
  expect(screen.queryByRole('button', { name: 'PR mergen' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Freigeben (PR aktualisieren)' }));
  await waitFor(() => expect(act).toHaveBeenCalledWith('run-1', 'publish_update', 'halt-1'));
});

it('fragt vor dem Merge nach und übernimmt die Bestätigung nur nach einem Klick', async () => {
  vi.spyOn(api, 'searchPromptLogs').mockResolvedValue({
    items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
  });
  vi.spyOn(api, 'getSuperpowersSkills').mockResolvedValue([]);
  vi.spyOn(api, 'getTaskWorktree').mockRejectedValue(new Error('Kein Worktree'));
  vi.spyOn(api, 'getTaskWorktreePreview').mockRejectedValue(new Error('Keine Vorschau'));
  vi.spyOn(api, 'getExecutionRuns').mockResolvedValue([]);
  vi.spyOn(api, 'getTaskFreshness').mockRejectedValue(new Error('Kein Abgleich'));
  vi.spyOn(api, 'getTaskMergeCheck').mockRejectedValue(new Error('Kein Merge-Check'));
  vi.spyOn(api, 'getTaskPullRequest').mockResolvedValue({
    exists: true, number: 12, url: '', state: 'open', merged: false, mergeable: true,
    ci_state: 'success', ci_description: '', message: '',
  });
  const merge = vi.spyOn(api, 'mergeTaskPullRequest')
    .mockResolvedValueOnce({ success: false, message: 'Worktree nicht prüfbar', worktree_confirmation: 'warning-1' })
    .mockResolvedValueOnce({ success: true, message: 'Gemergt' });
  render(
    <MemoryRouter>
      <ConfirmDialog />
      <AiAssistantModal visible taskId="task-1" taskTitle="Test" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByRole('button', { name: 'PR mergen & schließen' }));
  expect(await screen.findByText(/Worktree nicht prüfbar/)).toBeVisible();
  expect(merge).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'Trotzdem mergen' }));
  await waitFor(() => expect(merge).toHaveBeenLastCalledWith('task-1', false, { worktreeConfirmation: 'warning-1' }));
});

it('fragt vor dem Verwerfen des Worktrees nach und nennt, was verloren geht', async () => {
  vi.spyOn(api, 'searchPromptLogs').mockResolvedValue({
    items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
  });
  vi.spyOn(api, 'getSuperpowersSkills').mockResolvedValue([]);
  vi.spyOn(api, 'getTaskWorktree').mockResolvedValue({
    supported: true, exists: true, branch: 'ai/tw-1', base_branch: 'main', worktree_path: '', has_changes: true,
    changed_files: ['a.py', 'b.py'], diff_stat: '', diff: '', diff_truncated: false, message: '',
  });
  vi.spyOn(api, 'getTaskWorktreePreview').mockRejectedValue(new Error('Keine Vorschau'));
  vi.spyOn(api, 'getExecutionRuns').mockResolvedValue([]);
  vi.spyOn(api, 'getTaskFreshness').mockRejectedValue(new Error('Kein Abgleich'));
  vi.spyOn(api, 'getTaskMergeCheck').mockRejectedValue(new Error('Kein Merge-Check'));
  vi.spyOn(api, 'getTaskPullRequest').mockRejectedValue(new Error('Kein PR'));
  const discard = vi.spyOn(api, 'discardTaskWorktree').mockResolvedValue({ success: false, message: 'Test' });
  render(
    <MemoryRouter>
      <ConfirmDialog />
      <AiAssistantModal visible taskId="task-1" taskTitle="Test" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Verwerfen' }));
  expect(await screen.findByText(/2 geänderte Dateien.*nicht veröffentlichte Commits.*ignorierte Dateien/)).toBeVisible();
  expect(discard).not.toHaveBeenCalled();
  fireEvent.click(within(screen.getByRole('dialog', { name: 'Worktree verwerfen?' })).getByRole('button', { name: 'Abbrechen' }));
  await waitFor(() => expect(screen.queryByText(/ignorierte Dateien/)).toBeNull());
  expect(discard).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole('button', { name: 'Verwerfen' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Worktree verwerfen' }));
  await waitFor(() => expect(discard).toHaveBeenCalledExactlyOnceWith('task-1'));
});
