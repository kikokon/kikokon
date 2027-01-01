import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { PrimeReactProvider } from 'primereact/api';
import type { ReleaseAutomationRun, ReleaseAutomationStatus } from '../types';

const apiMock = vi.hoisted(() => ({
  getReleaseAutomation: vi.fn(),
  startReleaseAutomation: vi.fn(),
  pauseReleaseAutomation: vi.fn(),
  actOnReleaseAutomation: vi.fn(),
}));
const notifyMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warn: vi.fn() }));

vi.mock('../api/client', () => ({ api: apiMock }));
vi.mock('../context/ToastContext', () => ({ useNotify: () => notifyMock }));
// Rückfragen und Merge-Entscheidungen kommen aus dem bestehenden Task-Automatiklauf
vi.mock('./AutomationRunPanel', () => ({
  AutomationRunPanel: ({ task }: { task: { id: string } }) => <div data-testid="task-automation-panel">Task-Lauf {task.id}</div>,
}));

import { ReleaseAutomationPanel } from './ReleaseAutomationPanel';

const STATUS: ReleaseAutomationStatus = {
  release_id: 'r1',
  version: '2.0.0',
  project_id: 'p1',
  application_id: null,
  can_start: true,
  block_reason: '',
  default_profile: { id: 'worker-opus', name: 'Claude Opus' },
  available_profiles: [
    { id: 'worker-opus', name: 'Claude Opus', adapter: 'claude', model: '' },
    { id: 'worker-codex', name: 'Codex CLI', adapter: 'codex', model: '' },
  ],
  tasks: [
    { task_id: 't1', task_key: 'TW-1', title: 'Endpunkt', status: 'DONE', release_position: 1, waiting_for: [], state: 'done' },
    { task_id: 't2', task_key: 'TW-2', title: 'Maske', status: 'TODO', release_position: 2, waiting_for: [], state: 'next' },
    { task_id: 't3', task_key: 'TW-3', title: 'Bericht', status: 'TODO', release_position: 3, waiting_for: ['TW-2'], state: 'waiting' },
  ],
  checkpoints: ['Test-Bereitstellung und Prod-Promotion löst der Lauf nie aus.'],
  run: null,
};

function makeRun(overrides: Partial<ReleaseAutomationRun> = {}): ReleaseAutomationRun {
  return {
    id: 'rrun-1',
    release_id: 'r1',
    state: 'ACTIVE',
    profile_id: 'worker-codex',
    profile_name: 'Codex CLI',
    only_profile: false,
    merge_rule: 'MANUAL',
    target_task_id: null,
    target_task_key: '',
    target_task_title: '',
    target_problem: '',
    pause_requested: false,
    current_task_id: 't2',
    current_task_key: 'TW-2',
    current_task_title: 'Maske',
    current_run_id: 'run-9',
    current_step_label: 'Umsetzung',
    halt_code: '',
    halt_reason: '',
    halt_actions: [],
    progress: { done: 1, total: 3, skipped: [] },
    skipped_task_ids: [],
    build_gate: null,
    history: [],
    triggered_by: 'po',
    created_at: '2026-12-19T08:00:00Z',
    updated_at: '2026-12-19T08:00:00Z',
    ...overrides,
  };
}

const halted = (overrides: Partial<ReleaseAutomationRun>) =>
  makeRun({
    state: 'HALTED',
    halt_actions: [
      { id: 'resume', label: 'Erneut prüfen und fortsetzen' },
      { id: 'skip_task', label: 'Diesen Task überspringen' },
      { id: 'cancel', label: 'Automatiklauf abbrechen' },
    ],
    ...overrides,
  });

const renderPanel = () =>
  render(
    <PrimeReactProvider>
      <ReleaseAutomationPanel releaseId="r1" />
    </PrimeReactProvider>,
  );

const openDropdown = (field: string) =>
  fireEvent.click(screen.getByTestId(`release-automation-field-${field}`).querySelector('.p-dropdown-trigger') as Element);

const dropdownItem = (label: string) =>
  waitFor(() => {
    const match = Array.from(document.querySelectorAll('.p-dropdown-item')).find((el) => el.textContent?.trim() === label);
    if (!match) throw new Error(`Option „${label}“ fehlt`);
    return match as HTMLElement;
  });

const pick = async (field: string, label: string) => {
  openDropdown(field);
  fireEvent.click(await dropdownItem(label));
};

describe('ReleaseAutomationPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('startet den Lauf mit gewähltem Profil, Merge-Regel und Zieltask', async () => {
    apiMock.getReleaseAutomation.mockResolvedValue(STATUS);
    apiMock.startReleaseAutomation.mockResolvedValue({ ...STATUS, can_start: false, run: makeRun() });
    renderPanel();

    expect(await screen.findByRole('button', { name: 'Automatiklauf starten' })).toBeEnabled();
    // Nur geeignete Profile des Servers, Standard = Route „Umsetzung“
    await pick('profile', 'Codex CLI');
    await pick('merge-rule', 'Automatisch nach grüner CI');
    // Erledigte Tasks taugen nicht als Laufgrenze
    openDropdown('target');
    const target = await dropdownItem('Bis TW-3 · Bericht');
    expect(Array.from(document.querySelectorAll('.p-dropdown-item')).map((el) => el.textContent?.trim())).not.toContain('Bis TW-1 · Endpunkt');
    fireEvent.click(target);
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Automatiklauf starten' }));

    await waitFor(() =>
      expect(apiMock.startReleaseAutomation).toHaveBeenCalledWith('r1', {
        profile_id: 'worker-codex',
        only_profile: true,
        merge_rule: 'AUTO_AFTER_CI',
        target_task_id: 't3',
      }),
    );
    expect(await screen.findByTestId('release-automation-current')).toHaveTextContent('TW-2 · Maske');
  });

  it('bietet AUTO_AFTER_CI nicht an, wenn der automatische Merge deaktiviert ist, und erklärt warum', async () => {
    apiMock.getReleaseAutomation.mockResolvedValue({
      ...STATUS,
      auto_merge_enabled: false,
      available_merge_rules: ['MANUAL'],
    });
    apiMock.startReleaseAutomation.mockResolvedValue({
      ...STATUS,
      auto_merge_enabled: false,
      available_merge_rules: ['MANUAL'],
      can_start: false,
      run: makeRun({ merge_rule: 'MANUAL' }),
    });
    renderPanel();

    expect(await screen.findByRole('button', { name: 'Automatiklauf starten' })).toBeEnabled();
    const mergeField = screen.getByTestId('release-automation-field-merge-rule');
    expect(mergeField.querySelector('.p-dropdown-trigger')).toBeNull();
    expect(within(mergeField).getByText('Manuelle Prüfung (Halt vor „PR mergen“)')).toBeInTheDocument();
    expect(screen.getByTestId('release-automation-auto-merge-disabled')).toHaveTextContent(/Systemeinstellungen.*deaktiviert/i);

    fireEvent.click(screen.getByRole('button', { name: 'Automatiklauf starten' }));
    await waitFor(() =>
      expect(apiMock.startReleaseAutomation).toHaveBeenCalledWith('r1', expect.objectContaining({ merge_rule: 'MANUAL' })),
    );
  });

  it('weist bei einem laufenden AUTO_AFTER_CI-Lauf darauf hin, wenn automatischer Merge deaktiviert wurde', async () => {
    apiMock.getReleaseAutomation.mockResolvedValue({
      ...STATUS,
      auto_merge_enabled: false,
      available_merge_rules: ['MANUAL'],
      can_start: false,
      run: makeRun({ merge_rule: 'AUTO_AFTER_CI' }),
    });
    renderPanel();

    expect(await screen.findByText(/Automatischer Merge ist in den Systemeinstellungen deaktiviert/i)).toBeInTheDocument();
  });

  it('zeigt einen Startblock verständlich und sperrt den Start', async () => {
    apiMock.getReleaseAutomation.mockResolvedValue({ ...STATUS, can_start: false, block_reason: 'Projekt ist pausiert.' });
    renderPanel();
    expect(await screen.findByText('Projekt ist pausiert.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Automatiklauf starten' })).toBeDisabled();
  });

  it('zeigt nach erneutem Öffnen den serverseitigen Lauf mit Task, Reihenfolge, Fortschritt, CI-Warten und Folgetasks', async () => {
    const run = makeRun({
      current_step_label: '',
      build_gate: { task_id: 't2', task_key: 'TW-2', pr_number: 41, merge_commit: 'abcdef1234567', target_branch: 'main', reason: '' },
      history: [{ at: '2026-12-19T09:00:00Z', kind: 'FOLLOWUP', note: 'Folgetask TW-4 aus TW-2 am Ende der Release-Reihenfolge ergänzt.' }],
    });
    apiMock.getReleaseAutomation.mockResolvedValue({
      ...STATUS,
      can_start: false,
      tasks: [
        STATUS.tasks[0],
        { ...STATUS.tasks[1], state: 'build' },
        STATUS.tasks[2],
        { task_id: 't4', task_key: 'TW-4', title: 'Folge', status: 'TODO', release_position: 4, waiting_for: [], state: 'queued', followup: true },
      ],
      run,
    });
    renderPanel();

    expect(await screen.findByTestId('release-automation-current')).toHaveTextContent('TW-2 · Maske');
    expect(screen.getByTestId('release-automation-progress')).toHaveTextContent('1 von 3 Tasks erledigt');
    expect(screen.getByTestId('release-automation-build-gate')).toHaveTextContent('Wartet auf den grünen Build von main');
    expect(screen.getByTestId('release-automation-build-gate')).toHaveTextContent('abcdef1');
    const order = screen.getByRole('list', { name: 'Reihenfolge im Release-Lauf' });
    expect(within(order).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      expect.stringContaining('TW-1'),
      expect.stringContaining('TW-2'),
      expect.stringContaining('TW-3'),
      expect.stringContaining('TW-4'),
    ]);
    expect(within(order).getByText('wartet auf TW-2')).toBeInTheDocument();
    expect(within(order).getByText('Folgetask')).toBeInTheDocument();
    expect(screen.getByTestId('release-automation-followups')).toHaveTextContent('Folgetask TW-4 aus TW-2');
    // Kein Start-Formular, solange der Lauf offen ist; keine Deployment-Aktion im Lauf
    expect(screen.queryByRole('button', { name: 'Automatiklauf starten' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /deploy|bereitstell|promot/i })).not.toBeInTheDocument();
  });

  it('hält auf Wunsch nach dem laufenden Task an', async () => {
    apiMock.getReleaseAutomation.mockResolvedValue({ ...STATUS, can_start: false, run: makeRun() });
    apiMock.pauseReleaseAutomation.mockResolvedValue({ ...STATUS, can_start: false, run: makeRun({ pause_requested: true }) });
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Nach diesem Task anhalten' }));
    await waitFor(() => expect(apiMock.pauseReleaseAutomation).toHaveBeenCalledWith('rrun-1'));
    expect(await screen.findByText(/hält nach dem laufenden Task an/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Nach diesem Task anhalten' })).not.toBeInTheDocument();
  });

  it('setzt mit vorausgewähltem, änderbarem Profil und neuer Laufgrenze fort', async () => {
    const run = halted({
      halt_code: 'TARGET_REACHED',
      halt_reason: 'Laufgrenze TW-2 erreicht.',
      target_task_id: 't2',
      target_task_key: 'TW-2',
      target_task_title: 'Maske',
      current_task_id: null,
      current_run_id: null,
    });
    apiMock.getReleaseAutomation.mockResolvedValue({ ...STATUS, can_start: false, run });
    apiMock.actOnReleaseAutomation.mockResolvedValue({ ...STATUS, can_start: false, run: makeRun({ profile_id: 'worker-opus', profile_name: 'Claude Opus' }) });
    renderPanel();

    expect(await screen.findByText('Laufgrenze TW-2 erreicht.')).toBeInTheDocument();
    // Zuletzt verwendetes Profil ist vorausgewählt
    expect(within(screen.getByTestId('release-automation-field-resume-profile')).getByText('Codex CLI', { selector: 'span' })).toBeInTheDocument();
    await pick('resume-profile', 'Claude Opus');
    expect(within(screen.getByTestId('release-automation-field-resume-target')).getByText('Unverändert (bis TW-2)', { selector: 'span' })).toBeInTheDocument();
    await pick('resume-target', 'Ganzes Release');
    fireEvent.click(screen.getByRole('button', { name: 'Erneut prüfen und fortsetzen' }));

    await waitFor(() =>
      expect(apiMock.actOnReleaseAutomation).toHaveBeenCalledWith('rrun-1', 'resume', {
        profile_id: 'worker-opus',
        only_profile: false,
        target_task_id: '',
      }),
    );
    expect(notifyMock.success).toHaveBeenCalledWith('Worker-Profil gewechselt auf Claude Opus.');
  });

  it('setzt ohne Änderungen nur mit der Aktion fort und bietet ein deaktiviertes Profil weiter an', async () => {
    apiMock.getReleaseAutomation.mockResolvedValue({
      ...STATUS,
      can_start: false,
      run: halted({ halt_code: 'ERROR', halt_reason: 'Unerwarteter Fehler', profile_id: 'worker-old', profile_name: 'Altprofil' }),
    });
    apiMock.actOnReleaseAutomation.mockResolvedValue({ ...STATUS, can_start: false, run: makeRun() });
    renderPanel();

    expect(await screen.findByText('Altprofil (deaktiviert)', { selector: 'span' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Diesen Task überspringen' }));
    await waitFor(() => expect(apiMock.actOnReleaseAutomation).toHaveBeenCalledWith('rrun-1', 'skip_task', {}));
  });

  it.each([
    ['QUESTION', 'Rückfrage der KI'],
    ['MERGE', 'Wartet auf „PR mergen“ durch den PO'],
  ])('macht beim Halt %s Rückfrage bzw. Merge-Entscheidung am Task erreichbar', async (code, reason) => {
    apiMock.getReleaseAutomation.mockResolvedValue({ ...STATUS, can_start: false, run: halted({ halt_code: code, halt_reason: reason }) });
    renderPanel();

    expect(await screen.findByTestId('task-automation-panel')).toHaveTextContent('Task-Lauf t2');
    expect(screen.getByRole('link', { name: /Task TW-2 öffnen/ })).toHaveAttribute('href', '/tasks?task=t2');
  });

  it('schickt den angezeigten Halt mit und zeigt nach einer Ablehnung den neuen', async () => {
    const resume = [{ id: 'resume', label: 'Fortsetzen' }, { id: 'skip_task', label: 'Diesen Task überspringen' }];
    apiMock.getReleaseAutomation
      .mockResolvedValueOnce({
        ...STATUS, can_start: false, run: halted({ halt_code: 'PAUSED', halt_reason: 'Not-Aus', halt_ref: 'halt-1', halt_actions: resume }),
      })
      .mockResolvedValue({
        ...STATUS, can_start: false, run: halted({ halt_code: 'TASK', halt_reason: 'Zwei Läufe', halt_ref: 'halt-2', halt_actions: resume }),
      });
    apiMock.actOnReleaseAutomation.mockRejectedValue(new Error('Der Halt hat sich inzwischen geändert.'));
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Diesen Task überspringen' }));
    expect(await screen.findByText('Zwei Läufe')).toBeInTheDocument();
    expect(notifyMock.error).toHaveBeenCalledWith('Der Halt hat sich inzwischen geändert.');
    expect(apiMock.actOnReleaseAutomation.mock.calls).toEqual([['rrun-1', 'skip_task', { halt_ref: 'halt-1' }]]);
  });

  it('bricht den Lauf ab', async () => {
    apiMock.getReleaseAutomation.mockResolvedValue({ ...STATUS, can_start: false, run: makeRun() });
    apiMock.actOnReleaseAutomation.mockResolvedValue({ ...STATUS, run: makeRun({ state: 'CANCELLED' }) });
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Automatiklauf abbrechen' }));
    await waitFor(() => expect(apiMock.actOnReleaseAutomation).toHaveBeenCalledWith('rrun-1', 'cancel', {}));
    expect(await screen.findByRole('button', { name: 'Automatiklauf starten' })).toBeInTheDocument();
  });

  it('meldet Fehler beim Laden über die Toast-Benachrichtigung', async () => {
    apiMock.getReleaseAutomation.mockRejectedValue(new Error('Kein Zugriff'));
    renderPanel();
    await waitFor(() => expect(notifyMock.error).toHaveBeenCalledWith('Kein Zugriff'));
  });

  it('zeigt vor dem Start einen eigenen Bestätigungsdialog bei parallelem Lauf in derselben Anwendung', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm');
    const otherRun = {
      kind: 'RELEASE' as const,
      kind_label: 'Release',
      id: 'rrun-other',
      state: 'ACTIVE' as const,
      state_label: 'läuft',
      label: 'Release DRAFT-34 – JSF Umstellung',
      release_id: 'r0',
      release_version: 'DRAFT-34',
      release_title: 'JSF Umstellung',
      current_task_id: 't236',
      current_task_key: 'TW-236',
      current_task_title: 'EAP Basis',
      project_id: 'p1',
      project_name: 'JSF/EAP',
      application_id: 'a1',
      application_name: 'JSF-App',
      route: '/projects?project=p1&release=r0',
    };
    apiMock.getReleaseAutomation.mockResolvedValue({ ...STATUS, parallel_runs: [otherRun] });
    apiMock.startReleaseAutomation.mockResolvedValue({
      ...STATUS,
      can_start: false,
      run: makeRun(),
      parallel_runs: [otherRun],
    });
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Automatiklauf starten' }));
    expect(confirmSpy).not.toHaveBeenCalled();
    expect(apiMock.startReleaseAutomation).not.toHaveBeenCalled();

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/DRAFT-34/)).toBeInTheDocument();
    expect(within(dialog).getByText(/TW-236/)).toBeInTheDocument();
    expect(within(dialog).getByText('läuft')).toBeInTheDocument();
    const link = within(dialog).getByRole('link', { name: /Release DRAFT-34/ });
    expect(link).toHaveAttribute('href', '/projects?project=p1&release=r0');

    fireEvent.click(within(dialog).getByRole('button', { name: 'Abbrechen' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(apiMock.startReleaseAutomation).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Automatiklauf starten' }));
    const dialogAgain = await screen.findByRole('dialog');
    fireEvent.click(within(dialogAgain).getByRole('button', { name: 'Trotzdem starten' }));

    await waitFor(() =>
      expect(apiMock.startReleaseAutomation).toHaveBeenCalledWith('r1', {
        profile_id: '',
        only_profile: false,
        merge_rule: 'MANUAL',
        target_task_id: null,
        confirm_parallel: true,
      }),
    );

    const notice = await screen.findByTestId('parallel-automation-notice');
    expect(notice).toHaveTextContent('Weiterer Automatiklauf aktiv:');
    expect(within(notice).getByRole('link', { name: /Release DRAFT-34/ })).toHaveAttribute(
      'href',
      '/projects?project=p1&release=r0',
    );
    confirmSpy.mockRestore();
  });

  it('öffnet den Bestätigungsdialog auch nach einer 409-Antwort beim Start', async () => {
    const otherRun = {
      kind: 'RELEASE' as const,
      kind_label: 'Release',
      id: 'rrun-other',
      state: 'HALTED' as const,
      state_label: 'hält an',
      label: 'Release DRAFT-34 – JSF Umstellung',
      release_id: 'r0',
      release_version: 'DRAFT-34',
      release_title: 'JSF Umstellung',
      current_task_id: 't236',
      current_task_key: 'TW-236',
      current_task_title: 'EAP Basis',
      project_id: 'p1',
      project_name: 'JSF/EAP',
      application_id: 'a1',
      application_name: 'JSF-App',
      route: '/projects?project=p1&release=r0',
    };
    apiMock.getReleaseAutomation.mockResolvedValue({ ...STATUS, parallel_runs: [] });
    const conflictErr = Object.assign(new Error('API Fehler (409): Paralleler Lauf'), {
      status: 409,
      code: 'PARALLEL_AUTOMATION_RUN',
      data: { code: 'PARALLEL_AUTOMATION_RUN', parallel_runs: [otherRun] },
    });
    apiMock.startReleaseAutomation
      .mockRejectedValueOnce(conflictErr)
      .mockResolvedValueOnce({ ...STATUS, can_start: false, run: makeRun(), parallel_runs: [otherRun] });
    renderPanel();

    fireEvent.click(await screen.findByRole('button', { name: 'Automatiklauf starten' }));
    const dialog = await screen.findByRole('dialog');
    expect(notifyMock.error).not.toHaveBeenCalled();
    expect(within(dialog).getByText('hält an')).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Trotzdem starten' }));
    await waitFor(() =>
      expect(apiMock.startReleaseAutomation).toHaveBeenLastCalledWith(
        'r1',
        expect.objectContaining({ confirm_parallel: true }),
      ),
    );
  });
});
