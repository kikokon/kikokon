import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { AutomationRun, AutomationTaskState, TaskOverlapState } from '../types';

const apiMock = vi.hoisted(() => ({
  getTaskAutomation: vi.fn(),
  startTaskAutomation: vi.fn(),
  actOnAutomationRun: vi.fn(),
  getTaskOverlap: vi.fn(),
  decideTaskOverlap: vi.fn(),
}));

const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
vi.mock('../context/SettingsContext', () => ({
  useSettings: () => ({
    settings: {
      ai_worker_profiles: [
        { id: 'worker-opus', name: 'Claude Opus', kind: 'CLI', enabled: true },
        { id: 'worker-gemini', name: 'Gemini CLI', kind: 'CLI', enabled: false },
      ],
    },
  }),
}));

vi.mock('./ReleaseRequiredDialog', () => ({
  ReleaseRequiredDialog: ({ target, onContinue, onCancel }: { target: { taskId?: string; assignBeforeRetry?: boolean }; onContinue: (id: string) => void; onCancel: () => void }) => (
    <div data-testid="release-dialog" data-task={target.taskId} data-assign={String(target.assignBeforeRetry)}>
      <button type="button" onClick={() => onContinue('rel-1')}>Zuordnen</button>
      <button type="button" onClick={onCancel}>Dialog schließen</button>
    </div>
  ),
}));

import { AutomationRunPanel } from './AutomationRunPanel';

const STEPS = [
  ['RELEASE_CHECK', 'Release prüfen'],
  ['OVERLAP', 'Überschneidung prüfen'],
  ['START', 'In Bearbeitung setzen'],
  ['IMPLEMENT', 'Umsetzung'],
  ['EVALUATE', 'Ergebnis prüfen'],
  ['SYNC', 'Mit dem Zielbranch abgleichen'],
  ['PUBLISH', 'Freigeben (Push und Pull-Request)'],
  ['CI_WAIT', 'CI abwarten'],
  ['MERGE', 'PR mergen (Entscheidung des PO)'],
];

function makeRun(step: string, overrides: Partial<AutomationRun> = {}): AutomationRun {
  const position = STEPS.findIndex(([id]) => id === step);
  const state = overrides.state ?? 'ACTIVE';
  return {
    id: 'run-1',
    task_id: 'task-1',
    task_key: 'TW-200',
    task_title: 'Filter reparieren',
    task_status: 'IN_PROGRESS',
    state,
    step,
    step_label: STEPS[position][1],
    steps: STEPS.map(([id, label], index) => ({
      id,
      label,
      status: index < position ? 'done' : index === position ? (state === 'HALTED' ? 'halted' : 'current') : 'open',
    })),
    halt_code: '',
    halt_reason: '',
    halt_actions: [],
    profile_id: 'worker-opus',
    only_profile: false,
    instruction: '',
    worktree_path: '',
    branch: '',
    base_branch: '',
    pr_url: '',
    history: [],
    triggered_by: 'morgan',
    created_at: '2026-12-07T21:00:00Z',
    updated_at: '2026-12-07T21:00:00Z',
    ...overrides,
  };
}

function renderPanel(props: Partial<Parameters<typeof AutomationRunPanel>[0]> = {}) {
  return render(
    <PrimeReactProvider>
      <AutomationRunPanel task={{ id: 'task-1', status: 'TODO' }} {...props} />
    </PrimeReactProvider>,
  );
}

describe('AutomationRunPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('entscheidet offene Überschneidungen im Halt einzeln und behält die übrigen im Dialog', async () => {
    apiMock.getTaskAutomation.mockResolvedValue({
      can_start: false,
      block_reason: '',
      run: makeRun('OVERLAP', {
        state: 'HALTED', halt_code: 'OVERLAP_DECISION', halt_reason: 'Überschneidung mit TW-217, TW-208',
      }),
    });
    const overlaps = ['TW-217', 'TW-208'].map((key) => ({
      task_id: key,
      task_key: key,
      title: key,
      status: 'IN_PROGRESS',
      release_version: null,
      files: ['app.py'],
      symbols: [],
      source: 'Worktree' as const,
    }));
    const overlapState: TaskOverlapState = {
      enabled: true,
      allow_parallel: true,
      surface: {
        status: 'DONE', files: ['app.py'], symbols: [], note: '', error: '', analyzed_at: null, run_id: null,
      },
      blockers: [],
      overlaps,
      merged_overlaps: [],
      unresolved_task_ids: ['TW-217', 'TW-208'],
      decision: {},
      needs_analysis: false,
      can_start: false,
    };
    const afterSequential = { ...overlapState, blockers: [overlaps[0]], unresolved_task_ids: ['TW-208'] };
    apiMock.getTaskOverlap.mockResolvedValue(overlapState);
    apiMock.decideTaskOverlap
      .mockResolvedValueOnce(afterSequential)
      .mockResolvedValueOnce({ ...afterSequential, unresolved_task_ids: [] });
    renderPanel();

    const first = within(await screen.findByRole('group', { name: 'TW-217' }));
    const second = within(screen.getByRole('group', { name: 'TW-208' }));
    expect(first.getByRole('button', { name: 'Zusammenlegen' })).toBeEnabled();
    expect(second.getByRole('button', { name: 'Zusammenlegen' })).toBeEnabled();
    fireEvent.click(first.getByRole('button', { name: 'Nacheinander umsetzen' }));

    expect(await first.findByText('nacheinander')).toBeInTheDocument();
    expect(first.queryByRole('button', { name: 'Nacheinander umsetzen' })).toBeNull();
    expect(apiMock.decideTaskOverlap).toHaveBeenNthCalledWith(1, 'task-1', 'SEQUENTIAL', ['TW-217'], '');

    fireEvent.click(second.getByRole('button', { name: 'Bewusst parallel…' }));
    const reason = 'Die Dateien werden an verschiedenen Stellen geändert.';
    fireEvent.change(screen.getByLabelText('Warum geht das parallel mit TW-208?'), { target: { value: reason } });
    fireEvent.click(screen.getByRole('button', { name: 'Begründung speichern' }));

    expect(await second.findByText('bewusst parallel')).toBeInTheDocument();
    expect(apiMock.decideTaskOverlap).toHaveBeenNthCalledWith(2, 'task-1', 'PARALLEL', ['TW-208'], reason);
    expect(apiMock.actOnAutomationRun).not.toHaveBeenCalled();
  });

  it('startet den Automatiklauf und zeigt danach die Schritte', async () => {
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: true, block_reason: '', run: null } satisfies AutomationTaskState);
    apiMock.startTaskAutomation.mockResolvedValue(makeRun('RELEASE_CHECK'));
    renderPanel();

    const startButton = await screen.findByRole('button', { name: 'Automatiklauf starten' });
    expect(screen.getByText(/hält vor „PR mergen“/)).toBeInTheDocument();
    fireEvent.click(startButton);

    await waitFor(() => expect(apiMock.startTaskAutomation).toHaveBeenCalledWith('task-1', { profile_id: '', only_profile: false }));
    expect(await screen.findByText('läuft')).toBeInTheDocument();
    expect(screen.getByRole('list', { name: 'Schritte des Automatiklaufs' }).children).toHaveLength(9);
    expect(screen.queryByRole('button', { name: 'Automatiklauf starten' })).not.toBeInTheDocument();
  });

  it('nennt den Grund, wenn kein Automatiklauf starten kann', async () => {
    apiMock.getTaskAutomation.mockResolvedValue({
      can_start: false,
      block_reason: 'Der Automatiklauf startet aus „To Do“ oder „In Bearbeitung“.',
      run: null,
    });
    renderPanel({ task: { id: 'task-1', status: 'REVIEW' } });

    expect(await screen.findByTestId('automation-block-reason')).toHaveTextContent('To Do');
    expect(screen.getByRole('button', { name: 'Automatiklauf starten' })).toBeDisabled();
  });

  it('zeigt bei einem Halt den Grund und führt die gewählte Aktion aus', async () => {
    const halted = makeRun('EVALUATE', {
      state: 'HALTED',
      halt_code: 'NO_TEST_EVIDENCE',
      halt_reason: 'Die KI hat kein Testergebnis gemeldet.',
      halt_actions: [
        { id: 'retry_run', label: 'Umsetzung erneut starten' },
        { id: 'continue_without_tests', label: 'Ohne Testnachweis fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    apiMock.actOnAutomationRun.mockResolvedValue(makeRun('SYNC'));
    const onTaskChanged = vi.fn();
    renderPanel({ onTaskChanged });

    expect(await screen.findByText('Die KI hat kein Testergebnis gemeldet.')).toBeInTheDocument();
    expect(screen.getByText('hält an')).toBeInTheDocument();
    expect(onTaskChanged).not.toHaveBeenCalled(); // das erste Laden ist keine Änderung
    fireEvent.click(screen.getByRole('button', { name: 'Ohne Testnachweis fortsetzen' }));

    await waitFor(() => expect(apiMock.actOnAutomationRun).toHaveBeenCalledWith('run-1', 'continue_without_tests'));
    expect(await screen.findByText('läuft')).toBeInTheDocument();
    await waitFor(() => expect(onTaskChanged).toHaveBeenCalledTimes(1));
  });

  it('ordnet beim Halt „Release fehlt“ das Release im Dialog zu und setzt den Lauf fort', async () => {
    const halted = makeRun('RELEASE_CHECK', {
      state: 'HALTED',
      task_status: 'TODO',
      halt_code: 'RELEASE_REQUIRED',
      halt_reason: 'Bitte dem Task einen Release im Status „Geplant“ oder „Bereit für Release“ zuordnen.',
      halt_actions: [
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    apiMock.actOnAutomationRun.mockResolvedValue(makeRun('OVERLAP', { task_status: 'TODO' }));
    renderPanel();

    const assign = await screen.findByRole('button', { name: 'Release zuordnen und fortsetzen' });
    expect(screen.queryByTestId('release-dialog')).not.toBeInTheDocument();
    fireEvent.click(assign);
    const dialog = screen.getByTestId('release-dialog');
    expect(dialog).toHaveAttribute('data-task', 'task-1');
    expect(dialog).toHaveAttribute('data-assign', 'true'); // der Dialog speichert das Release am Task

    fireEvent.click(screen.getByRole('button', { name: 'Dialog schließen' }));
    expect(screen.queryByTestId('release-dialog')).not.toBeInTheDocument();
    expect(apiMock.actOnAutomationRun).not.toHaveBeenCalled(); // Abbrechen setzt nichts fort

    fireEvent.click(screen.getByRole('button', { name: 'Release zuordnen und fortsetzen' }));
    fireEvent.click(screen.getByRole('button', { name: 'Zuordnen' }));
    await waitFor(() => expect(apiMock.actOnAutomationRun).toHaveBeenCalledWith('run-1', 'resume'));
    expect(await screen.findByText('läuft')).toBeInTheDocument();
    expect(screen.queryByTestId('release-dialog')).not.toBeInTheDocument();
  });

  it('zeigt die Release-Sperre am Merge-Halt und bietet die erneute Prüfung an', async () => {
    const halted = makeRun('MERGE', {
      state: 'HALTED',
      task_status: 'APPROVED',
      halt_code: 'MERGE_READY',
      halt_reason: 'Merge gesperrt. Nur das aktive Release 0.9 kann zum Merge freigegeben werden. '
        + 'Prüfe im Releaseplan die Reihenfolge und den Status der Releases.',
      halt_actions: [
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    renderPanel();

    expect(await screen.findByText(/Nur das aktive Release 0\.9.*Releaseplan die Reihenfolge/)).toBeVisible();
    expect(screen.getByRole('button', { name: 'Erneut prüfen und fortsetzen' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: 'PR mergen' })).not.toBeInTheDocument();
  });

  it.each(['DONE', 'HALTED'] as const)('sendet merge nach Bestätigung und zeigt den Zustand %s', async (state) => {
    const halted = makeRun('MERGE', {
      state: 'HALTED',
      task_status: 'APPROVED',
      halt_code: 'MERGE_READY',
      halt_reason: 'PR #12 ist freigegeben. Die CI-Prüfung ist grün.',
      halt_actions: [
        { id: 'merge', label: 'PR mergen' },
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
      pr_number: 12,
      pr_url: 'http://forgejo.test/pulls/12',
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    apiMock.actOnAutomationRun.mockResolvedValue(state === 'DONE'
      ? makeRun('MERGE', { state, task_status: 'REVIEW' })
      : { ...halted, halt_code: 'MERGE_BLOCKED', halt_reason: 'Merge gesperrt: Die CI-Prüfung läuft noch.' });
    const onOpenPullRequest = vi.fn();
    renderPanel({ task: { id: 'task-1', status: 'APPROVED' }, onOpenPullRequest });

    fireEvent.click(await screen.findByRole('button', { name: 'PR-Details öffnen' }));
    expect(onOpenPullRequest).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('link', { name: /Pull-Request #12/ })).toHaveAttribute('href', 'http://forgejo.test/pulls/12');

    fireEvent.click(screen.getByRole('button', { name: 'PR mergen' }));
    const dialog = await screen.findByRole('dialog', { name: 'Pull-Request mergen' });
    expect(apiMock.actOnAutomationRun).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Jetzt mergen' }));

    await waitFor(() => expect(apiMock.actOnAutomationRun).toHaveBeenCalledWith('run-1', 'merge'));
    expect(await screen.findByText(state === 'DONE' ? 'abgeschlossen' : /Merge gesperrt/)).toBeInTheDocument();
  });

  it('bietet nach einem beendeten Lauf einen neuen an und bricht einen laufenden ab', async () => {
    const cancelled = makeRun('IMPLEMENT', { state: 'CANCELLED' });
    apiMock.getTaskAutomation
      .mockResolvedValueOnce({ can_start: false, block_reason: '', run: makeRun('IMPLEMENT') })
      .mockResolvedValue({ can_start: true, block_reason: '', run: cancelled });
    apiMock.actOnAutomationRun.mockResolvedValue(cancelled);
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Automatiklauf abbrechen' }));
    await waitFor(() => expect(apiMock.actOnAutomationRun).toHaveBeenCalledWith('run-1', 'cancel'));
    expect(await screen.findByText('abgebrochen')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Neuen Automatiklauf starten' })).toBeEnabled());
  });

  it('zeigt im Halt CI_FAILED Commit, Zeitpunkt, Vergleich, Job und klickbaren Link zum Lauf', async () => {
    const halted = makeRun('CI_WAIT', {
      state: 'HALTED',
      halt_code: 'CI_FAILED',
      halt_reason:
        'Die CI-Prüfung von PR #12 ist fehlgeschlagen (Job: CI / backend-tests).\n' +
        'Stand: 1a2b3c4 (20.12.2026 15:02) – gleicher Stand wie beim letzten Fehler\n' +
        'Lauf: http://forgejo.test/team/tw/actions/runs/50/jobs/1',
      halt_actions: [
        { id: 'retry_run', label: 'Umsetzung wiederholen' },
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
      ci_failure: {
        sha: '1a2b3c4d11111111111111111111111111111111',
        sha7: '1a2b3c4',
        checked_at: '2026-12-20T14:02:00Z',
        failed_job: 'CI / backend-tests',
        failed_jobs: ['CI / backend-tests'],
        run_url: 'http://forgejo.test/team/tw/actions/runs/50/jobs/1',
        previous_sha: '1a2b3c4d11111111111111111111111111111111',
        previous_sha7: '1a2b3c4',
        same_as_last_failure: true,
        stand_label: 'gleicher Stand wie beim letzten Fehler',
      },
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    renderPanel();

    const details = await screen.findByTestId('ci-status-details');
    expect(within(details).getByText('1a2b3c4')).toBeVisible();
    expect(within(details).getByText('20.12.2026 15:02')).toBeVisible();
    expect(within(details).getByText('gleicher Stand wie beim letzten Fehler')).toBeVisible();
    expect(within(details).getByText('CI / backend-tests')).toBeVisible();
    expect(within(details).getByRole('link', { name: /CI-Lauf öffnen/ })).toHaveAttribute(
      'href',
      'http://forgejo.test/team/tw/actions/runs/50/jobs/1',
    );
  });

  it('zeigt im Halt CI_FAILED ohne Link-URL keinen kaputten Lauf-Link', async () => {
    const halted = makeRun('CI_WAIT', {
      state: 'HALTED',
      halt_code: 'CI_FAILED',
      halt_reason: 'Die CI-Prüfung von PR #12 ist fehlgeschlagen (Job: CI / lint).\nStand: 9f8e7d6 – neuer Stand',
      halt_actions: [{ id: 'cancel', label: 'Automatiklauf abbrechen' }],
      ci_failure: {
        sha: '9f8e7d6c22222222222222222222222222222222',
        sha7: '9f8e7d6',
        checked_at: '2026-12-20T14:20:00Z',
        failed_job: 'CI / lint',
        failed_jobs: ['CI / lint'],
        run_url: '',
        previous_sha: '1a2b3c4d11111111111111111111111111111111',
        previous_sha7: '1a2b3c4',
        same_as_last_failure: false,
        stand_label: 'neuer Stand',
      },
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    renderPanel();

    const details = await screen.findByTestId('ci-status-details');
    expect(within(details).getByText('9f8e7d6')).toBeVisible();
    expect(within(details).getByText('neuer Stand')).toBeVisible();
    expect(within(details).getByText('CI / lint')).toBeVisible();
    expect(within(details).queryByRole('link', { name: /CI-Lauf öffnen/ })).not.toBeInTheDocument();
  });

  it('zeigt im Halt CI_FAILED die gitleaks-Funde maskiert und bietet das Zusammenfassen an (TW-514)', async () => {
    const halted = makeRun('CI_WAIT', {
      state: 'HALTED',
      halt_code: 'CI_FAILED',
      halt_reason: 'Die CI-Prüfung von PR #12 ist fehlgeschlagen (Job: CI / Secret-Scan).',
      halt_actions: [
        { id: 'squash_history', label: 'Commits des Tasks zusammenfassen und neu pushen' },
        { id: 'retry_run', label: 'Erneut prüfen und nachbessern' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
      ci_failure: {
        sha: 'c'.repeat(40),
        sha7: 'ccccccc',
        checked_at: '2026-12-24T09:00:00Z',
        failed_job: 'CI / Secret-Scan',
        failed_jobs: ['CI / Secret-Scan'],
        run_url: 'http://forgejo.test/team/tw/actions/runs/41/jobs/2',
        previous_sha: '',
        previous_sha7: '',
        same_as_last_failure: null,
        stand_label: '',
        log_excerpt: {
          kind: 'secret_scan',
          job: 'CI / Secret-Scan',
          secret_findings: [
            {
              commit: '1a2b3c4d' + 'a'.repeat(32),
              commit7: '1a2b3c4',
              file: 'backend/apps/tasks/tests_login.py',
              line: 42,
              rule: 'generic-api-key',
              value: '***',
            },
          ],
          audit_findings: [],
          lines: [],
          history_only: true,
          error: '',
        },
      },
    });
    const active = makeRun('PUBLISH', { state: 'ACTIVE', halt_code: '', halt_reason: '', halt_actions: [] });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    apiMock.actOnAutomationRun.mockResolvedValue(active);
    renderPanel();

    const excerpt = await screen.findByTestId('ci-log-excerpt');
    expect(within(excerpt).getByText('backend/apps/tasks/tests_login.py:42')).toBeVisible();
    expect(within(excerpt).getByText(/generic-api-key/)).toBeVisible();
    expect(within(excerpt).getByText('1a2b3c4')).toBeVisible();
    expect(within(excerpt).getByText('***')).toBeVisible();
    expect(within(excerpt).getByText(/noch in einem früheren Commit/)).toBeVisible();

    fireEvent.click(screen.getByRole('button', { name: 'Commits des Tasks zusammenfassen und neu pushen' }));
    await waitFor(() => expect(apiMock.actOnAutomationRun).toHaveBeenCalledWith('run-1', 'squash_history'));
  });

  it('zeigt im Halt CI_FAILED Paket, Version und CVE aus dem Audit-Log', async () => {
    const halted = makeRun('CI_WAIT', {
      state: 'HALTED',
      halt_code: 'CI_FAILED',
      halt_reason: 'Die CI-Prüfung von PR #12 ist fehlgeschlagen (Job: CI / Audit).',
      halt_actions: [{ id: 'cancel', label: 'Automatiklauf abbrechen' }],
      ci_failure: {
        sha: 'c'.repeat(40), sha7: 'ccccccc', checked_at: '', failed_job: 'CI / Audit', failed_jobs: ['CI / Audit'],
        run_url: '', previous_sha: '', previous_sha7: '', same_as_last_failure: null, stand_label: '',
        log_excerpt: {
          kind: 'audit', job: 'CI / Audit', secret_findings: [], lines: [], history_only: null, error: '',
          audit_findings: [
            { ecosystem: 'pip', package: 'django', version: '5.2.1', severity: 'HIGH', ids: ['CVE-2026-12345'], fix: '5.2.9' },
          ],
        },
      },
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    renderPanel();

    const audit = await screen.findByTestId('audit-findings');
    expect(within(audit).getByText('django 5.2.1')).toBeVisible();
    expect(within(audit).getByText('CVE-2026-12345')).toBeVisible();
    expect(within(audit).getByText(/Fix: 5.2.9/)).toBeVisible();
  });

  it('zeigt im Halt SECRET_FOUND die Funde des Vorab-Scans als Warnung', async () => {
    const halted = makeRun('PUBLISH', {
      state: 'HALTED',
      halt_code: 'SECRET_FOUND',
      halt_reason: 'Vorab-Secret-Scan vor dem Push: mögliche Zugangsdaten im aktuellen Stand. Nichts gepusht.\n- x',
      halt_actions: [{ id: 'retry_run', label: 'Erneut prüfen und nachbessern' }],
      secret_scan: {
        state: 'current',
        findings: [{ commit: 'b'.repeat(40), commit7: 'bbbbbbb', file: 'a.env', line: 2, rule: 'test-rule', value: '***' }],
      },
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    renderPanel();

    expect(await screen.findByRole('alert')).toHaveTextContent('Nichts gepusht.');
    const findings = screen.getByTestId('secret-findings');
    expect(within(findings).getByText('a.env:2')).toBeVisible();
    expect(screen.getByText(/Testwerte zur Laufzeit zusammensetzen/)).toBeVisible();
  });

  it('bietet im Halt CI_FAILED die Aktion „CI neu starten“ an und sendet restart_ci', async () => {
    const halted = makeRun('CI_WAIT', {
      state: 'HALTED',
      halt_code: 'CI_FAILED',
      halt_reason: 'Die CI-Prüfung von PR #12 ist fehlgeschlagen (Job: CI / frontend-tests).',
      halt_actions: [
        { id: 'restart_ci', label: 'CI neu starten' },
        { id: 'retry_run', label: 'Umsetzung erneut starten' },
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
    });
    const active = makeRun('CI_WAIT', { state: 'ACTIVE', halt_code: '', halt_reason: '', halt_actions: [] });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    apiMock.actOnAutomationRun.mockResolvedValue(active);

    renderPanel();

    const restartBtn = await screen.findByRole('button', { name: 'CI neu starten' });
    fireEvent.click(restartBtn);

    await waitFor(() => expect(apiMock.actOnAutomationRun).toHaveBeenCalledWith('run-1', 'restart_ci'));
  });

  it('zeigt bei Merge-Antwort MERGE_BLOCKED einen Fehler-Toast mit dem Grund und hebt den Halt hervor', async () => {
    const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const halted = makeRun('MERGE', {
      state: 'HALTED',
      task_status: 'APPROVED',
      halt_code: 'MERGE_READY',
      halt_reason: 'PR #542 ist freigegeben. Die CI-Prüfung ist grün.',
      halt_actions: [
        { id: 'merge', label: 'PR mergen' },
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
      pr_number: 542,
      pr_url: 'http://forgejo.test/pulls/542',
    });
    const blockedReason = 'Merge gesperrt: Bitte den aktuellen Pull-Request-Stand in KIKokon freigeben.';
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    apiMock.actOnAutomationRun.mockResolvedValue({
      ...halted,
      halt_code: 'MERGE_BLOCKED',
      halt_reason: blockedReason,
    });

    renderPanel({ task: { id: 'task-1', status: 'APPROVED' } });

    fireEvent.click(await screen.findByRole('button', { name: 'PR mergen' }));
    const dialog = await screen.findByRole('dialog', { name: 'Pull-Request mergen' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Jetzt mergen' }));

    await waitFor(() => expect(notifyMock.error).toHaveBeenCalledWith(blockedReason));
    expect(alertSpy).not.toHaveBeenCalled();
    const alertBox = await screen.findByRole('alert');
    expect(alertBox).toHaveTextContent(blockedReason);
    alertSpy.mockRestore();
  });

  it('zeigt im Halt APPROVAL_STALE beide sha7-Stände und sendet approve_current_head ohne PR mergen', async () => {
    const halted = makeRun('MERGE', {
      state: 'HALTED',
      task_status: 'APPROVED',
      halt_code: 'APPROVAL_STALE',
      halt_reason: 'PR #542: Freigabe gilt für 5da89c8, aktueller PR-Stand ist da8876c. Die CI-Prüfung ist grün.',
      halt_actions: [
        { id: 'approve_current_head', label: 'Aktuellen Stand freigeben' },
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
      pr_number: 542,
      pr_url: 'http://forgejo.test/pulls/542',
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: halted });
    apiMock.actOnAutomationRun.mockResolvedValue(makeRun('MERGE', { state: 'ACTIVE' }));

    renderPanel({ task: { id: 'task-1', status: 'APPROVED' } });

    expect(await screen.findByText(/Freigabe gilt für 5da89c8, aktueller PR-Stand ist da8876c/)).toBeVisible();
    expect(screen.queryByRole('button', { name: 'PR mergen' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Aktuellen Stand freigeben' }));

    await waitFor(() => expect(apiMock.actOnAutomationRun).toHaveBeenCalledWith('run-1', 'approve_current_head'));
    expect(notifyMock.error).not.toHaveBeenCalled();
  });

  it('zeigt beim Abbrechen eines MERGE_BLOCKED-Laufs keinen Fehler-Toast', async () => {
    const blocked = makeRun('MERGE', {
      state: 'HALTED',
      task_status: 'APPROVED',
      halt_code: 'MERGE_BLOCKED',
      halt_reason: 'Merge gesperrt: Bitte den aktuellen Pull-Request-Stand in KIKokon freigeben.',
      halt_actions: [
        { id: 'merge', label: 'PR mergen' },
        { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
        { id: 'cancel', label: 'Automatiklauf abbrechen' },
      ],
    });
    apiMock.getTaskAutomation.mockResolvedValue({ can_start: false, block_reason: '', run: blocked });
    apiMock.actOnAutomationRun.mockResolvedValue({ ...blocked, state: 'CANCELLED', halt_actions: [] });

    renderPanel({ task: { id: 'task-1', status: 'APPROVED' } });

    fireEvent.click(await screen.findByRole('button', { name: 'Automatiklauf abbrechen' }));
    await waitFor(() => expect(apiMock.actOnAutomationRun).toHaveBeenCalledWith('run-1', 'cancel'));
    expect(notifyMock.error).not.toHaveBeenCalled();
  });
});
