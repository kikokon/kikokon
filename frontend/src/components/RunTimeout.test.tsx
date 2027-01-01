import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const settingsState = vi.hoisted(() => ({
  settings: {
    automation_run_timeout_minutes: 60,
    max_context_tokens: 60000,
    cost_per_1k_tokens_eur: 0.012,
    ai_worker_profiles: [],
    ai_worker_routes: {},
  } as Record<string, any>,
}));

const apiMock = vi.hoisted(() => ({
  searchPromptLogs: vi.fn(),
  getSuperpowersSkills: vi.fn(),
  getTaskWorktree: vi.fn(),
  getTaskWorktreePreview: vi.fn(),
  getExecutionRuns: vi.fn(),
  getExecutionRun: vi.fn(),
  getTaskFreshness: vi.fn(),
  getTaskMergeCheck: vi.fn(),
  getTaskPullRequest: vi.fn(),
  executeWorkerCli: vi.fn(),
  getTask: vi.fn(),
  getTasks: vi.fn(),
  getTaskLinks: vi.fn(),
  getProjects: vi.fn(),
  getApplications: vi.fn(),
  getProjectReleases: vi.fn(),
  getThreads: vi.fn(),
  getTaskAutomation: vi.fn(),
  getIncidents: vi.fn(),
  getPromptLogs: vi.fn(),
  getSettings: vi.fn(),
  getRoleProfiles: vi.fn(),
  getOperatingProfile: vi.fn(),
  getWorkerAdapters: vi.fn(),
  getWorkerStatus: vi.fn(),
  getNotificationStatus: vi.fn(),
  getTaskDelivery: vi.fn(),
}));

const notifyMock = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  info: vi.fn(),
  warn: vi.fn(),
}));

vi.mock('../api/client', () => ({
  api: new Proxy(apiMock as Record<string, unknown>, {
    get: (known, name: string) => known[name] ?? vi.fn().mockResolvedValue([]),
  }),
}));
vi.mock('../context/SettingsContext', () => ({
  useSettings: () => ({
    settings: settingsState.settings,
    reloadSettings: vi.fn(),
  }),
}));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/UserContext', () => ({
  useUser: () => ({ currentUser: { username: 'po-test', display_name: 'PO', role: 'ADMIN' } }),
}));
vi.mock('../context/ProjectContext', () => ({
  useActiveProject: () => ({ activeProjectId: 'p-1', projects: [] }),
}));
vi.mock('./CommentStream', () => ({ CommentStream: () => null }));
vi.mock('./AttachmentPanel', () => ({ AttachmentPanel: () => null }));
vi.mock('./ThreadDialog', () => ({ ThreadDialog: () => null }));
vi.mock('./DuplicateTaskDialog', () => ({ DuplicateTaskDialog: () => null }));
vi.mock('./RunIncidentNotice', () => ({
  RunIncidentNotice: () => null,
  TaskIncidentNotices: () => null,
}));

import { AiAssistantModal } from './AiAssistantModal';
import { AgentRunLogModal } from './AgentRunLogModal';
import { TaskDialog } from './TaskDialog';
import { AiStudioPage } from '../pages/AiStudioPage';
import { SettingsPage } from '../pages/SettingsPage';

describe('TW-709: Zeitlimit im Dialog, in Einstellungen, am Task und in KI-Läufe', () => {
  beforeEach(() => {
    settingsState.settings = {
      automation_run_timeout_minutes: 60,
      max_context_tokens: 60000,
      cost_per_1k_tokens_eur: 0.012,
      ai_worker_profiles: [],
      ai_worker_routes: {},
    };
    apiMock.searchPromptLogs.mockResolvedValue({
      items: [], total: 0, limit: 20, offset: 0, available_models: [], available_purposes: [],
    });
    apiMock.getSuperpowersSkills.mockResolvedValue([]);
    apiMock.getTaskWorktree.mockRejectedValue(new Error('Kein Worktree'));
    apiMock.getTaskWorktreePreview.mockRejectedValue(new Error('Keine Vorschau'));
    apiMock.getExecutionRuns.mockResolvedValue([]);
    apiMock.getTaskFreshness.mockRejectedValue(new Error('Kein Abgleich'));
    apiMock.getTaskMergeCheck.mockRejectedValue(new Error('Kein Merge-Check'));
    apiMock.getTaskPullRequest.mockRejectedValue(new Error('Kein PR'));
    apiMock.getTasks.mockResolvedValue([]);
    apiMock.getTaskLinks.mockResolvedValue([]);
    apiMock.getProjects.mockResolvedValue([{ id: 'p-1', name: 'Projekt' }]);
    apiMock.getApplications.mockResolvedValue([]);
    apiMock.getProjectReleases.mockResolvedValue([]);
    apiMock.getThreads.mockResolvedValue([]);
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: true, block_reason: '', run: null, parallel_runs: [] });
    apiMock.getIncidents.mockResolvedValue({ items: [], total: 0 });
    apiMock.getPromptLogs.mockResolvedValue([]);
    apiMock.getTaskDelivery.mockRejectedValue(new Error('Keine Auslieferung'));
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it('zeigt im Dialog das geltende Zeitlimit an und schickt kein festes Limit bei der Umsetzung, aber 900 s bei der Schärfung', async () => {
    apiMock.getTaskFreshness.mockResolvedValue({
      stale: true,
      since_commit: 'abcdef1234567',
      changed_files: ['backend/app.py'],
    });
    apiMock.executeWorkerCli.mockResolvedValue({
      success: false, cli: 'agy', model: '', output: '', duration_ms: 0, error: 'Stopp im Test',
    });

    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="Langes Feature" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    const limitRow = await screen.findByTestId('ai-timeout-limit');
    expect(limitRow.textContent).toContain('60 Min.');

    fireEvent.click(screen.getByRole('button', { name: 'KI-Umsetzung starten' }));
    await waitFor(() => expect(apiMock.executeWorkerCli).toHaveBeenCalledTimes(1));
    const implPayload = apiMock.executeWorkerCli.mock.calls[0][0];
    expect(implPayload.timeout_sec).toBeUndefined();

    // Nachschärfung behält ihr eigenes Limit (900 s)
    fireEvent.click(await screen.findByRole('button', { name: 'Mit KI nachschärfen' }));
    await waitFor(() => expect(apiMock.executeWorkerCli).toHaveBeenCalledTimes(2));
    expect(apiMock.executeWorkerCli.mock.calls[1][0].timeout_sec).toBe(900);
  });

  it('zeigt im Dialog eine klare Zeitlimit-Meldung mit und ohne Änderungen im Worktree', async () => {
    const withChangesMsg =
      'Zeitlimit von 60 Minuten erreicht. Der Stand im Worktree bleibt erhalten. Ergebnis vorhanden – Ergebnis prüfen, dann fortsetzen oder freigeben.';
    apiMock.getExecutionRuns.mockResolvedValueOnce([
      {
        id: 'run-to-1',
        title: 'Umsetzung',
        model_name: 'claude',
        skill_used: 'test-driven-development',
        status: 'WARNING',
        cli_outcome: 'ZEITLIMIT',
        worktree_has_changes: true,
        summary: withChangesMsg,
        steps: [],
        total_duration_ms: 3600000,
        created_at: '2026-12-28T10:00:00Z',
      },
    ]);

    const { unmount } = render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t1" taskTitle="Feature" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    const notice1 = await screen.findByTestId('timeout-notice');
    expect(notice1.textContent).toContain('Zeitlimit von 60 Minuten erreicht. Der Stand im Worktree bleibt erhalten.');
    expect(notice1.textContent).toContain('Ergebnis prüfen');
    unmount();

    const noChangesMsg =
      'Zeitlimit von 60 Minuten erreicht. Der Lauf hat keine Änderungen im Worktree hinterlassen. Ergebnis prüfen, dann fortsetzen oder das Zeitlimit in den Einstellungen anpassen.';
    apiMock.getExecutionRuns.mockResolvedValueOnce([
      {
        id: 'run-to-2',
        title: 'Umsetzung',
        model_name: 'claude',
        skill_used: 'test-driven-development',
        status: 'FAILED',
        cli_outcome: 'ZEITLIMIT',
        worktree_has_changes: false,
        summary: noChangesMsg,
        steps: [],
        total_duration_ms: 3600000,
        created_at: '2026-12-28T11:00:00Z',
      },
    ]);

    render(
      <MemoryRouter>
        <AiAssistantModal visible taskId="t2" taskTitle="Feature 2" onHide={vi.fn()} onSnippetAppended={vi.fn()} />
      </MemoryRouter>,
    );

    const notice2 = await screen.findByTestId('timeout-notice');
    expect(notice2.textContent).toContain('Zeitlimit von 60 Minuten erreicht');
    expect(notice2.textContent).toContain('keine Änderungen');
  });

  it('zeigt die Zeitlimit-Meldung am Task-Dialog mit und ohne Änderungen an', async () => {
    const taskWithTimeout = {
      id: 't-709',
      task_key: 'TW-709',
      title: 'Zeitlimit',
      description: '',
      status: 'IN_PROGRESS',
      priority: 'MEDIUM',
      category: 'BACKEND_SERVICE',
      required_skill: 'none',
      tags: [],
      story_points: 2,
      has_active_ai_run: false,
      has_ai_result: true,
      last_run_notice: {
        status: 'WARNING',
        cli_outcome: 'ZEITLIMIT',
        worktree_has_changes: true,
        timeout_minutes: 60,
        message:
          'Zeitlimit von 60 Minuten erreicht. Der Stand im Worktree bleibt erhalten. Ergebnis vorhanden – Ergebnis prüfen, dann fortsetzen oder freigeben.',
      },
    } as any;

    const { unmount } = render(
      <TaskDialog visible onHide={vi.fn()} onSave={vi.fn()} task={taskWithTimeout} />,
    );
    const box = await screen.findByTestId('task-timeout-notice');
    expect(box.textContent).toContain('Zeitlimit von 60 Minuten erreicht. Der Stand im Worktree bleibt erhalten.');
    unmount();

    const taskNoChanges = {
      ...taskWithTimeout,
      id: 't-710',
      has_ai_result: false,
      last_run_notice: {
        status: 'FAILED',
        cli_outcome: 'ZEITLIMIT',
        worktree_has_changes: false,
        timeout_minutes: 60,
        message: 'Zeitlimit von 60 Minuten erreicht. Der Lauf hat keine Änderungen im Worktree hinterlassen.',
      },
    };
    render(<TaskDialog visible onHide={vi.fn()} onSave={vi.fn()} task={taskNoChanges} />);
    const box2 = await screen.findByTestId('task-timeout-notice');
    expect(box2.textContent).toContain('keine Änderungen');
  });

  it('zeigt die Zeitlimit-Meldung im Runlog-Modal und in der Ansicht KI-Läufe an', async () => {
    const timeoutRun = {
      id: 'run-ki-1',
      task_id: 't1',
      title: 'Umsetzung TW-709',
      model_name: 'claude',
      skill_used: 'test-driven-development',
      status: 'WARNING',
      cli_outcome: 'ZEITLIMIT',
      worktree_has_changes: true,
      summary:
        'Zeitlimit von 60 Minuten erreicht. Der Stand im Worktree bleibt erhalten. Ergebnis vorhanden – Ergebnis prüfen, dann fortsetzen oder freigeben.',
      steps: [],
      total_duration_ms: 3600000,
      total_tokens: 0,
      created_at: '2026-12-28T10:00:00Z',
    };
    apiMock.getExecutionRuns.mockResolvedValue([timeoutRun]);

    const { unmount } = render(<AgentRunLogModal visible onHide={vi.fn()} taskId="t1" />);
    const modalNotice = await screen.findByTestId('run-timeout-notice');
    expect(modalNotice.textContent).toContain('Zeitlimit von 60 Minuten erreicht. Der Stand im Worktree bleibt erhalten.');
    unmount();

    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/ai']}>
          <AiStudioPage />
        </MemoryRouter>
      </PrimeReactProvider>,
    );
    expect(await screen.findByText('Zeitlimit erreicht')).toBeInTheDocument();
    expect(screen.getByText(/Zeitlimit von 60 Minuten erreicht\. Der Stand im Worktree bleibt erhalten\./)).toBeInTheDocument();
  });

  it('beschreibt in den Einstellungen, dass das Zeitlimit für Automatikläufe und Läufe aus dem Dialog gilt', async () => {
    apiMock.getSettings.mockResolvedValue({
      ...settingsState.settings,
      automation_run_timeout_minutes: 60,
    });
    apiMock.getRoleProfiles.mockResolvedValue([]);
    apiMock.getOperatingProfile.mockResolvedValue({
      profile: 'SELF_HOSTED', label: 'Self-Hosted', capabilities: {},
    });
    apiMock.getWorkerAdapters.mockResolvedValue([]);
    apiMock.getWorkerStatus.mockResolvedValue({ is_awake: false });
    apiMock.getNotificationStatus.mockResolvedValue({ enabled: false });

    render(
      <PrimeReactProvider>
        <MemoryRouter initialEntries={['/settings/anwendung/automatik']}>
          <SettingsPage />
        </MemoryRouter>
      </PrimeReactProvider>,
    );

    const input = await screen.findByLabelText(/Zeitlimit.*Umsetzung|KI-Umsetzung: Zeitlimit/i);
    expect(input).toBeTruthy();
    const fieldBlock = input.closest('div')?.parentElement;
    expect(fieldBlock?.textContent).toMatch(/Automatikläufe/);
    expect(fieldBlock?.textContent).toMatch(/Dialog/);
  });
});
